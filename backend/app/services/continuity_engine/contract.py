"""K08-A｜Continuity Engine 契約層：警告契約＋導演例外白名單＋誤報＋去重＋鎖定資產守衛。

base 重錨 `617729c8…`；K08-C 修補：confidence 明拒 bool（F1）、shot_ids 型別嚴格化
（tuple/list＋非空 str 元素，F2）。純 stdlib、無 I/O、無 GPU（L5 GATED NOT RUN）。

契約原則：
- **模型分數 ≠ 真實品質**：confidence 是模型給分（0.0..1.0），僅供排序／分流。
- **fail-closed**：非法 severity／layer／confidence（含 bool）／空 evidence／非法 shot_ids／
  approved 缺 whitelist_id／false_positive 缺 reason → 一律拒止（ContinuityError）。
- **白名單豁免不吞警告**：命中→保留原警告、標 approved＋whitelist_id（可追溯）。
- **鎖定資產不可自動改寫**：LockedAssetMutationGuard 消費 K03 語彙；
  違者 LockedAssetMutationError("LOCKED_ASSET_MUTATION_FORBIDDEN")，原物件絕不改寫。
- OverrideStore：純記憶體＋JSON 可序列化（對接 project_memory，不建平行 DB）。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Mapping, Sequence, Tuple

LAYERS: Tuple[str, ...] = ("character", "scene", "shot", "story", "visual")
SEVERITIES: Tuple[str, ...] = ("P0", "P1", "P2", "P3")          # P0 最嚴重
SEVERITY_ORDER: Dict[str, int] = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
APPROVAL_STATES: Tuple[str, ...] = ("pending", "approved", "rejected", "false_positive")
_LOCKED_STATUSES = frozenset({"LOCKED", "APPROVED_LOCKED"})      # K03 reference_bundle 語彙


class ContinuityError(ValueError):
    """契約／白名單／誤報操作失敗；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class LockedAssetMutationError(ContinuityError):
    """企圖自動改寫鎖定資產（fail-closed；代碼固定 LOCKED_ASSET_MUTATION_FORBIDDEN）。"""

    def __init__(self, message: str, *, asset_id: str = "", version: Any = None,
                 digest: str = "") -> None:
        super().__init__("LOCKED_ASSET_MUTATION_FORBIDDEN", message)
        self.asset_id = asset_id
        self.version = version
        self.digest = digest


def _require_str(value: Any, name: str, code: str) -> str:
    s = str(value or "").strip()
    if not s:
        raise ContinuityError(code, f"{name} 必須是非空字串")
    return s


@dataclass(frozen=True)
class ContinuityWarning:
    """連貫性警告（嚴格驗證；frozen）。``dedup_key``＝SHA-256(rule_id＋scene_id＋排序
    shot_ids＋成因鍵) 確定性計算（順序不影響；傳入值僅供往返回填）。"""

    warning_id: str
    rule_id: str
    layer: str
    severity: str
    confidence: float          # 模型分數≠真實品質（僅供排序／分流）
    evidence: Any              # 非空 dict 或 list（含來源／digest／對比參照）
    shot_ids: Tuple[str, ...]
    scene_id: str
    episode_id: str = ""
    approval_state: str = "pending"
    whitelist_id: str = ""
    false_positive_reason: str = ""
    dedup_key: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "warning_id", _require_str(self.warning_id, "warning_id", "INVALID_WARNING_ID"))
        object.__setattr__(self, "rule_id", _require_str(self.rule_id, "rule_id", "INVALID_RULE_ID"))
        object.__setattr__(self, "scene_id", _require_str(self.scene_id, "scene_id", "INVALID_SCENE_ID"))
        if self.layer not in LAYERS:
            raise ContinuityError("INVALID_LAYER", f"layer {self.layer!r} 必須 ∈ {LAYERS}")
        if self.severity not in SEVERITIES:
            raise ContinuityError("INVALID_SEVERITY", f"severity {self.severity!r} 必須 ∈ {SEVERITIES}")
        # K08-C F1：bool 是 int 子类——True 会被 float() 吞成 1.0；明拒。
        if isinstance(self.confidence, bool):
            raise ContinuityError("CONFIDENCE_INVALID", f"confidence 不可为 bool（得到 {self.confidence!r}）")
        try:
            conf = float(self.confidence)
        except (TypeError, ValueError):
            raise ContinuityError("CONFIDENCE_INVALID", f"confidence 非數值：{self.confidence!r}") from None
        if not (0.0 <= conf <= 1.0):
            raise ContinuityError("CONFIDENCE_OUT_OF_RANGE", f"confidence {conf} 不在 [0,1]")
        object.__setattr__(self, "confidence", conf)
        ev = self.evidence
        if not ((isinstance(ev, Mapping) and len(ev) > 0) or (isinstance(ev, (list, tuple)) and len(ev) > 0)):
            raise ContinuityError("EMPTY_EVIDENCE", "evidence 必須是非空 dict/list（含來源/digest/對比參照）")
        # K08-C F2：shot_ids 型別嚴格化——須為 tuple/list；元素须为非空 str
        # （裸字串 "s1" 会被逐字元迭代而误放行、(123,) 非 str——一律拒止）。
        shots = self.shot_ids
        if not isinstance(shots, (tuple, list)):
            raise ContinuityError("EMPTY_SHOT_IDS", f"shot_ids 必須是 tuple/list（得到 {type(shots).__name__}）")
        shots = tuple(shots)
        if not shots or any(not isinstance(s, str) or not s.strip() for s in shots):
            raise ContinuityError("EMPTY_SHOT_IDS", "shot_ids 必須是非空字串元組（元素不可为空白/非字串）")
        object.__setattr__(self, "shot_ids", shots)
        if self.approval_state not in APPROVAL_STATES:
            raise ContinuityError("INVALID_APPROVAL_STATE", f"approval_state {self.approval_state!r} 非法")
        if self.approval_state == "approved" and not str(self.whitelist_id or "").strip():
            raise ContinuityError("APPROVAL_WHITELIST_REQUIRED", "approved 警告必須带 whitelist_id（豁免可追溯）")
        if self.approval_state == "false_positive" and not str(self.false_positive_reason or "").strip():
            raise ContinuityError("FALSE_POSITIVE_REASON_REQUIRED", "false_positive 警告必須带 false_positive_reason")
        object.__setattr__(self, "dedup_key", self._compute_dedup_key())

    def _compute_dedup_key(self) -> str:
        # K08-C CLAUDE-FIX 必修 1：evidence 有非空 cause→用 cause；**沒有 cause→必須用
        # canonicalized 整份 evidence 做指紋**——否則同 rule＋scene＋shots 而不同角色
        # （alice vs bob）／不同道具（sword vs ring）／不同外部警告会被合并吞掉。
        ev = self.evidence
        if isinstance(ev, Mapping):
            cause = str(ev.get("cause") or ev.get("cause_key") or "")
            fingerprint = cause if cause else json.dumps(ev, sort_keys=True, ensure_ascii=False, default=str)
        else:
            # K08-FINAL-3FIX 必修 3：list 型 evidence——不再只看首項（首項相同而次項
            # 不同会被误并）；一律用整份 list 的 canonicalized 指紋。
            items = list(ev) if ev else []
            fingerprint = json.dumps(items, sort_keys=True, ensure_ascii=False, default=str)
        body = json.dumps({"rule_id": self.rule_id, "scene_id": self.scene_id,
                           "shot_ids": sorted(self.shot_ids), "fingerprint": fingerprint},
                          sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def to_dict(self) -> Dict[str, Any]:
        return {"warning_id": self.warning_id, "rule_id": self.rule_id, "layer": self.layer,
                "severity": self.severity, "confidence": self.confidence,
                "evidence": dict(self.evidence) if isinstance(self.evidence, Mapping) else list(self.evidence),
                "shot_ids": list(self.shot_ids), "scene_id": self.scene_id,
                "episode_id": self.episode_id, "approval_state": self.approval_state,
                "whitelist_id": self.whitelist_id, "false_positive_reason": self.false_positive_reason,
                "dedup_key": self.dedup_key}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "ContinuityWarning":
        return cls(warning_id=d["warning_id"], rule_id=d["rule_id"], layer=d["layer"],
                   severity=d["severity"], confidence=d["confidence"], evidence=d["evidence"],
                   shot_ids=tuple(d["shot_ids"]), scene_id=d["scene_id"],
                   episode_id=d.get("episode_id", ""), approval_state=d.get("approval_state", "pending"),
                   whitelist_id=d.get("whitelist_id", ""),
                   false_positive_reason=d.get("false_positive_reason", ""))


@dataclass(frozen=True)
class WhitelistEntry:
    """導演例外白名單項目（豁免保留警告；絕不靜默吞掉）。scope 空字串／空元組＝萬用。"""

    whitelist_id: str
    rule_id: str
    scope_scene_id: str = ""
    scope_shot_ids: Tuple[str, ...] = ()
    approved_by: str = ""
    reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "whitelist_id", _require_str(self.whitelist_id, "whitelist_id", "INVALID_WHITELIST_ID"))
        object.__setattr__(self, "rule_id", _require_str(self.rule_id, "rule_id", "INVALID_RULE_ID"))
        object.__setattr__(self, "approved_by", _require_str(self.approved_by, "approved_by", "WHITELIST_APPROVER_REQUIRED"))
        object.__setattr__(self, "reason", _require_str(self.reason, "reason", "WHITELIST_REASON_REQUIRED"))
        object.__setattr__(self, "scope_shot_ids", tuple(str(s) for s in (self.scope_shot_ids or ())))

    def matches(self, w: ContinuityWarning) -> bool:
        if self.rule_id != w.rule_id:
            return False
        if self.scope_scene_id and self.scope_scene_id != w.scene_id:
            return False
        if self.scope_shot_ids and not (set(self.scope_shot_ids) & set(w.shot_ids)):
            return False
        return True

    def to_dict(self) -> Dict[str, Any]:
        return {"whitelist_id": self.whitelist_id, "rule_id": self.rule_id,
                "scope_scene_id": self.scope_scene_id, "scope_shot_ids": list(self.scope_shot_ids),
                "approved_by": self.approved_by, "reason": self.reason}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "WhitelistEntry":
        return cls(whitelist_id=d["whitelist_id"], rule_id=d["rule_id"],
                   scope_scene_id=d.get("scope_scene_id", ""),
                   scope_shot_ids=tuple(d.get("scope_shot_ids", ())),
                   approved_by=d["approved_by"], reason=d["reason"])


class OverrideStore:
    """例外白名單＋誤報紀錄（純記憶體／JSON 可序列化；對接 project_memory，不建平行 DB）。"""

    def __init__(self) -> None:
        self._whitelist: Dict[str, WhitelistEntry] = {}
        self._false_positives: Dict[str, Dict[str, Any]] = {}

    def add_whitelist(self, entry: WhitelistEntry) -> None:
        if entry.whitelist_id in self._whitelist:
            raise ContinuityError("DUPLICATE_WHITELIST_ID", f"whitelist_id {entry.whitelist_id!r} 已存在")
        self._whitelist[entry.whitelist_id] = entry

    def apply_whitelists(self, warnings: Sequence[ContinuityWarning]) -> Tuple[ContinuityWarning, ...]:
        """命中→保留警告＋標 approved＋填 whitelist_id（絕不靜默移除）；未命中→原樣返回。"""
        out: List[ContinuityWarning] = []
        for w in warnings:
            hit = next((e for e in self._whitelist.values() if e.matches(w)), None)
            out.append(w if hit is None else
                       replace(w, approval_state="approved", whitelist_id=hit.whitelist_id))
        return tuple(out)

    def list_whitelist(self) -> Tuple[WhitelistEntry, ...]:
        return tuple(self._whitelist.values())

    def mark_false_positive(self, warning_id: str, reason: str, reviewer: str,
                            dedup_key: str = "") -> Dict[str, Any]:
        wid = _require_str(warning_id, "warning_id", "INVALID_WARNING_ID")
        rsn = _require_str(reason, "reason", "FALSE_POSITIVE_REASON_REQUIRED")   # 無 reason 必 fail-closed
        rev = _require_str(reviewer, "reviewer", "FALSE_POSITIVE_REVIEWER_REQUIRED")
        rec: Dict[str, Any] = {"reason": rsn, "reviewer": rev}
        if str(dedup_key or "").strip():
            rec["dedup_key"] = str(dedup_key).strip()
        self._false_positives[wid] = rec
        return rec

    def list_false_positives(self) -> Tuple[Tuple[str, Dict[str, Any]], ...]:
        return tuple(sorted(self._false_positives.items()))

    @staticmethod
    def deduplicate_warnings(warnings: Sequence[ContinuityWarning]) -> Tuple[ContinuityWarning, ...]:
        """同 dedup_key 合併證據（先見值優先）、保留最高嚴重度（P0 > P1 > P2 > P3）；
        shot_ids 聯集排序。"""
        groups: Dict[str, List[ContinuityWarning]] = {}
        for w in warnings:
            groups.setdefault(w.dedup_key, []).append(w)
        out: List[ContinuityWarning] = []
        for group in groups.values():
            if len(group) == 1:
                out.append(group[0])
                continue
            best = min(group, key=lambda w: SEVERITY_ORDER[w.severity])
            contribs = [w.evidence for w in group]
            if all(isinstance(c, Mapping) for c in contribs):
                merged: Any = {}
                for c in contribs:
                    for k, v in c.items():
                        merged.setdefault(k, v)
            else:
                merged = {"contributions": contribs}
            shots = tuple(sorted(set().union(*(set(w.shot_ids) for w in group))))
            out.append(replace(best, evidence=merged, shot_ids=shots))
        return tuple(out)

    def to_json(self) -> Dict[str, Any]:
        return {"schema": "filmptr.continuity_overrides.v1",
                "whitelist": [e.to_dict() for e in self._whitelist.values()],
                "false_positives": {k: dict(v) for k, v in self._false_positives.items()}}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "OverrideStore":
        store = cls()
        for d in data.get("whitelist", []):
            store.add_whitelist(WhitelistEntry.from_dict(d))
        # K08-C 順修 1：還原誤報紀錄同样验证 reason/reviewer 非空（否则 fail-closed 拒止）。
        for k, v in (data.get("false_positives") or {}).items():
            rsn = _require_str((v or {}).get("reason"), "reason", "FALSE_POSITIVE_REASON_REQUIRED")
            rev = _require_str((v or {}).get("reviewer"), "reviewer", "FALSE_POSITIVE_REVIEWER_REQUIRED")
            rec: Dict[str, Any] = {"reason": rsn, "reviewer": rev}
            dk = str((v or {}).get("dedup_key") or "").strip()
            if dk:
                rec["dedup_key"] = dk
            store._false_positives[str(k)] = rec
        return store


class LockedAssetMutationGuard:
    """鎖定資產不可自動改寫守衛（消費 K03 語彙；fail-closed；原物件絕不改寫）。

    K08-C CLAUDE-FIX 必修 4：查詢 AssetRegistry **只放行明確的「未註冊／NOT_FOUND」**
    （AssetRegistryError code REFERENCE_ASSET_INVALID）；其他任何例外（含 version="v2"
    使 int() 抛 ValueError 之繞過企圖、未預期故障）一律 fail-closed。resolve 回傳之
    ``pinned`` 旗標＝鎖定狀態。可选 project_id：掃描該資產所有版本（防「另一版本鎖定」）。
    """

    def __init__(self, registry: Any = None, *, project_id: Any = None) -> None:
        self._registry = registry   # 可注入 asset_registry.AssetRegistry（可選）
        self._project_id = project_id

    def guard_state(self, *, locked: bool = False, status: str = "",
                    current_digest: str = "", proposed_digest: str = "") -> None:
        """locked=True 或 status ∈ {LOCKED, APPROVED_LOCKED}（K03）→ 拒止；
        受保護 digest 與提議不同→ 拒止。"""
        if locked or str(status or "").strip().upper() in _LOCKED_STATUSES:
            raise LockedAssetMutationError(
                f"資產已鎖定（locked={locked}, status={status!r}）；continuity 建議／自動修補不得改寫")
        cur = str(current_digest or "").strip().lower()
        prop = str(proposed_digest or "").strip().lower()
        if cur and prop and cur != prop:
            raise LockedAssetMutationError(
                "受保護 digest 與提議不符（ASSET_DIGEST_MISMATCH 語彙）；不得改寫")

    def _scan_all_versions_fail_closed(self, asset_id: str) -> None:
        # 可選 project_id 掃描：該 asset_id 任何版本處於 pinned（鎖定）→ fail-closed。
        if self._project_id is None:
            return
        try:
            entries = self._registry.list(self._project_id) or []
        except Exception:  # noqa: BLE001（掃描故障不放行——保守拒止）
            raise LockedAssetMutationError(
                f"registry 全版本掃描失敗（project={self._project_id!r}）；fail-closed",
                asset_id=asset_id)
        for e in entries:
            if str((e or {}).get("asset_id") or "") != str(asset_id):
                continue
            try:
                r = self._registry.resolve(asset_id, e.get("version"))
            except Exception as exc:  # noqa: BLE001
                if getattr(exc, "code", None) == "REFERENCE_ASSET_INVALID":
                    continue
                raise LockedAssetMutationError(
                    f"全版本掃描查詢異常（{type(exc).__name__}）；fail-closed", asset_id=asset_id) from exc
            if (r or {}).get("pinned"):
                raise LockedAssetMutationError(
                    f"資產 {asset_id}@{e.get('version')} 處於鎖定（pinned）狀態；任何版本鎖定即拒止",
                    asset_id=asset_id, version=e.get("version"), digest=str(r.get("digest", "")))

    def guard_registry_asset(self, asset_id: str, *, version: Any = 1,
                             proposed_digest: str = "") -> None:
        """消費 asset_registry（K08-C CLAUDE-FIX 必修 4：只放行明確未註冊）：
        - resolve 成功→ pinned 即拒止；提議 digest 與註冊不同→拒止（ASSET_PINNED_OVERRIDE 語彙）。
        - AssetRegistryError code=REFERENCE_ASSET_INVALID（明確未註冊）→ 放行（另扫描全版本）。
        - 其他任何例外（version="v2" 之 int() ValueError、未預期故障）→ fail-closed 拒止。
        """
        if self._registry is None:
            return
        try:
            rec = self._registry.resolve(asset_id, version)
        except Exception as exc:  # noqa: BLE001
            if getattr(exc, "code", None) == "REFERENCE_ASSET_INVALID":
                self._scan_all_versions_fail_closed(asset_id)   # 明確未註冊→另 scanned 其他版本
                return
            raise LockedAssetMutationError(
                f"registry 查詢發生意外（{type(exc).__name__}: {exc}）；fail-closed"
                "（只放行明確未註冊 REFERENCE_ASSET_INVALID）",
                asset_id=asset_id, version=version) from exc
        if (rec or {}).get("pinned"):
            raise LockedAssetMutationError(
                f"資產 {asset_id}@{version} 处于鎖定（pinned）狀態；自動改寫被拒止（fail-closed）",
                asset_id=asset_id, version=version, digest=str((rec or {}).get("digest", "")))
        cur = str((rec or {}).get("digest") or "").strip().lower()
        prop = str(proposed_digest or "").strip().lower()
        if not prop or prop != cur:
            raise LockedAssetMutationError(
                f"資產 {asset_id}@{version} 已註冊（引用中）；提議覆寫不同 digest 被拒止"
                "（ASSET_PINNED_OVERRIDE 語彙）",
                asset_id=asset_id, version=version, digest=cur)
        self._scan_all_versions_fail_closed(asset_id)


__all__ = [
    "LAYERS", "SEVERITIES", "SEVERITY_ORDER", "APPROVAL_STATES",
    "ContinuityError", "LockedAssetMutationError",
    "ContinuityWarning", "WhitelistEntry", "OverrideStore", "LockedAssetMutationGuard",
]