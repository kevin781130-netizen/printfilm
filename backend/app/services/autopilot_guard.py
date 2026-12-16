"""KNIFE-09 Autopilot 有界編排護欄（純邏輯狀態機，零既有檔案侵入）。

設計邊界（依 ARCHITECTURE_TARGET / DEPENDENCY_GRAPH）：
- 不另起第二套 Agent Runtime／Scheduler／Canvas；本模組只是一個可被既有
  runtime 在「自動派發前」呼叫的授權閘門（guard）與生命週期狀態機。
- Fail-closed 鐵律：
  * 無有效 Visual QC PASS（KNIFE-05 verdict 非 "PASS"）→ 禁止放行，轉 PAUSED_FOR_REVIEW。
  * 預算／重試次數／時間任一硬限超限 → 立即 STOPPED_* 強制中止，絕不透支。
  * 沿用 production_lifecycle.classify_failure 的 auto_retry=False 哲學：
    本護欄永不自行重派；不可重試錯誤立即隔離停止（STOPPED_ERROR）。
- KNIFE-05 接線：``visual_qc_verdict`` 接受字串或具 ``value`` 的列舉，
  僅字面 "PASS"（大小寫不敏感）視為通過；NOT_RUN/BLOCKED/FAIL/REVIEW_REQUIRED/
  EXTERNAL_BLOCKED/None 一律 fail-closed。
- KNIFE-06 接線：``gpu_ready`` 僅在呼叫端以 GPU Lease／實機證據確認 True 時放行
  （require_gpu_readiness_verified 預設 True）；本模組不自行探測 GPU。
- KNIFE-07 接線：授權契約的 project_id／allowed_models／generate 閘門語意與
  Agent MCP scope 對齊；派發結果由呼叫端以 AgentServiceToken 身分執行。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Callable, Iterable

# ---------------------------------------------------------------------------
# 狀態與錯誤
# ---------------------------------------------------------------------------


class AutopilotState(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    RESUMED = "RESUMED"
    PAUSED_FOR_REVIEW = "PAUSED_FOR_REVIEW"
    CANCELLED = "CANCELLED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    STOPPED_BUDGET_EXCEEDED = "STOPPED_BUDGET_EXCEEDED"
    STOPPED_RETRY_EXCEEDED = "STOPPED_RETRY_EXCEEDED"
    STOPPED_TIMEOUT = "STOPPED_TIMEOUT"
    STOPPED_QC_BLOCKED = "STOPPED_QC_BLOCKED"
    STOPPED_ERROR = "STOPPED_ERROR"


TERMINAL_STATES = frozenset(
    {
        AutopilotState.CANCELLED,
        AutopilotState.COMPLETED,
        AutopilotState.FAILED,
        AutopilotState.STOPPED_BUDGET_EXCEEDED,
        AutopilotState.STOPPED_RETRY_EXCEEDED,
        AutopilotState.STOPPED_TIMEOUT,
        AutopilotState.STOPPED_QC_BLOCKED,
        AutopilotState.STOPPED_ERROR,
    }
)
_ACTIVE_STATES = frozenset({AutopilotState.RUNNING, AutopilotState.RESUMED})

# 不可自動重試錯誤類別：沿用 classify_failure auto_retry=False 哲學，
# 並補齊其未細分的 auth/quota/invalid_input/vram_insufficient（對照表見 _classify）。
NON_RETRYABLE_CATEGORIES = frozenset(
    {
        "permanent",
        "billing",
        "auth",
        "quota",
        "invalid_input",
        "vram_insufficient",
        "permission",
        "unauthorized",
        "forbidden",
    }
)


class AutopilotConfigError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


class AutopilotTransitionError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


# ---------------------------------------------------------------------------
# 授權契約
# ---------------------------------------------------------------------------


def _require_int(name: str, value: Any, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AutopilotConfigError("INVALID_AUTHORIZATION", f"{name} must be an integer")
    if value < minimum:
        raise AutopilotConfigError("INVALID_AUTHORIZATION", f"{name} must be >= {minimum}")
    return value


@dataclass(frozen=True)
class AutopilotAuthorization:
    """有界授權契約：專案、模型白名單與三項硬限（費用／重試／時間）皆必填。"""

    project_id: int
    allowed_models: frozenset[str]
    max_cost_fen: int
    max_retries_per_shot: int
    max_total_retries: int
    max_duration_sec: float
    require_visual_qc_pass: bool = True
    require_gpu_readiness_verified: bool = True

    def __post_init__(self) -> None:
        _require_int("project_id", self.project_id, minimum=1)
        models = self.allowed_models
        if isinstance(models, (str, bytes)) or not isinstance(models, Iterable):
            raise AutopilotConfigError("INVALID_AUTHORIZATION", "allowed_models must be a collection of model ids")
        normalized = frozenset(str(m).strip() for m in models if str(m).strip())
        if not normalized:
            raise AutopilotConfigError("INVALID_AUTHORIZATION", "allowed_models must not be empty")
        object.__setattr__(self, "allowed_models", normalized)
        _require_int("max_cost_fen", self.max_cost_fen, minimum=1)
        _require_int("max_retries_per_shot", self.max_retries_per_shot, minimum=0)
        _require_int("max_total_retries", self.max_total_retries, minimum=0)
        if isinstance(self.max_duration_sec, bool) or not isinstance(self.max_duration_sec, (int, float)):
            raise AutopilotConfigError("INVALID_AUTHORIZATION", "max_duration_sec must be a number")
        if float(self.max_duration_sec) <= 0:
            raise AutopilotConfigError("INVALID_AUTHORIZATION", "max_duration_sec must be > 0")
        object.__setattr__(self, "max_duration_sec", float(self.max_duration_sec))
        for flag in ("require_visual_qc_pass", "require_gpu_readiness_verified"):
            if not isinstance(getattr(self, flag), bool):
                raise AutopilotConfigError("INVALID_AUTHORIZATION", f"{flag} must be a bool")


# ---------------------------------------------------------------------------
# 決策與稽核
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GuardDecision:
    allowed: bool
    code: str
    reason: str
    state: AutopilotState
    estimated_cost_fen: int = 0
    spent_fen: int = 0


@dataclass(frozen=True)
class GuardAuditEvent:
    seq: int
    event: str
    from_state: AutopilotState
    to_state: AutopilotState
    reason: str
    spent_fen: int
    total_retries: int
    elapsed_sec: float
    details: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 失敗分類（KNIFE-09 適配層；底層沿用既有 classify_failure）
# ---------------------------------------------------------------------------


def _fallback_classify(error_type: str | None, error_message: str | None, *, shot_status: str | None = None) -> dict[str, Any]:
    """無法載入既有 classify_failure 時的保守在地分類（fail-closed）。"""
    etype, msg = str(error_type or ""), str(error_message or "")
    if etype in {"PermissionError", "ValueError", "TypeError", "KeyError", "MediaValidationError", "ValidationError"}:
        return {"category": "permanent", "retryable": False, "auto_retry": False, "error_type": etype, "error_message": msg}
    return {"category": "unknown", "retryable": True, "auto_retry": False, "error_type": etype, "error_message": msg}


def classify_for_autopilot(
    error_type: str | None,
    error_message: str | None,
    *,
    shot_status: str | None = None,
    classifier: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """在既有 classify_failure 之上補齊 KNIFE-09 需要的不可重試類別。

    classify_failure 現行類別（unknown/qc_failed/cancelled/rate_limited/
    provider_5xx/billing/upstream_timeout/worker_lost/gpu_lease/transient/
    permanent）之外，依錯誤文字補映射 auth/quota/invalid_input/
    vram_insufficient，使其落入 NON_RETRYABLE_CATEGORIES。
    """
    fn = classifier
    if fn is None:
        try:
            from app.printfilm_studio.production_lifecycle import classify_failure

            fn = classify_failure
        except Exception:  # noqa: BLE001 — 載入失敗時退回保守分類，仍 auto_retry=False
            fn = _fallback_classify
    result = fn(error_type, error_message, shot_status=shot_status)
    category = str(result.get("category") or "unknown")
    msg = str(error_message or "")
    low = msg.lower()
    etype = str(error_type or "")
    if "vram" in low or "out of memory" in low or "cuda" in low:
        category, retryable = "vram_insufficient", False
    elif "401" in msg or "unauthorized" in low or "unauthenticated" in low:
        category, retryable = "auth", False
    elif "403" in msg or "forbidden" in low or etype == "PermissionError":
        category, retryable = "auth", False
    elif "quota" in low or "insufficient_quota" in low:
        category, retryable = "quota", False
    elif "invalid" in low and ("input" in low or "request" in low or "parameter" in low):
        category, retryable = "invalid_input", False
    else:
        retryable = bool(result.get("retryable", True)) and category not in NON_RETRYABLE_CATEGORIES
    return {
        "category": category,
        "retryable": retryable,
        "auto_retry": False,  # 鐵律：護欄永不自動重派，重試必須經 authorize_retry 顯式授權
        "error_type": etype,
        "error_message": msg[:500],
    }


def _verdict_is_pass(verdict: Any) -> bool:
    value = getattr(verdict, "value", verdict)
    return isinstance(value, str) and value.strip().upper() == "PASS"


# ---------------------------------------------------------------------------
# Session 狀態機
# ---------------------------------------------------------------------------


class AutopilotSession:
    """單一專案的有界 Autopilot 生命週期：授權、記帳、稽核（append-only）。"""

    def __init__(
        self,
        authorization: AutopilotAuthorization,
        *,
        clock: Callable[[], float] | None = None,
        failure_classifier: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        if not isinstance(authorization, AutopilotAuthorization):
            raise AutopilotConfigError("INVALID_AUTHORIZATION", "authorization must be AutopilotAuthorization")
        self._auth = authorization
        self._clock = clock or time.monotonic
        self._classifier = failure_classifier
        self._state = AutopilotState.CREATED
        self._spent_fen = 0
        self._total_retries = 0
        self._retries_by_shot: dict[str, int] = {}
        self._events: list[GuardAuditEvent] = []
        self._accumulated_active_sec = 0.0
        self._active_since: float | None = None

    # -- 屬性 ---------------------------------------------------------------
    @property
    def authorization(self) -> AutopilotAuthorization:
        return self._auth

    @property
    def state(self) -> AutopilotState:
        return self._state

    @property
    def spent_fen(self) -> int:
        return self._spent_fen

    @property
    def total_retries(self) -> int:
        return self._total_retries

    @property
    def elapsed_active_sec(self) -> float:
        self._refresh_elapsed()
        return self._accumulated_active_sec

    @property
    def audit_events(self) -> tuple[GuardAuditEvent, ...]:
        return tuple(self._events)

    def retries_for_shot(self, shot_id: str) -> int:
        return self._retries_by_shot.get(str(shot_id), 0)

    def snapshot(self) -> dict[str, Any]:
        return {
            "project_id": self._auth.project_id,
            "state": self._state.value,
            "spent_fen": self._spent_fen,
            "max_cost_fen": self._auth.max_cost_fen,
            "total_retries": self._total_retries,
            "max_total_retries": self._auth.max_total_retries,
            "retries_by_shot": dict(self._retries_by_shot),
            "elapsed_active_sec": self.elapsed_active_sec,
            "max_duration_sec": self._auth.max_duration_sec,
            "audit_event_count": len(self._events),
        }

    # -- 時間處理 -----------------------------------------------------------
    def _refresh_elapsed(self) -> None:
        if self._state in _ACTIVE_STATES and self._active_since is not None:
            now = float(self._clock())
            self._accumulated_active_sec += max(0.0, now - self._active_since)
            self._active_since = now

    def _time_exceeded(self) -> bool:
        return self.elapsed_active_sec > self._auth.max_duration_sec

    # -- 稽核與轉移 ---------------------------------------------------------
    def _record(self, event: str, from_state: AutopilotState, reason: str, details: dict[str, Any] | None = None) -> None:
        self._events.append(
            GuardAuditEvent(
                seq=len(self._events) + 1,
                event=event,
                from_state=from_state,
                to_state=self._state,
                reason=reason,
                spent_fen=self._spent_fen,
                total_retries=self._total_retries,
                elapsed_sec=self._accumulated_active_sec,
                details=dict(details or {}),
            )
        )

    def _transition(self, new_state: AutopilotState, event: str, reason: str, details: dict[str, Any] | None = None) -> None:
        self._refresh_elapsed()
        from_state = self._state
        was_active = from_state in _ACTIVE_STATES
        self._state = new_state
        if was_active:
            self._active_since = None
        if new_state in _ACTIVE_STATES:
            self._active_since = float(self._clock())
        self._record(event, from_state, reason, details)

    def _require(self, allowed: Iterable[AutopilotState], action: str) -> None:
        if self._state in TERMINAL_STATES:
            raise AutopilotTransitionError("TERMINAL_STATE", f"cannot {action} from terminal state {self._state.value}")
        if self._state not in allowed:
            raise AutopilotTransitionError(
                "INVALID_TRANSITION", f"cannot {action} from state {self._state.value}"
            )

    # -- 生命週期 -----------------------------------------------------------
    def start(self, reason: str = "autopilot started") -> None:
        self._require({AutopilotState.CREATED}, "start")
        self._transition(AutopilotState.RUNNING, "STARTED", reason)

    def pause(self, reason: str = "paused by operator") -> None:
        self._require(_ACTIVE_STATES, "pause")
        self._transition(AutopilotState.PAUSED, "PAUSED", reason)

    def resume(self, reason: str = "resumed by operator") -> None:
        self._require({AutopilotState.PAUSED}, "resume")
        self._transition(AutopilotState.RESUMED, "RESUMED", reason)

    def resume_after_review(self, *, visual_qc_verdict: Any, reason: str = "review passed") -> None:
        """PAUSED_FOR_REVIEW 專用恢復：必須重新取得 Visual QC PASS（若授權要求）。"""
        self._require({AutopilotState.PAUSED_FOR_REVIEW}, "resume_after_review")
        if self._auth.require_visual_qc_pass and not _verdict_is_pass(visual_qc_verdict):
            raise AutopilotTransitionError(
                "QC_NOT_PASSED", "resume_after_review requires a PASS visual QC verdict"
            )
        self._transition(AutopilotState.RESUMED, "RESUMED_AFTER_REVIEW", reason)

    def cancel(self, reason: str = "cancelled by operator") -> None:
        if self._state in TERMINAL_STATES:
            raise AutopilotTransitionError("TERMINAL_STATE", f"cannot cancel from terminal state {self._state.value}")
        if self._state is AutopilotState.CREATED:
            raise AutopilotTransitionError("INVALID_TRANSITION", "cannot cancel before start")
        self._transition(AutopilotState.CANCELLED, "CANCELLED", reason)

    def complete(self, reason: str = "autopilot completed") -> None:
        self._require(_ACTIVE_STATES | {AutopilotState.PAUSED}, "complete")
        self._transition(AutopilotState.COMPLETED, "COMPLETED", reason)

    def fail(self, reason: str) -> None:
        self._require(_ACTIVE_STATES | {AutopilotState.PAUSED, AutopilotState.PAUSED_FOR_REVIEW}, "fail")
        self._transition(AutopilotState.FAILED, "FAILED", reason)

    # -- 派發授權 -----------------------------------------------------------
    def _deny(self, code: str, reason: str, *, estimated_cost_fen: int = 0) -> GuardDecision:
        return GuardDecision(
            allowed=False, code=code, reason=reason, state=self._state,
            estimated_cost_fen=estimated_cost_fen, spent_fen=self._spent_fen,
        )

    def check_time_limits(self, reason: str = "max duration exceeded") -> bool:
        """已逾時則轉 STOPPED_TIMEOUT 並回 True（供輪詢迴圈主動呼叫）。"""
        if self._state in _ACTIVE_STATES and self._time_exceeded():
            self._transition(AutopilotState.STOPPED_TIMEOUT, "STOPPED_TIMEOUT", reason)
            return True
        return False

    def can_dispatch(
        self,
        *,
        project_id: int,
        model_id: str,
        estimated_cost_fen: int,
        shot_id: str | None = None,
        visual_qc_verdict: Any = None,
        gpu_ready: bool | None = None,
    ) -> GuardDecision:
        """派發前授權檢查（fail-closed）；通過時「預扣」估價至 spent_fen。

        spend 與授權同一呼叫完成，避免 check-then-act 透支；拒絕時不記帳，
        例外：QC 未過（轉 PAUSED_FOR_REVIEW）與超限（轉 STOPPED_*）會改變狀態。
        """
        if isinstance(estimated_cost_fen, bool) or not isinstance(estimated_cost_fen, int) or estimated_cost_fen < 0:
            return self._deny("INVALID_ESTIMATE", "estimated_cost_fen must be a non-negative integer")
        if self._state in TERMINAL_STATES:
            return self._deny("TERMINAL_STATE", f"session is {self._state.value}; dispatch forbidden", estimated_cost_fen=estimated_cost_fen)
        if self._state not in _ACTIVE_STATES:
            return self._deny("SESSION_NOT_RUNNING", f"session is {self._state.value}; dispatch forbidden", estimated_cost_fen=estimated_cost_fen)
        if int(project_id) != self._auth.project_id:
            return self._deny("PROJECT_MISMATCH", f"project {project_id} is outside authorization", estimated_cost_fen=estimated_cost_fen)
        if str(model_id) not in self._auth.allowed_models:
            from_state = self._state
            self._record("DISPATCH_DENIED", from_state, f"model {model_id!r} not in allowed_models")
            return self._deny("MODEL_NOT_ALLOWED", f"model {model_id!r} is not allowlisted", estimated_cost_fen=estimated_cost_fen)

        if self._time_exceeded():
            self._transition(AutopilotState.STOPPED_TIMEOUT, "STOPPED_TIMEOUT", "max_duration_sec exceeded")
            return self._deny("TIMEOUT_EXCEEDED", "max_duration_sec exceeded", estimated_cost_fen=estimated_cost_fen)

        if self._auth.require_visual_qc_pass and not _verdict_is_pass(visual_qc_verdict):
            verdict_label = getattr(visual_qc_verdict, "value", visual_qc_verdict)
            self._transition(
                AutopilotState.PAUSED_FOR_REVIEW, "PAUSED_FOR_REVIEW",
                f"visual QC verdict {verdict_label!r} is not PASS; human review required",
                {"shot_id": shot_id, "visual_qc_verdict": str(verdict_label)},
            )
            return self._deny("QC_NOT_PASSED", "visual QC PASS verdict required before dispatch", estimated_cost_fen=estimated_cost_fen)

        if self._auth.require_gpu_readiness_verified and gpu_ready is not True:
            self._record("DISPATCH_DENIED", self._state, "GPU readiness not verified")
            return self._deny("GPU_NOT_READY", "verified GPU readiness required before dispatch", estimated_cost_fen=estimated_cost_fen)

        if self._spent_fen + estimated_cost_fen > self._auth.max_cost_fen:
            self._transition(
                AutopilotState.STOPPED_BUDGET_EXCEEDED, "STOPPED_BUDGET_EXCEEDED",
                f"estimated {estimated_cost_fen} + spent {self._spent_fen} exceeds max_cost_fen {self._auth.max_cost_fen}",
                {"shot_id": shot_id},
            )
            return self._deny("BUDGET_EXCEEDED", "max_cost_fen hard limit would be exceeded", estimated_cost_fen=estimated_cost_fen)

        self._spent_fen += estimated_cost_fen
        self._record(
            "DISPATCH_AUTHORIZED", self._state, "dispatch authorized",
            {"shot_id": shot_id, "model_id": str(model_id), "estimated_cost_fen": estimated_cost_fen},
        )
        return GuardDecision(
            allowed=True, code="AUTHORIZED", reason="within authorization bounds",
            state=self._state, estimated_cost_fen=estimated_cost_fen, spent_fen=self._spent_fen,
        )

    # -- 重試授權與失敗處理 -------------------------------------------------
    def record_failure(
        self,
        *,
        error_type: str | None,
        error_message: str | None,
        shot_id: str | None = None,
        shot_status: str | None = None,
    ) -> dict[str, Any]:
        """記錄失敗並依分類隔離：不可重試→STOPPED_ERROR；QC 失敗→PAUSED_FOR_REVIEW。

        本方法永不自動重派（auto_retry 恆 False）；可重試失敗僅稽核，
        是否重試由呼叫端顯式呼叫 authorize_retry。
        """
        failure = classify_for_autopilot(
            error_type, error_message, shot_status=shot_status, classifier=self._classifier
        )
        details = {"shot_id": shot_id, "category": failure["category"], "retryable": failure["retryable"]}
        if self._state in TERMINAL_STATES:
            self._record("FAILURE_AFTER_TERMINAL", self._state, "failure recorded after terminal state", details)
            return failure
        if failure["category"] in NON_RETRYABLE_CATEGORIES or not failure["retryable"]:
            self._transition(
                AutopilotState.STOPPED_ERROR, "STOPPED_ERROR",
                f"non-retryable failure isolated: {failure['category']}",
                details,
            )
        elif failure["category"] == "qc_failed":
            self._transition(
                AutopilotState.PAUSED_FOR_REVIEW, "PAUSED_FOR_REVIEW",
                "QC failure requires human review before any retake",
                details,
            )
        else:
            self._record("FAILURE_RECORDED", self._state, f"retryable failure recorded: {failure['category']}", details)
        return failure

    def authorize_retry(
        self,
        *,
        shot_id: str,
        estimated_cost_fen: int = 0,
        error_type: str | None = None,
        error_message: str | None = None,
        shot_status: str | None = None,
    ) -> GuardDecision:
        """顯式重試授權：先過不可重試隔離，再查雙重次數硬限與預算，全部通過才計次記帳。"""
        shot = str(shot_id or "").strip()
        if not shot:
            return self._deny("INVALID_SHOT", "shot_id is required")
        if isinstance(estimated_cost_fen, bool) or not isinstance(estimated_cost_fen, int) or estimated_cost_fen < 0:
            return self._deny("INVALID_ESTIMATE", "estimated_cost_fen must be a non-negative integer")

        if error_type is not None or error_message is not None:
            failure = classify_for_autopilot(error_type, error_message, shot_status=shot_status, classifier=self._classifier)
            if failure["category"] in NON_RETRYABLE_CATEGORIES or not failure["retryable"]:
                if self._state not in TERMINAL_STATES and self._state is not AutopilotState.CREATED:
                    self._transition(
                        AutopilotState.STOPPED_ERROR, "STOPPED_ERROR",
                        f"non-retryable failure isolated on retry request: {failure['category']}",
                        {"shot_id": shot, "category": failure["category"]},
                    )
                return self._deny("NON_RETRYABLE_FAILURE", f"failure category {failure['category']} must not be retried", estimated_cost_fen=estimated_cost_fen)
            if failure["category"] == "qc_failed":
                if self._state not in TERMINAL_STATES and self._state is not AutopilotState.CREATED:
                    self._transition(
                        AutopilotState.PAUSED_FOR_REVIEW, "PAUSED_FOR_REVIEW",
                        "QC failure requires human review before any retake",
                        {"shot_id": shot},
                    )
                return self._deny("QC_FAILED_REQUIRES_REVIEW", "QC-failed shots require review, not silent retry", estimated_cost_fen=estimated_cost_fen)

        if self._state in TERMINAL_STATES:
            return self._deny("TERMINAL_STATE", f"session is {self._state.value}; retry forbidden", estimated_cost_fen=estimated_cost_fen)
        if self._state not in _ACTIVE_STATES:
            return self._deny("SESSION_NOT_RUNNING", f"session is {self._state.value}; retry forbidden", estimated_cost_fen=estimated_cost_fen)

        if self._time_exceeded():
            self._transition(AutopilotState.STOPPED_TIMEOUT, "STOPPED_TIMEOUT", "max_duration_sec exceeded")
            return self._deny("TIMEOUT_EXCEEDED", "max_duration_sec exceeded", estimated_cost_fen=estimated_cost_fen)

        per_shot = self._retries_by_shot.get(shot, 0)
        if per_shot >= self._auth.max_retries_per_shot or self._total_retries >= self._auth.max_total_retries:
            self._transition(
                AutopilotState.STOPPED_RETRY_EXCEEDED, "STOPPED_RETRY_EXCEEDED",
                f"retry hard limit hit (shot={shot} {per_shot}/{self._auth.max_retries_per_shot}, total={self._total_retries}/{self._auth.max_total_retries})",
                {"shot_id": shot},
            )
            return self._deny("RETRY_EXCEEDED", "retry hard limit would be exceeded", estimated_cost_fen=estimated_cost_fen)

        if self._spent_fen + estimated_cost_fen > self._auth.max_cost_fen:
            self._transition(
                AutopilotState.STOPPED_BUDGET_EXCEEDED, "STOPPED_BUDGET_EXCEEDED",
                "retry estimate would exceed max_cost_fen",
                {"shot_id": shot},
            )
            return self._deny("BUDGET_EXCEEDED", "max_cost_fen hard limit would be exceeded", estimated_cost_fen=estimated_cost_fen)

        self._retries_by_shot[shot] = per_shot + 1
        self._total_retries += 1
        self._spent_fen += estimated_cost_fen
        self._record(
            "RETRY_AUTHORIZED", self._state, "retry authorized by explicit caller request",
            {"shot_id": shot, "estimated_cost_fen": estimated_cost_fen},
        )
        return GuardDecision(
            allowed=True, code="AUTHORIZED", reason="retry within authorization bounds",
            state=self._state, estimated_cost_fen=estimated_cost_fen, spent_fen=self._spent_fen,
        )
