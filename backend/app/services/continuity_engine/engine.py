"""K08-C｜ContinuityEngine：規則掃描→ ContinuityWarning→去重→白名單→誤報→鎖定守衛。

統一串接 scene_rules（K08-B）＋story_state（K08-B）＋OverrideStore／LockedAssetMutationGuard
（K08-A）；可注入真實 K03 ``AssetRegistry``。**不重做 K03/K05**——外部警告（K05 攝影規則
／既有 QC）经 ``ingest_external_warnings`` 消费。

**K08-C CLAUDE-FIX 必修 2**：``ingest_external_warnings`` 禁止預先 float(confidence)／
tuple(shot_ids) 轉型——逐筆構造完整 ``ContinuityWarning`` 並通過全部嚴格驗證
（confidence=True、裸字串 shot_ids、非法 layer 皆於 ingest 當下 fail-closed）；**原子批次
寫入**：整批全部驗證通過才加入內部狀態，任何一筆失敗整批不寫入，絕不汙染後續 run()。

**Story 警告適配（不弱化契約）**：story 層級警告（無單鏡 ID）以集級語彙對接——
``scene_id=f"episode:{ep}"``、``shot_ids=(f"episode:{ep}",)``、``layer="story"``、
``episode_id=ep``；warning_id 含證據指紋短哈希（防同键警告互撞）。

**K08-C 順修 2**：``run()`` 重跑時保留既已標記於 OverrideStore 的 false_positive 狀態
（依 warning_id 或 dedup_key 對映；approved＝導演明確豁免，優先於誤報標記）。

純 stdlib、無 I/O、無 GPU（L5 GATED NOT RUN）。模型分數 ≠ 真實品質。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from app.services.continuity_engine.contract import (
    SEVERITIES,
    ContinuityError,
    ContinuityWarning,
    LockedAssetMutationGuard,
    OverrideStore,
)
from app.services.continuity_engine.scene_rules import check_scene_continuity


def _warning_id(rule_id: str, scene_id: str, shot_ids: Sequence[str], fingerprint: str = "") -> str:
    base = f"{rule_id}|{scene_id}|{'+'.join(sorted(shot_ids))}"
    if fingerprint:
        base += "|" + fingerprint
    return base


def _evidence_fp(evidence: Any) -> str:
    return hashlib.sha256(
        json.dumps(evidence, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()[:12]


class ContinuityEngine:
    """連貫性統一引擎（規則掃描→契約物件→去重→豁免→誤報→鎖定守衛）。"""

    def __init__(self, *, registry: Any = None, project_id: Any = None) -> None:
        # registry：可注入真實 K03 asset_registry.AssetRegistry（鎖定資產守衛消費）；
        # project_id（可選）：守衛全版本掃描用（防「另一版本鎖定」繞過）。
        self._store = OverrideStore()
        self._guard = LockedAssetMutationGuard(registry=registry, project_id=project_id)
        self._external: List[ContinuityWarning] = []

    @property
    def store(self) -> OverrideStore:
        return self._store

    @property
    def guard(self) -> LockedAssetMutationGuard:
        return self._guard

    # ---- 外部警告消费（K05 cinematography_rules／既有 QC；不重做）----
    def ingest_external_warnings(self, warnings: Sequence[Mapping[str, Any]]) -> int:
        """K08-C CLAUDE-FIX 必修 2：逐筆構造完整 ContinuityWarning（全部嚴格驗證於此發生；
        禁止預先 float/tuple 轉型）；**原子批次**——整批通過才寫入，任一筆失敗整批不寫入。"""
        built: List[ContinuityWarning] = []
        for w in list(warnings or []):
            if not isinstance(w, Mapping):
                raise ContinuityError("INVALID_EXTERNAL_WARNING", "外部警告必須是 mapping")
            rule_id = str(w.get("rule_id") or "").strip()
            if not rule_id:
                raise ContinuityError("INVALID_EXTERNAL_WARNING", "外部警告缺 rule_id")
            if w.get("severity") not in SEVERITIES:
                raise ContinuityError("INVALID_SEVERITY", f"外部警告 severity {w.get('severity')!r} 非法")
            scene_id = str(w.get("scene_id") or "external")
            raw_shots = w.get("shot_ids", ("external",))
            if not isinstance(raw_shots, (tuple, list)):
                # 裸字串等非法型別：ingest 當下拒止（不静默 tuple() 逐字元迭代）。
                raise ContinuityError("EMPTY_SHOT_IDS",
                                      f"外部警告 shot_ids 必須是 tuple/list（得到 {type(raw_shots).__name__}）")
            # K08-FINAL-3FIX 順修 F-1：非 str 元素（如 [123]）→統一 ContinuityError
            # （不再由 _warning_id 的 join 提前抛 TypeError）。
            if any(not isinstance(s, str) or not s.strip() for s in raw_shots):
                raise ContinuityError(
                    "EMPTY_SHOT_IDS",
                    f"外部警告 shot_ids 元素必須是非空字串（得到 {[type(s).__name__ for s in raw_shots]}）")
            ev = w.get("evidence")
            if ev is None:
                # K08-FINAL-3FIX 順修 F-1：缺 evidence →統一 ContinuityError（不再 KeyError）。
                raise ContinuityError("EMPTY_EVIDENCE", "外部警告缺 evidence")
            # 完整構造——confidence 原样传入（bool 由契約層明拒）、layer 由契約層枚舉検証。
            built.append(ContinuityWarning(
                warning_id=_warning_id(rule_id, scene_id, tuple(raw_shots), _evidence_fp(ev)),
                rule_id=rule_id, layer=str(w.get("layer") or "visual"),
                severity=str(w["severity"]),
                confidence=w.get("confidence", 1.0),
                evidence=ev,
                shot_ids=tuple(raw_shots),
                scene_id=scene_id, episode_id=str(w.get("episode_id") or "")))
        # 原子批次寫入：整批驗證通過才加入內部狀態。
        self._external.extend(built)
        return len(built)

    # ---- 警告物件化（scene／story 两源；external 已於 ingest 构造）----
    def _to_contract(self, scene_warnings: Sequence[Mapping[str, Any]],
                     story_warnings: Sequence[Mapping[str, Any]]) -> List[ContinuityWarning]:
        out: List[ContinuityWarning] = []
        for w in scene_warnings:
            shot_ids = tuple(w["shot_ids"])
            # K08-FINAL-3FIX 必修 1：warning_id 納入 canonicalized evidence 指紋——
            # 「location a→b」標誤報後，新問題「a→moon」产生不同 warning_id／dedup_key，
            # 绝不沿用旧误报标记。
            out.append(ContinuityWarning(
                warning_id=_warning_id(w["rule_id"], w["scene_id"], shot_ids,
                                       _evidence_fp(dict(w["evidence"]))),
                rule_id=w["rule_id"], layer=w["layer"], severity=w["severity"],
                confidence=w["confidence"], evidence=dict(w["evidence"]),
                shot_ids=shot_ids, scene_id=w["scene_id"], episode_id=w.get("episode_id", "")))
        for w in story_warnings:
            ep = str(w.get("episode_id") or (w.get("related_episodes") or [""])[0])
            ep_ref = f"episode:{ep}"
            out.append(ContinuityWarning(
                warning_id=_warning_id(w["rule_id"], ep_ref, (ep_ref,), _evidence_fp(w["evidence"])),
                rule_id=w["rule_id"], layer="story", severity=w["severity"],
                confidence=w["confidence"], evidence=dict(w["evidence"]),
                shot_ids=(ep_ref,), scene_id=ep_ref, episode_id=ep))
        return out

    # ---- 完整執行 ----
    def run(self, scene: Optional[Mapping[str, Any]] = None,
            story_engine: Any = None) -> Tuple[Tuple[ContinuityWarning, ...], Dict[str, int]]:
        """規則掃描→轉 ContinuityWarning→去重→白名單豁免→false_positive 狀態保留→回傳。"""
        scene_ws = check_scene_continuity(scene) if scene is not None else []
        story_ws = story_engine.check_all() if story_engine is not None else []
        contract_ws = self._to_contract(scene_ws, story_ws) + list(self._external)
        deduped = OverrideStore.deduplicate_warnings(contract_ws)
        applied = self._store.apply_whitelists(deduped)
        # K08-C 順修 2：重跑保留既已標記之 false_positive（warning_id 或 dedup_key 對映；
        # approved＝導演明確豁免，優先於誤報標記）。
        fps = dict(self._store.list_false_positives())
        if fps:
            # K08-FINAL-3FIX 必修 2：dedup_key 命中时直接用该笔纪录的 reason
            # （不得反查 warning_id 键导致 KeyError）。
            fp_by_id = {wid: r["reason"] for wid, r in fps.items()}
            fp_by_key = {str(r["dedup_key"]): r["reason"] for r in fps.values() if r.get("dedup_key")}
            applied = tuple(
                replace(w, approval_state="false_positive",
                        false_positive_reason=(fp_by_id[w.warning_id] if w.warning_id in fp_by_id
                                               else fp_by_key.get(w.dedup_key)))
                if w.approval_state != "approved" and
                (w.warning_id in fp_by_id or (w.dedup_key and w.dedup_key in fp_by_key))
                else w
                for w in applied)
        stats = {"scene": len(scene_ws), "story": len(story_ws),
                 "external": len(self._external), "deduped": len(deduped),
                 "whitelisted": sum(1 for w in applied if w.approval_state == "approved"),
                 "total": len(applied)}
        return applied, stats

    def mark_false_positive(self, warning: ContinuityWarning, reason: str,
                            reviewer: str) -> ContinuityWarning:
        """誤報狀態套用：store 記録（無 reason fail-closed；含 dedup_key 對映）＋警告標記。"""
        self._store.mark_false_positive(warning.warning_id, reason, reviewer,
                                        dedup_key=warning.dedup_key)
        return replace(warning, approval_state="false_positive", false_positive_reason=reason)

    # ---- 受保護的資產改寫提議（鎖定守衛強制；絕不自動套用）----
    def propose_asset_mutation(self, asset_id: str, *, version: Any = 1,
                               proposed_digest: str = "", locked: bool = False,
                               status: str = "", current_digest: str = "") -> Dict[str, Any]:
        """经 LockedAssetMutationGuard：鎖定資產→ fail-closed 拒止；通過僅回傳提議
        （applied=False——實際套用属人工／production wiring）。"""
        self._guard.guard_state(locked=locked, status=status,
                                current_digest=current_digest, proposed_digest=proposed_digest)
        self._guard.guard_registry_asset(asset_id, version=version, proposed_digest=proposed_digest)
        return {"asset_id": asset_id, "version": version, "proposed_digest": proposed_digest,
                "applied": False, "note": "guard passed; application is manual/production wiring"}


__all__ = ["ContinuityEngine"]