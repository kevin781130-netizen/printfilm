"""K11｜UniversalDirectorPipeline：單一核心管線，六模式共用（純 stdlib，零重造）。

重錨 ``389cac9532533577578a3f2884f3dde95187f8a0``。K11-CLAUDE-FIX（W1169）加固：
- **真實 QA 接入**：``run()`` 接收型別嚴格的 ``qa_findings``（QaFinding 清單）；未跑 QA
  （未提供）→證據誠實記 ``NOT_RUN`` 並阻斷匯出（``QA_NOT_RUN``），絕不偽造 PASS；
  測試假旗標 ``inject_p0`` 已删除。
- **真正呼叫 K08**：``ContinuityEngine.run(scene=...)`` 扫描连戏警告→轉 QaFinding
  併入 K10 QaGate（P0 連戲違規真阻斷 ``EXPORT_BLOCKED_BY_QA``）。
- **真實 commit_sha**：由呼叫端傳入並嚴格 40-hex 驗證（缺漏／非法 fail-closed）；
  ``test_id`` 依模式與專案區分。绝不寫死。
- **鎖定守衛單一 helper**：changes 限 list/tuple/set、元素 strip().lower() 正規化、
  鎖定模式下未知元素一律拒；``approved is True`` 嚴格；author_id 必填且核准者不得是作者。
- **跨模式 K03 真共用**：共用資產 ID 不嵌 mode_id；brief 以 asset_refs 引用既有紀錄；
  跨專案引用→``CROSS_PROJECT_ASSET_FORBIDDEN``。
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence

from app.services.asset_registry import AssetRegistry
from app.services.continuity_engine import ContinuityEngine
from app.services.director_modes.profiles import ModeProfile, ModeRegistry, default_registry
from app.services.qa_recovery import (
    EvidenceStore,
    QaFinding,
    QaGate,
)

_SHA40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
# music_video 鎖定元素（原曲／BPM 速度／音高）與 commercial 鎖定元素（商品／品牌／Logo）。
MUSIC_LOCKED_ELEMENTS = frozenset({"original_song", "bpm", "tempo", "pitch"})
BRAND_LOCKED_ELEMENTS = frozenset({"product", "brand", "logo"})


class ModePolicyError(ValueError):
    """模式政策守衛失败；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _normalize_changes(value: Any, field_name: str) -> List[str]:
    """locked changes 嚴格型別：list/tuple/set/frozenset（拒裸字串）；元素 strip().lower()。"""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        raise ModePolicyError("INVALID_LOCKED_CHANGES",
                              f"{field_name} 必為 list/tuple/set（拒裸字串，得到 {type(value).__name__}）")
    out: List[str] = []
    for v in value:
        if not isinstance(v, str) or not v.strip():
            raise ModePolicyError("INVALID_LOCKED_CHANGES",
                                  f"{field_name} 元素必為非空字串（得到 {v!r}）")
        out.append(v.strip().lower())
    return out


class UniversalDirectorPipeline:
    """六模式共用核心管線：依 mode_id 載入 ModeProfile，走完 10 步閉環。"""

    def __init__(self, mode_id: str, *, registry: Optional[ModeRegistry] = None,
                 assets: Optional[AssetRegistry] = None,
                 continuity: Optional[ContinuityEngine] = None,
                 qa_gate: Optional[QaGate] = None,
                 evidence: Optional[EvidenceStore] = None,
                 project_id: str = "proj_k11",
                 known_projects: Sequence[str] = ()) -> None:
        self._mode_registry = registry or default_registry()
        self.profile: ModeProfile = self._mode_registry.get(mode_id)
        self.mode_id = self.profile.mode_id
        # 共用核心注入（零重造）：K03／K08／K10。
        self.assets = assets if assets is not None else AssetRegistry()
        self.continuity = continuity if continuity is not None else ContinuityEngine(
            registry=self.assets, project_id=project_id)
        self.qa_gate = qa_gate if qa_gate is not None else QaGate()
        self.evidence = evidence if evidence is not None else EvidenceStore()
        self._project_id = project_id
        self._known_projects = tuple(str(p) for p in known_projects)
        self._manifest: Dict[str, Any] = {}

    # ---- 鎖定守衛（音樂鎖／品牌鎖單一 helper；自核准防護）----
    def _check_locked_changes(self, field_name: str, changes: Any, locked_elements: frozenset,
                              approval: Any, author_id: str) -> List[Dict[str, Any]]:
        normalized = _normalize_changes(changes, field_name)
        results: List[Dict[str, Any]] = []
        for element in normalized:
            if element not in locked_elements:
                # 鎖定模式下未知元素一律拒（绝不静默放行）。
                if self.profile.music_lock or self.profile.brand_lock:
                    raise ModePolicyError("LOCKED_ELEMENT_UNKNOWN",
                                          f"{field_name} 未知鎖定元素 {element!r}")
                results.append({"element": element, "allowed": True, "approved_by": None})
                continue
            # Locked element：嚴格核准闸。
            if not isinstance(approval, Mapping):
                raise ModePolicyError("HUMAN_APPROVAL_REQUIRED",
                                      f"鎖定元素 {element!r} 变更需核准物件")
            if approval.get("approved") is not True:            # 嚴格 is True（拒 "false"/1）
                raise ModePolicyError("HUMAN_APPROVAL_REQUIRED",
                                      f"鎖定元素 {element!r} 未獲核准（approved 必嚴格為 True）")
            author = str(author_id or "").strip()
            if not author:
                raise ModePolicyError("INVALID_AUTHOR_ID", "核准必帶非空 author_id")
            if str(approval.get("approver_role") or "").strip().lower() != "human":
                raise ModePolicyError("HUMAN_APPROVAL_REQUIRED",
                                      "核准角色必為 human（bot／agent 代核准 fail-closed）")
            approver = str(approval.get("approver_id") or "").strip()
            if not approver:
                raise ModePolicyError("INVALID_APPROVER_ID", "approver_id 必非空")
            if approver.casefold() == author.casefold():
                raise ModePolicyError("SELF_APPROVAL_FORBIDDEN",
                                      "核准者不得是作者本人（大小寫不敏感）")
            results.append({"element": element, "allowed": True, "approved_by": approver})
        return results

    def change_locked_element(self, field_name: str, element: str, *,
                              approval: Any = None, author_id: str = "") -> Dict[str, Any]:
        """音乐锁／品牌锁共用守衛（單一入口；瘦身合併）。"""
        locked = (MUSIC_LOCKED_ELEMENTS if field_name == "music_changes"
                  else BRAND_LOCKED_ELEMENTS)
        res = self._check_locked_changes(field_name, [element], locked, approval, author_id)
        return res[0]

    # ---- 跨模式 K03 資產引用（不嵌 mode_id；跨專案拒止）----
    def _lookup_asset(self, asset_id: str, version: int) -> Dict[str, Any]:
        aid = str(asset_id or "").strip()
        if not aid or isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ModePolicyError("INVALID_ASSET_REF", "asset_refs 元素必帶 asset_id＋正整數 version")
        for pid in (self._project_id,) + self._known_projects:
            for rec in self.assets.list(pid):
                if rec["asset_id"] == aid and int(rec["version"]) == version:
                    # 條件 1：查回紀錄必強制驗證 project_id == 本專案（不符一律拒止）。
                    if pid != self._project_id \
                            or str(rec.get("project_id")) != str(self._project_id):
                        raise ModePolicyError(
                            "CROSS_PROJECT_ASSET_FORBIDDEN",
                            f"資產 {aid!r}@{version} 属專案 {pid!r}，禁止跨專案引用")
                    return rec
        raise ModePolicyError("ASSET_NOT_FOUND", f"資產 {aid!r}@{version} 不存在")

    # ---- 10 步閉環 ----
    def _step(self, name: str, status: str, **fields: Any) -> None:
        self._manifest["steps"].append({"step": name, "status": status, **fields})

    def run(self, brief: Mapping[str, Any], *, commit_sha: str,
            qa_findings: Optional[Sequence[QaFinding]] = None) -> Dict[str, Any]:
        """10 步閉環。``commit_sha`` 必為呼叫端傳入的 40-hex（fail-closed）；
        ``qa_findings`` 為真實 QA 發現清單——**未提供＝未跑 QA→NOT_RUN 阻斷匯出**。"""
        sha = str(commit_sha or "").strip()
        if not _SHA40_RE.match(sha):
            raise ModePolicyError("INVALID_COMMIT_SHA",
                                  f"commit_sha 必為 40-hex（得到 {commit_sha!r}）")
        sha = sha.lower()
        if qa_findings is not None and (isinstance(qa_findings, (str, bytes))
                                        or not isinstance(qa_findings, (list, tuple))
                                        or any(not isinstance(f, QaFinding) for f in qa_findings)):
            raise ModePolicyError("INVALID_QA_FINDINGS",
                                  "qa_findings 必為 QaFinding 序列（型別嚴格）")
        t0 = time.monotonic()
        self._manifest = {"mode_id": self.mode_id, "mode_name": self.profile.mode_name,
                          "steps": [], "commit_sha": sha, "l5_status": "GATED NOT RUN"}
        # 1. project
        self._step("project", "ok", project_id=self._project_id)
        # 2. script_or_brief
        if not isinstance(brief, Mapping) or not brief:
            self._manifest["status"] = "blocked"
            self._manifest["block_code"] = "EMPTY_BRIEF"
            self._step("script_or_brief", "blocked", reason="EMPTY_BRIEF")
            return self._finish()
        self._step("script_or_brief", "ok", brief_keys=sorted(str(k) for k in brief))
        # 3. scene
        scene_id = str(brief.get("scene_id") or "scene_001")
        self._step("scene", "ok", scene_id=scene_id)
        # 4. assets：共用資產 ID 不嵌 mode_id 但**納入 project_id**（專案各自獨立的跨模式
        # 共用 ID；同專案内跨模式冪等→筆數不膨脹；不同專案不互相污染）。
        asset_ids: List[str] = []
        for req in self.profile.asset_requirements:
            stable_id = f"asset_{self._project_id}_{req}"      # 穩定共用 ID（含專案，無 mode_id）
            record = {"asset_id": stable_id, "type": req, "project_id": self._project_id,
                      "version": 1, "digest": f"sha256:stub-{stable_id}",
                      "media_ref": f"stub://assets/{stable_id}"}
            registered = self.assets.register(record)
            # 條件 1：註冊後紀錄必驗證 project_id 相符（不符→CROSS_PROJECT_ASSET_FORBIDDEN）。
            if str(registered.get("project_id")) != str(self._project_id):
                raise ModePolicyError("CROSS_PROJECT_ASSET_FORBIDDEN",
                                      f"資產 {stable_id!r} 项目不符：{registered.get('project_id')!r}")
            asset_ids.append(stable_id)
        for ref in brief.get("asset_refs", ()) or ():
            rec = self._lookup_asset(ref.get("asset_id") if isinstance(ref, Mapping) else "",
                                     ref.get("version") if isinstance(ref, Mapping) else 0)
            asset_ids.append(rec["asset_id"])
        self._step("assets", "ok", asset_ids=asset_ids)
        # 5. shot／6. camera
        self._step("shot", "ok", presets=dict(self.profile.shot_presets))
        self._step("camera", "ok", presets=dict(self.profile.camera_presets))
        # 7. generation：L1-L4 dry-run/stub；L5 誠實標 GATED NOT RUN（绝不偽造真影片）。
        self._step("generation", "ok", level="L1-L4 dry-run stub",
                   l5="GATED NOT RUN", engine_profiles=dict(self.profile.generation_profiles))
        # 8. timeline_audio（鎖定守衛：changes 严格型別＋正規化＋自核准防護）
        locked_results: List[Dict[str, Any]] = []
        if "music_changes" in brief:
            locked_results.extend(self._check_locked_changes(
                "music_changes", brief["music_changes"], MUSIC_LOCKED_ELEMENTS,
                brief.get("music_approval"), brief.get("author_id", "")))
        if "brand_changes" in brief:
            locked_results.extend(self._check_locked_changes(
                "brand_changes", brief["brand_changes"], BRAND_LOCKED_ELEMENTS,
                brief.get("brand_approval"), brief.get("author_id", "")))
        extra: Dict[str, Any] = {}
        if self.mode_id != "music_video":
            extra["music_lock"] = (f"N/A（mode {self.mode_id} 無 music_lock 需求；"
                                   "必要步骤仍执行，绝不以 N/A 跳過）")
        clips = brief.get("clips", ())
        self._step("timeline_audio", "ok", entries=len(clips) if isinstance(clips, (list, tuple)) else 0,
                   locked_changes=locked_results, **extra)
        # 9. qa_gate：真實 QA findings＋K08 連戏警告（P0 硬阻斷；未跑 QA→NOT_RUN 阻斷）。
        # 條件 2：scene 不為 None 且非 Mapping→fail-closed 拒止（绝不静默略過 K08）。
        scene_payload = brief.get("scene")
        if scene_payload is not None and not isinstance(scene_payload, Mapping):
            raise ModePolicyError("INVALID_SCENE_PAYLOAD",
                                  f"scene 必為 None 或 Mapping（得到 {type(scene_payload).__name__}）")
        continuity_findings: List[QaFinding] = []
        warnings, stats = self.continuity.run(scene=scene_payload)
        for w in warnings:
            if str(getattr(w, "approval_state", "")) == "approved":
                continue                                        # 明確豁免（白名單）不併入
            continuity_findings.append(QaFinding(
                finding_id=f"k08_{w.warning_id}", domain="continuity",
                severity=str(w.severity), message=f"K08 continuity: {w.rule_id}"))
        all_findings: List[QaFinding] = list(continuity_findings) + list(qa_findings or ())
        if qa_findings is None:
            # 未跑 QA：絕不偽造 PASS——證據記 NOT_RUN 並阻斷匯出。
            self.evidence.append(test_id=f"k11_{self.mode_id}_{self._project_id}",
                                 task_id=self.mode_id, commit_sha=sha,
                                 environment="cpu_pipeline",
                                 command="UniversalDirectorPipeline.run",
                                 expected_result="qa_pass", actual_result="QA_NOT_RUN",
                                 screenshot="", log="", artifact="", verdict="NOT_RUN")
            self._step("qa_gate", "blocked", decision="BLOCK", code="QA_NOT_RUN")
            self._manifest["status"] = "blocked"
            self._manifest["block_code"] = "QA_NOT_RUN"
            self._step("export_manifest", "blocked", code="QA_NOT_RUN")
            return self._finish(t0=t0)
        gate_result = self.qa_gate.evaluate(all_findings)
        self.evidence.append(test_id=f"k11_{self.mode_id}_{self._project_id}",
                             task_id=self.mode_id, commit_sha=sha,
                             environment="cpu_pipeline",
                             command="UniversalDirectorPipeline.run",
                             expected_result="qa_pass", actual_result=gate_result.code,
                             screenshot="", log="", artifact="",
                             verdict="PASS" if gate_result.passed else "FAIL")
        self._step("qa_gate", "ok" if gate_result.passed else "blocked",
                   decision=gate_result.decision, code=gate_result.code,
                   continuity_findings=len(continuity_findings))
        # 10. export_manifest：QA P0 一律阻斷匯出（EXPORT_BLOCKED_BY_QA），絕不放行。
        if not gate_result.passed:
            self._manifest["status"] = "blocked"
            self._manifest["block_code"] = "EXPORT_BLOCKED_BY_QA"
            self._step("export_manifest", "blocked", code="EXPORT_BLOCKED_BY_QA")
        else:
            self._manifest["status"] = "ok"
            self._manifest["export"] = dict(self.profile.export_presets)
            self._step("export_manifest", "ok", presets=dict(self.profile.export_presets),
                       l5="GATED NOT RUN (PARTIAL PASS)")
        return self._finish(t0=t0)

    def _finish(self, t0: Optional[float] = None) -> Dict[str, Any]:
        if t0 is not None:
            self._manifest["elapsed_sec"] = round(time.monotonic() - t0, 6)
        self._manifest["evidence_chain_ok"], _ = self.evidence.verify_chain()
        return dict(self._manifest)


__all__ = ["UniversalDirectorPipeline", "ModePolicyError",
           "MUSIC_LOCKED_ELEMENTS", "BRAND_LOCKED_ELEMENTS"]
