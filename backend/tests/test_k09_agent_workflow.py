"""K09-B 測試｜Agent 任務工作流（純 CPU、零第三方、FakeClock）。

≥18 正負向成对覆盖：DAG 拓樸執行、循環／缺依賴拒止、雙 worker 競爭原子認領只成功 1 次、
過期 lease 接手與舊 fencing token 拒止、重試上限、JSON 快照重啟恢復不重跑已完成任務、
Bot 代核准拒止 vs 人類核准放行。L5 真 DS Bot／GPU GATED NOT RUN。
"""
from __future__ import annotations

import pytest

from app.services.agent_workflow import WorkflowEngine, WorkflowError


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, sec):
        self.t += float(sec)


def _engine(**kw):
    return WorkflowEngine(clock=kw.pop("clock", FakeClock()), **kw)


# ============================================================ DAG 拓樸與依賴拒止

def test_dag_topological_execution():
    eng = _engine()
    eng.register_task("a")
    eng.register_task("b", dependencies=["a"])
    eng.register_task("c", dependencies=["b"])
    assert eng._tasks["a"].state == "claimable"
    assert eng._tasks["b"].state == "pending"
    with pytest.raises(WorkflowError) as e0:
        eng.claim_task("b", "w1", 10)                     # 依賴未 succeeded→不可認領
    assert e0.value.code == "NOT_CLAIMABLE"
    tok_a = eng.claim_task("a", "w1", 10)
    eng.complete_task("a", "w1", tok_a)
    assert eng._tasks["b"].state == "claimable"           # a succeeded→b 可認領
    tok_b = eng.claim_task("b", "w1", 10)
    eng.complete_task("b", "w1", tok_b)
    tok_c = eng.claim_task("c", "w2", 10)
    eng.complete_task("c", "w2", tok_c)
    assert all(eng._tasks[t].state == "succeeded" for t in ("a", "b", "c"))


def test_missing_dependency_fail_closed():
    eng = _engine()
    with pytest.raises(WorkflowError) as exc:
        eng.register_task("x", dependencies=["nope"])
    assert exc.value.code == "MISSING_DEPENDENCY"
    with pytest.raises(WorkflowError):
        eng.add_dependency("x", ["also_missing"])


def test_cycle_detected_fail_closed():
    eng = _engine()
    eng.register_task("t1")
    eng.register_task("t2")
    eng.add_dependency("t1", ["t2"])
    with pytest.raises(WorkflowError) as exc:
        eng.add_dependency("t2", ["t1"])                  # t2→t1→t2 循環
    assert exc.value.code == "CYCLE_DETECTED"
    assert eng._tasks["t2"].dependencies == ()            # 還原（圖未被污染）


def test_duplicate_task_and_not_found():
    eng = _engine()
    eng.register_task("dup")
    with pytest.raises(WorkflowError) as e1:
        eng.register_task("dup")
    assert e1.value.code == "DUPLICATE_TASK"
    with pytest.raises(WorkflowError) as e2:
        eng.claim_task("ghost", "w1", 10)
    assert e2.value.code == "TASK_NOT_FOUND"


# ============================================================ 原子認領（fencing token）

def test_two_workers_atomic_claim_only_one_succeeds():
    eng = _engine()
    eng.register_task("job")
    tok1 = eng.claim_task("job", "w1", 30)
    assert tok1 == 1
    with pytest.raises(WorkflowError) as exc:
        eng.claim_task("job", "w2", 30)                   # 有效 lease→第二 worker 必拒
    assert exc.value.code == "ALREADY_CLAIMED"
    assert eng._tasks["job"].fencing_token == 1           # token 未動


def test_expired_lease_takeover_and_stale_token():
    clock = FakeClock()
    eng = _engine(clock=clock)
    eng.register_task("job")
    tok_old = eng.claim_task("job", "w1", 10)
    clock.advance(11)                                     # lease 過期
    tok_new = eng.claim_task("job", "w2", 10)             # 接手
    assert tok_new == tok_old + 1                         # 單調遞增
    with pytest.raises(WorkflowError) as exc:
        eng.complete_task("job", "w1", tok_old)           # 舊 token 提交
    assert exc.value.code == "STALE_FENCING_TOKEN"
    eng.complete_task("job", "w2", tok_new)
    assert eng._tasks["job"].state == "succeeded"


def test_complete_wrong_worker_rejected():
    eng = _engine()
    eng.register_task("job")
    tok = eng.claim_task("job", "w1", 10)
    with pytest.raises(WorkflowError) as exc:
        eng.complete_task("job", "w2", tok)
    assert exc.value.code == "WORKER_MISMATCH"


def test_invalid_claim_inputs():
    eng = _engine()
    eng.register_task("job")
    with pytest.raises(WorkflowError):
        eng.claim_task("job", "", 10)                     # 空 worker
    with pytest.raises(WorkflowError):
        eng.claim_task("job", "w1", 0)                    # 非正 lease
    with pytest.raises(WorkflowError):
        eng.register_task("")                             # 空 task_id


# ============================================================ 重試上限

def test_retry_limit_and_manual_retry():
    eng = _engine(default_max_retries=2)
    eng.register_task("job")
    tok = eng.claim_task("job", "w1", 10)
    eng.fail_task("job", "w1", tok, "BOOM")
    assert eng._tasks["job"].state == "failed" and eng._tasks["job"].retry_count == 1
    eng.retry_task("job")                                 # 1 ≤ 2→可安全重試
    tok = eng.claim_task("job", "w2", 10)
    eng.fail_task("job", "w2", tok, "BOOM")
    eng.retry_task("job")                                 # 2 ≤ 2→可
    tok = eng.claim_task("job", "w2", 10)
    eng.fail_task("job", "w2", tok, "BOOM")
    assert eng._tasks["job"].retry_count == 3
    with pytest.raises(WorkflowError) as exc:
        eng.retry_task("job")                             # 3 > 2→需人工介入
    assert exc.value.code == "MAX_RETRIES_EXCEEDED"
    assert eng._tasks["job"].state == "failed"              # 超限進 failed／需人工介入


def test_retry_task_only_from_failed():
    eng = _engine()
    eng.register_task("job")
    with pytest.raises(WorkflowError) as exc:
        eng.retry_task("job")                             # claimable 不可 retry
    assert exc.value.code == "INVALID_STATE"


# ============================================================ JSON 快照重啟恢復

def test_snapshot_recovery_no_rerun_of_completed():
    clock = FakeClock()
    eng = _engine(clock=clock)
    eng.register_task("done")
    eng.register_task("inflight")
    tok = eng.claim_task("done", "w1", 10)
    eng.complete_task("done", "w1", tok)                  # 已完成
    eng.claim_task("inflight", "w1", 10)                  # running 中（lease 10s）
    snapshot = eng.to_json()
    # 重啟恢復 1：lease 已過期→running 回 claimable（安全重試）
    clock.advance(11)
    restored = WorkflowEngine.from_json(snapshot, clock=clock)
    assert restored._tasks["done"].state == "succeeded"   # 已完成不重跑
    with pytest.raises(WorkflowError) as e1:
        restored.claim_task("done", "w9", 10)
    assert e1.value.code == "NOT_CLAIMABLE"
    assert restored._tasks["inflight"].state == "claimable"   # 過期 running→可安全重試
    tok2 = restored.claim_task("inflight", "w9", 10)
    assert tok2 == restored._tasks["inflight"].fencing_token == 2   # token 遞增接手
    restored.complete_task("inflight", "w9", tok2)
    assert restored._tasks["inflight"].state == "succeeded"


def test_snapshot_recovery_valid_lease_stays_running():
    clock = FakeClock()
    eng = _engine(clock=clock)
    eng.register_task("inflight")
    tok = eng.claim_task("inflight", "w1", 30)
    snapshot = eng.to_json()
    clock.advance(5)                                      # lease 仍有效
    restored = WorkflowEngine.from_json(snapshot, clock=clock)
    assert restored._tasks["inflight"].state == "running"
    restored.complete_task("inflight", "w1", tok)         # 原 worker 以原 token 完成
    assert restored._tasks["inflight"].state == "succeeded"


# ============================================================ 人工核准硬邊界

def _approval_engine():
    eng = _engine()
    eng.register_task("pub", requires_human_approval=True)
    tok = eng.claim_task("pub", "w1", 30)
    return eng, tok


def test_bot_approval_forbidden():
    eng, tok = _approval_engine()
    for bad_role in ("bot", "agent", "BOT", ""):
        with pytest.raises(WorkflowError) as exc:
            eng.approve_task("pub", approver_role=bad_role, approver_id="boss")
        assert exc.value.code == "BOT_APPROVAL_FORBIDDEN", f"role={bad_role!r}"
    with pytest.raises(WorkflowError) as exc:             # 未核准不可放行
        eng.complete_task("pub", "w1", tok)
    assert exc.value.code == "APPROVAL_REQUIRED"


def test_self_approval_forbidden():
    eng, tok = _approval_engine()
    with pytest.raises(WorkflowError) as exc:
        eng.approve_task("pub", approver_role="human", approver_id="w1")   # 核准者＝worker 本人
    assert exc.value.code == "SELF_APPROVAL_FORBIDDEN"
    assert not eng._tasks["pub"].approved


def test_human_approval_passes():
    eng, tok = _approval_engine()
    eng.approve_task("pub", approver_role="human", approver_id="boss-1")
    assert eng._tasks["pub"].approved is True
    eng.complete_task("pub", "w1", tok)                   # 人類簽核後放行
    assert eng._tasks["pub"].state == "succeeded"


# ============================================================ 终态拒止与日誌不可变

def test_terminal_states_reject_operations():
    eng = _engine()
    eng.register_task("job")
    tok = eng.claim_task("job", "w1", 10)
    eng.complete_task("job", "w1", tok)
    with pytest.raises(WorkflowError) as e1:
        eng.claim_task("job", "w2", 10)                   # 终态不可再认領
    assert e1.value.code == "NOT_CLAIMABLE"
    with pytest.raises(WorkflowError) as e2:
        eng.complete_task("job", "w1", tok)               # 终态不可重复提交
    assert e2.value.code == "NOT_RUNNING"


def test_log_history_immutable_and_approval_logged():
    eng = _engine()
    eng.register_task("pub", requires_human_approval=True)
    tok = eng.claim_task("pub", "w1", 30)
    first_entries = [dict(e) for e in eng.to_json()["log"]]   # 快照历史
    eng.approve_task("pub", approver_role="human", approver_id="boss-1")
    eng.complete_task("pub", "w1", tok)
    log = eng.to_json()["log"]
    assert log[:len(first_entries)] == first_entries      # 历史条目未被修改（append-only）
    approval_entries = [e for e in log if e["error_code"] == "APPROVED"]
    # 核准时任务处于 running——日志记录核准事件而状态不变（from==to）
    assert len(approval_entries) == 1
    assert approval_entries[0]["from"] == approval_entries[0]["to"] == "running"


# ============================================================ 日誌可稽核性

def test_transition_log_is_audit_ready():
    eng = _engine()
    eng.register_task("job")
    tok = eng.claim_task("job", "w1", 10)
    eng.fail_task("job", "w1", tok, "BOOM")
    log = eng.to_json()["log"]
    assert len(log) >= 3
    for entry in log:
        assert set(entry.keys()) == {"ts", "task_id", "worker_id", "fencing_token",
                                     "from", "to", "error_code"}
    fail_entry = [e for e in log if e["to"] == "failed"][0]
    assert fail_entry["error_code"] == "BOOM" and fail_entry["worker_id"] == "w1"
    assert fail_entry["fencing_token"] == tok