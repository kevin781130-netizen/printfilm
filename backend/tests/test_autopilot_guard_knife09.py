"""KNIFE-09 Autopilot 有界編排護欄 — 單元測試。

全面覆蓋：
- AutopilotAuthorization 有界契約與欄位驗證
- Fail-Closed 鐵律（Visual QC / GPU readiness）
- 預算／重試／時間硬限立即中止
- 模型白名單越權阻擋
- 不可重試錯誤隔離（auto_retry=False 哲學）
- 生命週期與 CANCELLED 不可逆
- append-only 決策稽核事件
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.autopilot_guard import (
    AutopilotAuthorization,
    AutopilotSession,
    AutopilotState,
    AutopilotTransitionError,
    AutopilotConfigError,
    GuardDecision,
    GuardAuditEvent,
    classify_for_autopilot,
    NON_RETRYABLE_CATEGORIES,
)

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _auth(
    project_id: int = 1,
    allowed_models: frozenset[str] | None = None,
    max_cost_fen: int = 1000,
    max_retries_per_shot: int = 2,
    max_total_retries: int = 4,
    max_duration_sec: float = 3600.0,
    require_visual_qc_pass: bool = True,
    require_gpu_readiness_verified: bool = True,
) -> AutopilotAuthorization:
    if allowed_models is None:
        allowed_models = frozenset({"wan2.1-t2v", "wan2.1-i2v"})
    return AutopilotAuthorization(
        project_id=project_id,
        allowed_models=allowed_models,
        max_cost_fen=max_cost_fen,
        max_retries_per_shot=max_retries_per_shot,
        max_total_retries=max_total_retries,
        max_duration_sec=max_duration_sec,
        require_visual_qc_pass=require_visual_qc_pass,
        require_gpu_readiness_verified=require_gpu_readiness_verified,
    )


def _session(auth: AutopilotAuthorization | None = None, clock=None) -> AutopilotSession:
    return AutopilotSession(auth or _auth(), clock=clock)


def _clock_fixed(start: float = 1000.0):
    now = [start]
    def _tick() -> float:
        return now[0]
    return _tick, now


# ===========================================================================
# AutopilotAuthorization — 有界契約與欄位驗證
# ===========================================================================

class TestAutopilotAuthorization:
    def test_all_required_fields_present(self):
        a = _auth()
        assert a.project_id == 1
        assert a.allowed_models == frozenset({"wan2.1-t2v", "wan2.1-i2v"})
        assert a.max_cost_fen == 1000
        assert a.max_retries_per_shot == 2
        assert a.max_total_retries == 4
        assert a.max_duration_sec == 3600.0
        assert a.require_visual_qc_pass is True
        assert a.require_gpu_readiness_verified is True

    def test_defaults_for_optional_flags(self):
        a = AutopilotAuthorization(
            project_id=1,
            allowed_models=frozenset({"m1"}),
            max_cost_fen=100,
            max_retries_per_shot=0,
            max_total_retries=0,
            max_duration_sec=60.0,
        )
        assert a.require_visual_qc_pass is True
        assert a.require_gpu_readiness_verified is True

    def test_optional_flags_can_be_false(self):
        a = _auth(require_visual_qc_pass=False, require_gpu_readiness_verified=False)
        assert a.require_visual_qc_pass is False
        assert a.require_gpu_readiness_verified is False

    def test_project_id_must_be_positive_int(self):
        with pytest.raises(AutopilotConfigError) as exc:
            _auth(project_id=0)
        assert exc.value.code == "INVALID_AUTHORIZATION"
        with pytest.raises(AutopilotConfigError):
            _auth(project_id=True)  # bool is rejected
        with pytest.raises(AutopilotConfigError):
            _auth(project_id="1")

    def test_allowed_models_must_be_non_empty_collection(self):
        with pytest.raises(AutopilotConfigError):
            _auth(allowed_models=frozenset())
        with pytest.raises(AutopilotConfigError):
            AutopilotAuthorization(
                project_id=1, allowed_models="wan2.1-t2v",  # str is rejected
                max_cost_fen=100, max_retries_per_shot=0,
                max_total_retries=0, max_duration_sec=60.0,
            )

    def test_allowed_models_normalized_to_frozenset(self):
        a = _auth(allowed_models=["Wan2.1-t2v ", " wan2.1-i2v"])
        assert a.allowed_models == frozenset({"Wan2.1-t2v", "wan2.1-i2v"})

    def test_max_cost_fen_must_be_positive(self):
        with pytest.raises(AutopilotConfigError):
            _auth(max_cost_fen=0)
        with pytest.raises(AutopilotConfigError):
            _auth(max_cost_fen=-1)
        with pytest.raises(AutopilotConfigError):
            _auth(max_cost_fen=True)

    def test_max_retries_can_be_zero(self):
        a = _auth(max_retries_per_shot=0, max_total_retries=0)
        assert a.max_retries_per_shot == 0
        assert a.max_total_retries == 0

    def test_max_duration_sec_must_be_positive_number(self):
        with pytest.raises(AutopilotConfigError):
            _auth(max_duration_sec=0)
        with pytest.raises(AutopilotConfigError):
            _auth(max_duration_sec=-1)
        with pytest.raises(AutopilotConfigError):
            _auth(max_duration_sec=True)

    def test_frozen_dataclass(self):
        a = _auth()
        with pytest.raises(Exception):
            a.project_id = 2


# ===========================================================================
# AutopilotState — 生命週期狀態
# ===========================================================================

class TestAutopilotStateLifecycle:
    def test_all_states_defined(self):
        assert AutopilotState.CREATED == "CREATED"
        assert AutopilotState.RUNNING == "RUNNING"
        assert AutopilotState.PAUSED == "PAUSED"
        assert AutopilotState.RESUMED == "RESUMED"
        assert AutopilotState.PAUSED_FOR_REVIEW == "PAUSED_FOR_REVIEW"
        assert AutopilotState.CANCELLED == "CANCELLED"
        assert AutopilotState.COMPLETED == "COMPLETED"
        assert AutopilotState.FAILED == "FAILED"
        assert AutopilotState.STOPPED_BUDGET_EXCEEDED == "STOPPED_BUDGET_EXCEEDED"
        assert AutopilotState.STOPPED_RETRY_EXCEEDED == "STOPPED_RETRY_EXCEEDED"
        assert AutopilotState.STOPPED_TIMEOUT == "STOPPED_TIMEOUT"
        assert AutopilotState.STOPPED_QC_BLOCKED == "STOPPED_QC_BLOCKED"
        assert AutopilotState.STOPPED_ERROR == "STOPPED_ERROR"

    def test_terminal_states_include_stopped_states(self):
        from app.services.autopilot_guard import TERMINAL_STATES
        for st in (
            AutopilotState.CANCELLED, AutopilotState.COMPLETED, AutopilotState.FAILED,
            AutopilotState.STOPPED_BUDGET_EXCEEDED, AutopilotState.STOPPED_RETRY_EXCEEDED,
            AutopilotState.STOPPED_TIMEOUT, AutopilotState.STOPPED_QC_BLOCKED,
            AutopilotState.STOPPED_ERROR,
        ):
            assert st in TERMINAL_STATES


# ===========================================================================
# AutopilotSession — 生命週期轉換
# ===========================================================================

class TestAutopilotSessionTransitions:
    def test_start_moves_created_to_running(self):
        s = _session()
        s.start("go")
        assert s.state == AutopilotState.RUNNING
        events = s.audit_events
        assert len(events) == 1
        assert events[0].event == "STARTED"
        assert events[0].from_state == AutopilotState.CREATED
        assert events[0].to_state == AutopilotState.RUNNING

    def test_cannot_start_twice(self):
        s = _session()
        s.start()
        with pytest.raises(AutopilotTransitionError) as exc:
            s.start()
        assert exc.value.code == "INVALID_TRANSITION"

    def test_cannot_start_from_terminal(self):
        s = _session()
        s.start(); s.complete()
        with pytest.raises(AutopilotTransitionError):
            s.start()

    def test_pause_and_resume(self):
        s = _session()
        s.start()
        s.pause("break")
        assert s.state == AutopilotState.PAUSED
        s.resume("back")
        assert s.state == AutopilotState.RESUMED

    def test_pause_from_invalid_state(self):
        s = _session()
        with pytest.raises(AutopilotTransitionError):
            s.pause()

    def test_resume_only_from_paused(self):
        s = _session()
        s.start()
        with pytest.raises(AutopilotTransitionError):
            s.resume()

    def test_cancel_from_running_is_irreversible(self):
        s = _session()
        s.start()
        s.cancel("stop")
        assert s.state == AutopilotState.CANCELLED
        # CANCELLED 是終止態：任何進一步操作皆拒絕
        with pytest.raises(AutopilotTransitionError):
            s.start()
        with pytest.raises(AutopilotTransitionError):
            s.pause()
        with pytest.raises(AutopilotTransitionError):
            s.resume()
        with pytest.raises(AutopilotTransitionError):
            s.complete()
        with pytest.raises(AutopilotTransitionError):
            s.cancel()

    def test_cannot_cancel_before_start(self):
        s = _session()
        with pytest.raises(AutopilotTransitionError):
            s.cancel()

    def test_complete_from_active(self):
        s = _session()
        s.start()
        s.complete()
        assert s.state == AutopilotState.COMPLETED

    def test_fail_from_active(self):
        s = _session()
        s.start()
        s.fail("boom")
        assert s.state == AutopilotState.FAILED

    def test_resume_after_review_requires_pass_qc(self):
        s = _session()
        s.start()
        s.pause("review")
        # 手動轉 PAUSED_FOR_REVIEW（模擬 QC 不過）
        s._transition(AutopilotState.PAUSED_FOR_REVIEW, "PAUSED_FOR_REVIEW", "qc blocked")
        assert s.state == AutopilotState.PAUSED_FOR_REVIEW
        with pytest.raises(AutopilotTransitionError) as exc:
            s.resume_after_review(visual_qc_verdict="FAIL")
        assert exc.value.code == "QC_NOT_PASSED"
        s.resume_after_review(visual_qc_verdict="PASS")
        assert s.state == AutopilotState.RESUMED

    def test_audit_events_append_only(self):
        s = _session()
        s.start()
        s.pause("x")
        s.resume("y")
        n = len(s.audit_events)
        # audit_events 回傳 tuple，不可修改內部 list
        with pytest.raises(AttributeError):
            s.audit_events.append("x")  # type: ignore
        assert len(s.audit_events) == n  # 未改變


# ===========================================================================
# can_dispatch — 派發前授權檢查（fail-closed）
# ===========================================================================

class TestCanDispatch:
    def test_authorized_dispatch_within_bounds(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=100, shot_id="shot-1",
            visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert dec.allowed is True
        assert dec.code == "AUTHORIZED"
        assert dec.spent_fen == 100
        assert s.state == AutopilotState.RUNNING

    def test_project_mismatch_denied(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=999, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s", visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert dec.allowed is False
        assert dec.code == "PROJECT_MISMATCH"
        assert s.state == AutopilotState.RUNNING  # 狀態不變

    def test_model_not_allowlisted_denied(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="forbidden-model",
            estimated_cost_fen=10, shot_id="s", visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert dec.allowed is False
        assert dec.code == "MODEL_NOT_ALLOWED"
        assert s.state == AutopilotState.RUNNING
        # 稽核事件有紀錄
        assert any(e.event == "DISPATCH_DENIED" for e in s.audit_events)

    def test_qc_not_passed_pauses_for_review(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="FAIL", gpu_ready=True,
        )
        assert dec.allowed is False
        assert dec.code == "QC_NOT_PASSED"
        assert s.state == AutopilotState.PAUSED_FOR_REVIEW  # fail-closed 轉態

    def test_qc_none_fails_closed(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict=None, gpu_ready=True,
        )
        assert dec.allowed is False
        assert dec.code == "QC_NOT_PASSED"
        assert s.state == AutopilotState.PAUSED_FOR_REVIEW

    def test_qc_blocked_fails_closed(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="BLOCKED", gpu_ready=True,
        )
        assert dec.allowed is False
        assert s.state == AutopilotState.PAUSED_FOR_REVIEW

    def test_qc_review_required_fails_closed(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="REVIEW_REQUIRED", gpu_ready=True,
        )
        assert dec.allowed is False
        assert s.state == AutopilotState.PAUSED_FOR_REVIEW

    def test_qc_not_run_fails_closed(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="NOT_RUN", gpu_ready=True,
        )
        assert dec.allowed is False
        assert s.state == AutopilotState.PAUSED_FOR_REVIEW

    def test_qc_pass_case_insensitive(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="pass", gpu_ready=True,
        )
        assert dec.allowed is True

    def test_gpu_not_ready_denied(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="PASS", gpu_ready=False,
        )
        assert dec.allowed is False
        assert dec.code == "GPU_NOT_READY"
        assert s.state == AutopilotState.RUNNING  # 不改變狀態，僅拒絕

    def test_gpu_none_when_required_denied(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="PASS", gpu_ready=None,
        )
        assert dec.allowed is False
        assert dec.code == "GPU_NOT_READY"

    def test_gpu_readiness_can_be_waived(self):
        auth = _auth(require_gpu_readiness_verified=False)
        s = AutopilotSession(auth)
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="PASS", gpu_ready=None,
        )
        assert dec.allowed is True

    def test_visual_qc_can_be_waived(self):
        auth = _auth(require_visual_qc_pass=False)
        s = AutopilotSession(auth)
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="FAIL", gpu_ready=True,
        )
        assert dec.allowed is True

    def test_budget_exceeded_stops_session(self):
        auth = _auth(max_cost_fen=100)
        s = AutopilotSession(auth)
        s.start()
        dec1 = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=60, shot_id="s1",
            visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert dec1.allowed is True
        assert s.state == AutopilotState.RUNNING
        dec2 = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=50, shot_id="s2",
            visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert dec2.allowed is False
        assert dec2.code == "BUDGET_EXCEEDED"
        assert s.state == AutopilotState.STOPPED_BUDGET_EXCEEDED  # 立即中止
        # 之後不得再派發
        dec3 = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=1, shot_id="s3",
            visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert dec3.allowed is False
        assert dec3.code == "TERMINAL_STATE"

    def test_estimate_must_be_non_negative_int(self):
        s = _session()
        s.start()
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=-1, shot_id="s",
            visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert dec.allowed is False
        assert dec.code == "INVALID_ESTIMATE"

    def test_not_running_state_denied(self):
        s = _session()  # CREATED，未 start
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=10, shot_id="s",
            visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert dec.allowed is False
        assert dec.code == "SESSION_NOT_RUNNING"

    def test_preemptive_spend_no_check_then_act(self):
        """授權與記帳在同一呼叫完成，拒絕時不記帳。"""
        s = _session()
        s.start()
        s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=100, shot_id="s1",
            visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert s.spent_fen == 100
        # 接下來的請求超過預算：拒絕且不記帳
        dec = s.can_dispatch(
            project_id=1, model_id="wan2.1-t2v",
            estimated_cost_fen=901, shot_id="s2",
            visual_qc_verdict="PASS", gpu_ready=True,
        )
        assert dec.allowed is False
        assert s.spent_fen == 100  # 未變更


# ===========================================================================
# record_failure — 不可重試錯誤隔離
# ===========================================================================

class TestRecordFailure:
    def test_non_retryable_error_stops_session(self):
        s = _session()
        s.start()
        s.record_failure(error_type="ValueError", error_message="bad input", shot_id="s1")
        assert s.state == AutopilotState.STOPPED_ERROR

    def test_permanent_category_is_non_retryable(self):
        s = _session()
        s.start()
        s.record_failure(error_type="PermissionError", error_message="no access", shot_id="s1")
        assert s.state == AutopilotState.STOPPED_ERROR

    def test_qc_failed_pauses_for_review(self):
        s = _session()
        s.start()
        s.record_failure(error_type="VIDEO_QC_FAILED", error_message="frame decode", shot_id="s1")
        assert s.state == AutopilotState.PAUSED_FOR_REVIEW

    def test_retryable_error_recorded_but_session_continues(self):
        s = _session()
        s.start()
        s.record_failure(error_type="HTTPStatusError", error_message="503", shot_id="s1")
        assert s.state == AutopilotState.RUNNING  # 可重試失敗僅稽核，不停止
        assert any(e.event == "FAILURE_RECORDED" for e in s.audit_events)

    def test_unknown_error_defaults_retryable_but_auto_retry_false(self):
        s = _session()
        s.start()
        result = s.record_failure(error_type="UnknownError", error_message="weird", shot_id="s1")
        assert result["auto_retry"] is False
        assert s.state == AutopilotState.RUNNING

    def test_failure_after_terminal_recorded_only(self):
        s = _session()
        s.start(); s.complete()
        result = s.record_failure(error_type="ValueError", error_message="x", shot_id="s1")
        assert s.state == AutopilotState.COMPLETED  # 終止態不改變
        assert any(e.event == "FAILURE_AFTER_TERMINAL" for e in s.audit_events)

    def test_vram_insufficient_is_non_retryable(self):
        s = _session()
        s.start()
        s.record_failure(error_type="CUDAError", error_message="out of vram", shot_id="s1")
        assert s.state == AutopilotState.STOPPED_ERROR

    def test_auth_401_is_non_retryable(self):
        s = _session()
        s.start()
        s.record_failure(error_type="HTTPStatusError", error_message="401 Unauthorized", shot_id="s1")
        assert s.state == AutopilotState.STOPPED_ERROR

    def test_quota_insufficient_is_non_retryable(self):
        s = _session()
        s.start()
        s.record_failure(error_type="HTTPStatusError", error_message="insufficient_quota", shot_id="s1")
        assert s.state == AutopilotState.STOPPED_ERROR


# ===========================================================================
# authorize_retry — 顯式重試授權與雙重硬限
# ===========================================================================

class TestAuthorizeRetry:
    def test_retry_within_limits(self):
        s = _session()
        s.start()
        # 先記錄一個可重試失敗
        s.record_failure(error_type="HTTPStatusError", error_message="503", shot_id="s1")
        dec = s.authorize_retry(
            shot_id="s1", estimated_cost_fen=10,
            error_type="HTTPStatusError", error_message="503",
        )
        assert dec.allowed is True
        assert s.retries_for_shot("s1") == 1
        assert s.total_retries == 1

    def test_per_re_shot_limit(self):
        auth = _auth(max_retries_per_shot=1)
        s = AutopilotSession(auth)
        s.start()
        s.record_failure(error_type="HTTPStatusError", error_message="503", shot_id="s1")
        dec1 = s.authorize_retry(shot_id="s1", estimated_cost_fen=10,
                                 error_type="HTTPStatusError", error_message="503")
        assert dec1.allowed is True
        dec2 = s.authorize_retry(shot_id="s1", estimated_cost_fen=10,
                                 error_type="HTTPStatusError", error_message="503")
        assert dec2.allowed is False
        assert dec2.code == "RETRY_EXCEEDED"
        assert s.state == AutopilotState.STOPPED_RETRY_EXCEEDED

    def test_total_retry_limit(self):
        auth = _auth(max_total_retries=1)
        s = AutopilotSession(auth)
        s.start()
        for shot in ("s1", "s2"):
            s.record_failure(error_type="HTTPStatusError", error_message="503", shot_id=shot)
        dec1 = s.authorize_retry(shot_id="s1", estimated_cost_fen=10,
                                 error_type="HTTPStatusError", error_message="503")
        assert dec1.allowed is True
        dec2 = s.authorize_retry(shot_id="s2", estimated_cost_fen=10,
                                 error_type="HTTPStatusError", error_message="503")
        assert dec2.allowed is False
        assert dec2.code == "RETRY_EXCEEDED"
        assert s.state == AutopilotState.STOPPED_RETRY_EXCEEDED

    def test_non_retryable_failure_cannot_be_retried(self):
        s = _session()
        s.start()
        s.record_failure(error_type="ValueError", error_message="bad", shot_id="s1")
        dec = s.authorize_retry(shot_id="s1", estimated_cost_fen=10,
                                error_type="ValueError", error_message="bad")
        assert dec.allowed is False
        assert dec.code == "NON_RETRYABLE_FAILURE"
        assert s.state == AutopilotState.STOPPED_ERROR

    def test_qc_failed_retry_requires_review(self):
        s = _session()
        s.start()
        s.record_failure(error_type="VIDEO_QC_FAILED", error_message="qc", shot_id="s1")
        dec = s.authorize_retry(shot_id="s1", estimated_cost_fen=10,
                                error_type="VIDEO_QC_FAILED", error_message="qc")
        assert dec.allowed is False
        assert dec.code == "QC_FAILED_REQUIRES_REVIEW"
        assert s.state == AutopilotState.PAUSED_FOR_REVIEW

    def test_retry_shot_id_required(self):
        s = _session()
        s.start()
        dec = s.authorize_retry(shot_id="", estimated_cost_fen=10)
        assert dec.allowed is False
        assert dec.code == "INVALID_SHOT"

    def test_retry_from_terminal_denied(self):
        s = _session()
        s.start(); s.complete()
        dec = s.authorize_retry(shot_id="s1", estimated_cost_fen=10)
        assert dec.allowed is False
        assert dec.code == "TERMINAL_STATE"

    def test_retry_budget_exceeded_stops(self):
        auth = _auth(max_cost_fen=50)
        s = AutopilotSession(auth)
        s.start()
        s.record_failure(error_type="HTTPStatusError", error_message="503", shot_id="s1")
        dec = s.authorize_retry(shot_id="s1", estimated_cost_fen=60,
                                error_type="HTTPStatusError", error_message="503")
        assert dec.allowed is False
        assert dec.code == "BUDGET_EXCEEDED"
        assert s.state == AutopilotState.STOPPED_BUDGET_EXCEEDED


# ===========================================================================
# classify_for_autopilot — 失敗分類適配層
# ===========================================================================

class TestClassifyForAutopilot:
    def test_auto_retry_always_false(self):
        result = classify_for_autopilot("ValueError", "bad")
        assert result["auto_retry"] is False
        assert result["retryable"] is False

    def test_vram_mapped_to_non_retryable(self):
        result = classify_for_autopilot("CUDAError", "out of memory")
        assert result["category"] == "vram_insufficient"
        assert result["retryable"] is False

    def test_401_mapped_to_auth_non_retryable(self):
        result = classify_for_autopilot("HTTPStatusError", "401 Unauthorized")
        assert result["category"] == "auth"
        assert result["retryable"] is False

    def test_403_mapped_to_auth_non_retryable(self):
        result = classify_for_autopilot("HTTPStatusError", "403 Forbidden")
        assert result["category"] == "auth"
        assert result["retryable"] is False

    def test_quota_mapped_to_non_retryable(self):
        result = classify_for_autopilot("HTTPStatusError", "insufficient_quota")
        assert result["category"] == "quota"
        assert result["retryable"] is False

    def test_invalid_input_mapped_to_non_retryable(self):
        result = classify_for_autopilot("ValueError", "invalid input parameter")
        assert result["category"] == "invalid_input"
        assert result["retryable"] is False

    def test_error_message_truncated_to_500(self):
        long_msg = "x" * 1000
        result = classify_for_autopilot("ValueError", long_msg)
        assert len(result["error_message"]) == 500

    def test_custom_classifier_used_when_provided(self):
        def custom(etype, msg, *, shot_status=None):
            return {"category": "custom", "retryable": True, "auto_retry": False,
                    "error_type": etype, "error_message": msg}
        result = classify_for_autopilot("Anything", "msg", classifier=custom)
        assert result["category"] == "custom"
        assert result["auto_retry"] is False  # 覆蓋為鐵律


# ===========================================================================
# GuardDecision / GuardAuditEvent
# ===========================================================================

class TestGuardDecision:
    def test_decision_fields(self):
        d = GuardDecision(allowed=True, code="OK", reason="fine",
                          state=AutopilotState.RUNNING, estimated_cost_fen=10, spent_fen=100)
        assert d.allowed is True
        assert d.spent_fen == 100

    def test_deny_contains_spent(self):
        d = GuardDecision(allowed=False, code="DENY", reason="no",
                          state=AutopilotState.RUNNING, spent_fen=50)
        assert d.spent_fen == 50


class TestGuardAuditEvent:
    def test_audit_event_fields(self):
        e = GuardAuditEvent(
            seq=1, event="STARTED", from_state=AutopilotState.CREATED,
            to_state=AutopilotState.RUNNING, reason="go", spent_fen=0,
            total_retries=0, elapsed_sec=0.0,
        )
        assert e.seq == 1
        assert e.event == "STARTED"
        assert e.details == {}


# ===========================================================================
# NON_RETRYABLE_CATEGORIES
# ===========================================================================

class TestNonRetryableCategories:
    def test_expected_categories(self):
        assert "permanent" in NON_RETRYABLE_CATEGORIES
        assert "billing" in NON_RETRYABLE_CATEGORIES
        assert "auth" in NON_RETRYABLE_CATEGORIES
        assert "quota" in NON_RETRYABLE_CATEGORIES
        assert "invalid_input" in NON_RETRYABLE_CATEGORIES
        assert "vram_insufficient" in NON_RETRYABLE_CATEGORIES
        assert "permission" in NON_RETRYABLE_CATEGORIES
        assert "unauthorized" in NON_RETRYABLE_CATEGORIES
        assert "forbidden" in NON_RETRYABLE_CATEGORIES
