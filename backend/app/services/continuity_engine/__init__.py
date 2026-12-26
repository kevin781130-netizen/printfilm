"""K08｜Continuity Engine 套件：契約（contract）＋Scene 規則＋Story 引擎＋統一入口（engine）。

base 重錨 617729c8e9795558485d9a4feafa800e17192e4c。L1–L4 純 CPU；
L5 真 GPU／視覺比對 GATED NOT RUN。模型分數 ≠ 真實品質（confidence 僅供排序／分流）。
"""
from app.services.continuity_engine.contract import (
    APPROVAL_STATES,
    LAYERS,
    SEVERITIES,
    SEVERITY_ORDER,
    ContinuityError,
    ContinuityWarning,
    LockedAssetMutationError,
    LockedAssetMutationGuard,
    OverrideStore,
    WhitelistEntry,
)
from app.services.continuity_engine.engine import ContinuityEngine
from app.services.continuity_engine.scene_rules import check_scene_continuity
from app.services.continuity_engine.story_state import StoryContinuityEngine

__all__ = [
    "APPROVAL_STATES",
    "ContinuityError",
    "ContinuityWarning",
    "ContinuityEngine",
    "LAYERS",
    "LockedAssetMutationError",
    "LockedAssetMutationGuard",
    "OverrideStore",
    "SEVERITIES",
    "SEVERITY_ORDER",
    "StoryContinuityEngine",
    "WhitelistEntry",
    "check_scene_continuity",
]