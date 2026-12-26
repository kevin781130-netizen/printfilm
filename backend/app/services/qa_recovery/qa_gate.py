"""K10｜QA Gate：P0–P3 分級＋11 域硬阻斷＋受控 Auto-Rework 狀態機（純 stdlib）。

重錨 ``36f6c02d247bdd8dabea130757b9a9ffd76e092f``（KNIFE 09 結案 HEAD）。
K10-CLAUDE-FIX（W1159）加固：鎖定資產缺陷直接停止绝不 regenerate；預算呼叫前檢查；
validate 回傳嚴格缺陷集合；locked_asset_ids 拒裸字串；核准比對受信任作者欄（身分由
呼叫端擔保）。沿用 K08 ``ContinuityWarning``／``ContinuityError`` 語彙，不重造連戲規則。
**禁止自動放寬 QA 門檻**：刻意不提供 ``relax_gate``／``skip_p0`` 或任何繞過参数。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

# ---------------------------------------------------------------- 分級與域
SEVERITIES: Tuple[str, ...] = ("P0", "P1", "P2", "P3")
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


def _strict_money(value, name: str) -> float:
    """嚴格有限非負數（拒 bool／NaN／inf／負數／非數字）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise QaError(f"INVALID_{name}", f"{name} 必須是有限非負數（得到 {value!r}）")
    v = float(value)
    if math.isnan(v) or math.isinf(v) or v < 0:
        raise QaError(f"INVALID_{name}", f"{name} 必須是有限非負數（得到 {value!r}）")
    return v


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
    """QA Gate 裁決（decision ∈ PASS|BLOCK）。"""

    decision: str
    code: str
    findings: Tuple[QaFinding, ...] = ()
    blocking: Tuple[QaFinding, ...] = ()

    @property
    def passed(self) -> bool:
        return self.decision == "PASS"


class QaGate:
    """QA Gate 硬阻斷：任何 P0→``P0_STOP``；鎖定資產缺陷→直接停止；無任何放寬参数。"""

    # 刻意設計：__init__ 只有唯讀設定——不存在 relax_gate／skip_p0／threshold 之类绕过开關。

    def __init__(self, *, locked_asset_ids: Sequence[str] = ()) -> None:
        # Q6：拒收裸字串（"hero" 会被拆成字元静默失效）；必為集合序列且元素非空字串。
        if isinstance(locked_asset_ids, (str, bytes)):
            raise QaError("INVALID_LOCKED_ASSET_IDS",
                          "locked_asset_ids 必為集合序列（拒收裸字串）")
        if not isinstance(locked_asset_ids, (set, frozenset, tuple, list)):
            raise QaError("INVALID_LOCKED_ASSET_IDS",
                          f"locked_asset_ids 型別非法：{type(locked_asset_ids).__name__}")
        ids = []
        for a in locked_asset_ids:
            if not isinstance(a, str) or not a.strip():
                raise QaError("INVALID_LOCKED_ASSET_IDS",
                              f"locked_asset_ids 元素必為非空字串（得到 {a!r}）")
            ids.append(a.strip())
        self._locked = frozenset(ids)

    def is_locked(self, asset_id: str) -> bool:
        # 條件 4：比對前 .strip()（與集合内元素一致，防 "hero " 绕過鎖定）。
        return str(asset_id or "").strip() in self._locked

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
def _strict_max_retries(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise QaError("INVALID_MAX_RETRIES",
                      f"max_retries 必須是非負 int（得到 {value!r}）")
    return int(value)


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
    Regenerate→Revalidate→Accept。P0／鎖定資產立即停止不返工；預算呼叫前檢查；
    核准比對受信任作者欄（身分由呼叫端擔保）。"""

    def __init__(self, *, gate: QaGate, max_retries: int = 2, max_cost_usd: float = 10.0,
                 unit_cost: float = 0.5) -> None:
        self._gate = gate
        self._max_retries = _strict_max_retries(max_retries)
        self._max_cost = _strict_money(max_cost_usd, "MAX_COST_USD")
        if self._max_cost <= 0:
            raise QaError("INVALID_MAX_COST_USD", "max_cost_usd 必須是有限正數")
        self._unit_cost = _strict_money(unit_cost, "UNIT_COST")

    def run(self, *, task_id: str, validate, regenerate=None, author_id: str = "",
            requires_human_approval: bool = False, approver_role: str = "",
            approver_id: str = "", cost_so_far: float = 0.0) -> ReworkOutcome:
        """跑一輪返工循环。``validate(attempt, category)`` 回傳缺陷集合（必為
        list/tuple 且元素全為 QaFinding——None 或非序列 fail-closed 拒止，绝不視作無缺陷）。
        ``author_id``：受信任作者欄（由呼叫端擔保；身分不在本進程驗證）——
        approver 正規化後等於作者→自核准拒止。"""
        if not str(task_id or "").strip():
            raise QaError("INVALID_TASK_ID", "task_id 必須是非空字串")
        if not isinstance(requires_human_approval, bool):
            raise QaError("INVALID_APPROVAL_FLAG", "requires_human_approval 必嚴格為 bool")
        cost = _strict_money(cost_so_far, "COST_SO_FAR")
        # Q5：核准严格校验——角色必 human、id 非空、且不得是作者本人（正規化比對）。
        if requires_human_approval:
            role = str(approver_role or "").strip().lower()
            if role != "human":
                raise QaError("BOT_APPROVAL_FORBIDDEN",
                              "返工核准角色必須是 human（bot／agent 代核准 fail-closed）")
            aid = str(approver_id or "").strip()
            if not aid:
                raise QaError("INVALID_APPROVER_ID", "approver_id 必須是非空字串")
            # 條件 1：author_id 必非空（防省略 author_id 略過自核准檢查）。
            author = str(author_id or "").strip()
            if not author:
                raise QaError("INVALID_AUTHOR_ID",
                              "requires_human_approval 時 author_id 必須是非空字串")
            if aid.casefold() == author.casefold():
                raise QaError("SELF_APPROVAL_FORBIDDEN",
                              f"核准者 {aid!r} 不得是作者本人（大小寫不敏感）")
        history: List[str] = ["generate"]
        attempts = 0
        findings = self._strict_findings(validate(0, "model"))
        while True:
            history.append("validate")
            result = self._gate.evaluate(findings)
            if result.passed:
                history.append("accept")
                return ReworkOutcome("accepted", "", attempts, cost, tuple(history))
            history.append("detect")
            # Q1：鎖定資產缺陷→直接停止，绝不呼叫 regenerate。
            if result.code == "LOCKED_ASSET_MUTATION_FORBIDDEN":
                return ReworkOutcome("stopped", result.code, attempts, cost, tuple(history))
            if result.code == "P0_STOP":
                return ReworkOutcome("stopped", "P0_STOP", attempts, cost, tuple(history))
            if attempts >= self._max_retries:
                return ReworkOutcome("stopped", "MAX_RETRIES_EXCEEDED", attempts, cost,
                                     tuple(history))
            # Q2/Q3：預算**呼叫前**檢查——cost＋單次＞上限即停（绝不超 spends）。
            if cost + self._unit_cost > self._max_cost:
                return ReworkOutcome("stopped", "COST_LIMIT_EXCEEDED", attempts, cost,
                                     tuple(history))
            category = "model"
            if findings:
                category = findings[0].category or classify_failure(findings[0].message)
            history.extend(["classify", "suggest"])
            if requires_human_approval:
                history.append("approval")               # 闸已在前面；此處僅日誌
            history.extend(["regenerate", "revalidate"])
            attempts += 1
            cost += self._unit_cost
            if regenerate is not None:
                regenerate(attempts, category)
            findings = self._strict_findings(validate(attempts, category))

    @staticmethod
    def _strict_findings(value) -> List[QaFinding]:
        """Q4：validate 回傳必為明確缺陷集合——None／非序列／含非 QaFinding 一律拒止。"""
        if value is None or isinstance(value, (str, bytes)) \
                or not isinstance(value, (list, tuple)):
            raise QaError("INVALID_VALIDATION_RESULT",
                          f"validate 回傳必為缺陷集合 list/tuple（得到 {type(value).__name__}）")
        items = list(value)
        for f in items:
            if not isinstance(f, QaFinding):
                raise QaError("INVALID_VALIDATION_RESULT",
                              f"validate 回傳元素必為 QaFinding（得到 {type(f).__name__}）")
        return items


__all__ = ["SEVERITIES", "QA_DOMAINS", "REWORK_CATEGORIES",
           "QaError", "QaFinding", "GateResult", "QaGate", "AutoReworkEngine",
           "classify_failure"]
