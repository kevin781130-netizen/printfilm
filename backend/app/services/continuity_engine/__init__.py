"""K08-A｜Continuity Engine 套件：警告契約＋例外白名單＋誤報＋去重＋鎖定資產守衛。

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

__all__ = [
    "APPROVAL_STATES",
    "ContinuityError",
    "ContinuityWarning",
    "LAYERS",
    "LockedAssetMutationError",
    "LockedAssetMutationGuard",
    "OverrideStore",
    "SEVERITIES",
    "SEVERITY_ORDER",
    "WhitelistEntry",
]