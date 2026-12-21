"""K08-C｜ContinuityEngine：規則掃描→ ContinuityWarning→去重→白名單→誤報→鎖定守衛。

統一串接 scene_rules（K08-B）＋story_state（K08-B）＋OverrideStore／LockedAssetMutationGuard
（K08-A）；可注入真實 K03 ``AssetRegistry``。**不重做 K03/K05**——外部警告（K05 攝影規則
／既有 QC）经 ``ingest_external_warnings`` 消费。

**Story 警告適配（不弱化契約）**：``ContinuityWarning`` 要求非空 shot_ids；story 層級警告
（無單鏡 ID）以明確集級語彙對接——``scene_id=f"episode:{ep}"``、
``shot_ids=(f"episode:{ep}",)``、``layer="story"``、``episode_id=ep``。

純 stdlib、無 I/O、無 GPU（L5 GATED NOT RUN）。模型分數 ≠ 真實品質（confidence 僅供排序）。
"""
from __future__ import annotations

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


def _warning_id(rule_id: str, scene_id: str, shot_ids: Sequence[str]) -> str:
    return f"{rule_id}|{scene_id}|{'+'.join(sorted(shot_ids))}"


class ContinuityEngine:
    """連貫性統一引擎（規則掃描→契約物件→去重→豁免→誤報→鎖定守衛）。"""

    def __init__(self, *, registry: Any = None) -> None:
        # registry：可注入真實 K03 asset_registry.AssetRegistry（鎖定資產守衛消費）
        self._store = OverrideStore()
        self._guard = LockedAssetMutationGuard(registry=registry)
        self._external: List[Dict[str, Any]] = []

    @property
    def store(self) -> OverrideStore:
        return self._store

    @property
    def guard(self) -> LockedAssetMutationGuard:
        return self._guard

    # ---- 外部警告消费（K05 cinematography_rules／既有 QC；不重做）----
    def ingest_external_warnings(self, warnings: Sequence[Mapping[str, Any]]) -> int:
        """消费外部警告 dict：rule_id 非空、severity ∈ SEVERITIES、evidence 非空——
        任一不符 fail-closed（ContinuityError，不靜默丢弃）。scene_id 預設 "external"、
        shot_ids 預設 ("external",)、confidence 預設 1.0（外部工具之確定性事實）。"""
        accepted = 0
        for w in warnings or []:
            if not isinstance(w, Mapping):
                raise ContinuityError("INVALID_EXTERNAL_WARNING", "外部警告必須是 mapping")
            rule_id = str(w.get("rule_id") or "").strip()
            if not rule_id:
                raise ContinuityError("INVALID_EXTERNAL_WARNING", "外部警告缺 rule_id")
            if w.get("severity") not in SEVERITIES:
                raise ContinuityError("INVALID_SEVERITY", f"外部警告 severity {w.get('severity')!r} 非法")
            ev = w.get("evidence")
            if not ((isinstance(ev, Mapping) and len(ev) > 0) or (isinstance(ev, (list, tuple)) and len(ev) > 0)):
                raise ContinuityError("EMPTY_EVIDENCE", "外部警告 evidence 必須非空")
            self._external.append(dict(w))
            accepted += 1
        return accepted

    # ---- 警告物件化（scene／story／external 三源）----
    def _to_contract(self, scene_warnings: Sequence[Mapping[str, Any]],
                     story_warnings: Sequence[Mapping[str, Any]]) -> List[ContinuityWarning]:
        out: List[ContinuityWarning] = []
        for w in scene_warnings:
            shot_ids = tuple(w["shot_ids"])
            out.append(ContinuityWarning(
                warning_id=_warning_id(w["rule_id"], w["scene_id"], shot_ids),
                rule_id=w["rule_id"], layer=w["layer"], severity=w["severity"],
                confidence=w["confidence"], evidence=dict(w["evidence"]),
                shot_ids=shot_ids, scene_id=w["scene_id"], episode_id=w.get("episode_id", "")))
        for w in story_warnings:
            ep = str(w.get("episode_id") or (w.get("related_episodes") or [""])[0])
            ep_ref = f"episode:{ep}"
            out.append(ContinuityWarning(
                warning_id=_warning_id(w["rule_id"], ep_ref, (ep_ref,)),
                rule_id=w["rule_id"], layer="story", severity=w["severity"],
                confidence=w["confidence"], evidence=dict(w["evidence"]),
                shot_ids=(ep_ref,), scene_id=ep_ref, episode_id=ep))
        return out

    def _external_to_contract(self) -> List[ContinuityWarning]:
        out: List[ContinuityWarning] = []
        for w in self._external:
            scene_id = str(w.get("scene_id") or "external")
            shot_ids = tuple(w.get("shot_ids") or ("external",))
            out.append(ContinuityWarning(
                warning_id=_warning_id(str(w["rule_id"]), scene_id, shot_ids),
                rule_id=str(w["rule_id"]), layer=str(w.get("layer") or "visual"),
                severity=str(w["severity"]),
                confidence=float(w.get("confidence", 1.0)), evidence=w["evidence"],
                shot_ids=shot_ids, scene_id=scene_id, episode_id=str(w.get("episode_id") or "")))
        return out

    # ---- 完整執行 ----
    def run(self, scene: Optional[Mapping[str, Any]] = None,
            story_engine: Any = None) -> Tuple[Tuple[ContinuityWarning, ...], Dict[str, int]]:
        """規則掃描→轉 ContinuityWarning→去重→白名單豁免→回傳（warnings, stats）。
        stats：scene／story／external／deduped／whitelisted／total。"""
        scene_ws = check_scene_continuity(scene) if scene is not None else []
        story_ws = story_engine.check_all() if story_engine is not None else []
        contract_ws = self._to_contract(scene_ws, story_ws) + self._external_to_contract()
        deduped = OverrideStore.deduplicate_warnings(contract_ws)
        applied = self._store.apply_whitelists(deduped)
        stats = {"scene": len(scene_ws), "story": len(story_ws),
                 "external": len(self._external), "deduped": len(deduped),
                 "whitelisted": sum(1 for w in applied if w.approval_state == "approved"),
                 "total": len(applied)}
        return applied, stats

    def mark_false_positive(self, warning: ContinuityWarning, reason: str,
                            reviewer: str) -> ContinuityWarning:
        """誤報狀態套用：store 記録（無 reason fail-closed）＋警告標 false_positive。"""
        self._store.mark_false_positive(warning.warning_id, reason, reviewer)
        return replace(warning, approval_state="false_positive", false_positive_reason=reason)

    # ---- 受保護的資產改寫提議（鎖定守衛強制；絕不自動套用）----
    def propose_asset_mutation(self, asset_id: str, *, version: int = 1,
                               proposed_digest: str = "", locked: bool = False,
                               status: str = "", current_digest: str = "") -> Dict[str, Any]:
        """经 LockedAssetMutationGuard：鎖定資產（locked／LOCKED 狀態／受保護 digest 不同／
        registry 已註冊且提議不同 digest）→ LockedAssetMutationError fail-closed；
        通過僅回傳提議（applied=False——實際套用属人工／production wiring）。"""
        self._guard.guard_state(locked=locked, status=status,
                                current_digest=current_digest, proposed_digest=proposed_digest)
        self._guard.guard_registry_asset(asset_id, version=version, proposed_digest=proposed_digest)
        return {"asset_id": asset_id, "version": version, "proposed_digest": proposed_digest,
                "applied": False, "note": "guard passed; application is manual/production wiring"}


__all__ = ["ContinuityEngine"]