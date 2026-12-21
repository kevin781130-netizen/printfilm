"""K10｜QA Gate：P0–P3 分級＋11 域硬阻斷＋受控 Auto-Rework 狀態機（純 stdlib）。

重錨 ``36f6c02d247bdd8dabea130757b9a9ffd76e092f``（KNIFE 09 結案 HEAD）。
沿用 K08 ``ContinuityWarning``／``ContinuityError`` 語彙（LOCKED_ASSET_MUTATION_FORBIDDEN），
不重造連戲規則。**禁止自動放寬 QA 門檻**：本模組刻意不提供 ``relax_gate``／``skip_p0``
或任何繞過參數；鎖定資產不可自動修改。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------- 分級與域
SEVERITIES: Tuple[str, ...] = ("P0", "P1", "P2", "P3")
_SEV_ORDER: Dict[str, int] = {n: i for i, n in enumerate(SEVERITIES)}
QA_DOMAINS: Tuple[str, ...] = (
    "character", "costume", "scene", "camera", "continuity", "audio", "timeline",
    "render", "model_output", "project_integrity", "product_brand")
# 失敗原因分類（返工建議用）
REWORK_CATEGORIES: Tuple[str, ...] = (
    "identity", "asset", "audio", "timeline", "model", "integrity", "security")
_CATEGORY_HINTS: Dict[str, str] = {
    "identity": "identity", "face": "identity", "character": "identity",
    "asset": "asset", "prop": "asset", "costume": "asset",
    "audio": "audio", "sound": "audio", "voice": "audio",
    "timeline": "timeline", "clip": "timeline", "sequence": "timeline",
    "model": "model", "render": "model", "output": "model",
    "integrity": "integrity", "corrupt": "integrity", "database": "integrity",
    "security": "security", "credential": "security", "leak": "security"}


class QaError(ValueError):
    """QA Gate／返工失败；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class QaFinding:
    """單項 QA 發現（嚴格驗證；frozen）。``domain`` 必在 11 域内；``severity`` ∈ P0–P3。"""

    finding_id: str
    domain: str
    severity: str
    message: str
    asset_id: str = ""
    locked_asset: bool = False
    category: str = ""           # 可空；空则由 classify_failure 推定

    def __post_init__(self) -> None:
        for name in ("finding_id", "domain", "severity", "message"):
            if not str(getattr(self, name) or "").strip():
                raise QaError("INVALID_FINDING", f"{name} 必須是非空字串")
        if self.domain not in QA_DOMAINS:
            raise QaError("INVALID_QA_DOMAIN", f"domain {self.domain!r} 必須 ∈ 11 QA 域")
        if self.severity not in SEVERITIES:
            raise QaError("INVALID_SEVERITY", f"severity {self.severity!r} 必須 ∈ P0–P3")
        if not isinstance(self.locked_asset, bool):
            raise QaError("INVALID_FINDING", "locked_asset 必嚴格為 bool")
        if self.category and self.category not in REWORK_CATEGORIES:
            raise QaError("INVALID_REWORK_CATEGORY",
                          f"category {self.category!r} 必須 ∈ {REWORK_CATEGORIES}")


def classify_failure(reason: str) -> str:
    """失敗原因→返工分類（identity/asset/audio/timeline/model/integrity/security）。"""
    text = str(reason or "").strip().lower()
    for hint, cat in _CATEGORY_HINTS.items():
        if hint in text:
            return cat
    return "model"


@dataclass
class GateResult:
    """QA Gate 裁決（不可變语义；decision ∈ PASS|BLOCK）。"""

    decision: str
    code: str
    findings: Tuple[QaFinding, ...] = ()
    blocking: Tuple[QaFinding, ...] = ()

    @property
    def passed(self) -> bool:
        return self.decision == "PASS"


class QaGate:
    """QA Gate 硬阻斷：任何 P0→``P0_STOP``；任何未達標輸出必阻斷；無任何放寬參數。"""

    # 刻意設計：__init__ 只有唯讀設定——不存在 relax_gate／skip_p0／threshold 之类绕过开關。

    def __init__(self, *, locked_asset_ids: Sequence[str] = ()) -> None:
        self._locked = frozenset(str(a) for a in locked_asset_ids)

    def is_locked(self, asset_id: str) -> bool:
        return str(asset_id or "") in self._locked

    def evaluate(self, findings: Sequence[QaFinding]) -> GateResult:
        """硬阻斷裁決：任一 P0→BLOCK/P0_STOP；鎖定資產缺陷→LOCKED_ASSET_MUTATION_FORBIDDEN。"""
        items = tuple(findings or ())
        p0 = [f for f in items if f.severity == "P0"]
        if p0:
            return GateResult("BLOCK", "P0_STOP", items, tuple(p0))
        locked = [f for f in items if f.locked_asset or self.is_locked(f.asset_id)]
        if locked:
            # K08 語彙沿用：鎖定資產不可自動修改——缺陷存在即阻斷（不自動修）。
            return GateResult("BLOCK", "LOCKED_ASSET_MUTATION_FORBIDDEN", items, tuple(locked))
        if items:
            return GateResult("BLOCK", "QA_BELOW_THRESHOLD", items, items)
        return GateResult("PASS", "QA_PASSED", items, ())


# ---------------------------------------------------------------- Auto-Rework 狀態機
REWORK_STATES: Tuple[str, ...] = (
    "generate", "validate", "detect", "classify", "suggest",
    "approval", "regenerate", "revalidate", "accept")


def _strict_max_retries(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise QaError("INVALID_MAX_RETRIES",
                      f"max_retries 必須是非負 int（得到 {value!r}）")
    return int(value)


def _strict_max_cost(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise QaError("INVALID_MAX_COST", f"max_cost_usd 必須是有限正數（得到 {value!r}）")
    v = float(value)
    if math.isnan(v) or math.isinf(v) or v <= 0:
        raise QaError("INVALID_MAX_COST", f"max_cost_usd 必須是有限正數（得到 {value!r}）")
    return v


@dataclass
class ReworkOutcome:
    """返工结果：state ∈ accepted|stopped；``code`` 為停止原因（可空）。"""

    state: str
    code: str = ""
    attempts: int = 0
    cost_usd: float = 0.0
    history: Tuple[str, ...] = field(default_factory=tuple)


class AutoReworkEngine:
    """受控返工狀態機：Generate→Validate→Detect→Classify→Suggest→Approval→
    Regenerate→Revalidate→Accept。P0 立即停止不返工；上限硬閘門；bot 不可代核准。"""

    def __init__(self, *, gate: QaGate, max_retries: int = 2, max_cost_usd: float = 10.0,
                 cost_per_attempt: float = 0.5) -> None:
        self._gate = gate
        self._max_retries = _strict_max_retries(max_retries)
        self._max_cost = _strict_max_cost(max_cost_usd)
        self._cost_per_attempt = _strict_max_cost(cost_per_attempt)

    def run(self, *, task_id: str, validate, regenerate=None,
            requires_human_approval: bool = False, approver_role: str = "",
            approver_id: str = "", cost_so_far: float = 0.0) -> ReworkOutcome:
        """跑一輪返工循环。``validate(findings)->GateResult`` 為验证回调；
        ``regenerate(attempt, category)`` 可选（缺省纯重跑）。"""
        if not str(task_id or "").strip():
            raise QaError("INVALID_TASK_ID", "task_id 必須是非空字串")
        if not isinstance(requires_human_approval, bool):
            raise QaError("INVALID_APPROVAL_FLAG", "requires_human_approval 必嚴格為 bool")
        if cost_so_far < 0 or isinstance(cost_so_far, bool):
            raise QaError("INVALID_COST_SO_FAR", f"cost_so_far 非法：{cost_so_far!r}")
        # 需人工核准時：核准闸在循环**之前**（bot 代核准绝不进入返工）。
        if requires_human_approval:
            role = str(approver_role or "").strip().lower()
            if role != "human":
                raise QaError("BOT_APPROVAL_FORBIDDEN",
                              "返工核准角色必須是 human（bot／agent 代核准 fail-closed）")
            if not str(approver_id or "").strip():
                raise QaError("INVALID_APPROVER_ID", "approver_id 必須是非空字串")
        history: List[str] = ["generate"]
        attempts = 0
        cost = float(cost_so_far)
        # 初次验证（Generate 後的第一次 Validate）。
        findings: List[QaFinding] = list(validate(0, "model") or ())
        while True:
            history.append("validate")
            result = self._gate.evaluate(findings)
            if result.passed:
                history.append("accept")
                return ReworkOutcome("accepted", "", attempts, cost, tuple(history))
            if result.code == "P0_STOP":
                # P0 立即停止——绝不返工。
                history.append("detect")
                return ReworkOutcome("stopped", "P0_STOP", attempts, cost, tuple(history))
            history.append("detect")
            if attempts >= self._max_retries:
                return ReworkOutcome("stopped", "MAX_RETRIES_EXCEEDED", attempts, cost,
                                     tuple(history))
            if cost >= self._max_cost:
                return ReworkOutcome("stopped", "COST_LIMIT_EXCEEDED", attempts, cost,
                                     tuple(history))
            category = "model"
            if findings:
                category = findings[0].category or classify_failure(findings[0].message)
            history.extend(["classify", "suggest"])
            if requires_human_approval:
                history.append("approval")               # 迴圈内僅記日誌（闸已在前面）
            history.extend(["regenerate", "revalidate"])
            attempts += 1
            cost += self._cost_per_attempt
            if regenerate is not None:
                regenerate(attempts, category)
            findings = list(validate(attempts, category) or ())
            if findings:
                # 鎖定資產在返工中被触碰→拒止（K08 語彙）。
                for f in findings:
                    if f.locked_asset or self._gate.is_locked(f.asset_id):
                        return ReworkOutcome("stopped", "LOCKED_ASSET_MUTATION_FORBIDDEN",
                                             attempts, cost, tuple(history))

    @property
    def states(self) -> Tuple[str, ...]:
        return REWORK_STATES


__all__ = ["SEVERITIES", "QA_DOMAINS", "REWORK_CATEGORIES", "REWORK_STATES",
           "QaError", "QaFinding", "GateResult", "QaGate", "AutoReworkEngine",
           "classify_failure"]
