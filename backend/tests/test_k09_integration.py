"""K09-C 整合測試｜mcp_command × agent_workflow 端到端＋6 項 QA 修補負向实证（純 CPU）。

涵蓋：K09-A F-1 巢狀禁按鍵遞迴拒止、F-2 apiKey/api-key 脱敏、O-1 drive-relative 路徑拒止；
K09-B F-1 lease/max_retries 型別嚴格化、F-2 from_json 嚴格校驗、O-1 恢復清 worker、
O-2 casefold 自核准；真实物件端到端：DAG→雙 worker 竞争→安全閘門→replay 無副作用→
破壞性核准閘門→重啟恢復不重跑已完成。L5 真 DS Bot／GPU GATED NOT RUN。
"""
from __future__ import annotations

import pytest

from app.services.agent_workflow import WorkflowEngine, WorkflowError
from app.services.mcp_command import (
    REDACTED,
    AgentCommandRunner,
    CommandSecurityError,
    CommandSecurityGateway,
    DirectorCommand,
)
from app.services.mcp_command.contract import redact_sensitive


def _cmd(command_id="cmd_1", operation="production_get_task_status", **kw):
    authorization = kw.pop("authorization", {"level": "READ"})
    return DirectorCommand(
        command_id=command_id, task_id=kw.pop("task_id", "task_1"),
        target_object_id=kw.pop("target", "shot_001"), expected_revision=kw.pop("revision", 0),
        operation=operation, parameters=kw.pop("parameters", {"note": "ok"}),
        validation={}, authorization=authorization)


class FakeClock:
    def __init__(self, start=1000.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance(self, sec):
        self.t += float(sec)


# ============================================================ K09-A F-1：巢狀禁按鍵遞迴拒止

@pytest.mark.parametrize("bad_params", [
    {"nested": {"x": 1}},
    {"items": [{"click_coords": [1, 2]}]},
    {"deep": {"a": {"b": [{"target_name": "chair"}]}}},
    {"a": [[{"fuzzy_name": "f"}, ["y"]]]},
])
def test_nested_forbidden_keys_rejected(bad_params):
    with pytest.raises(CommandSecurityError) as exc:
        _cmd(parameters=bad_params)
    assert exc.value.code == "FUZZY_OR_COORDINATE_TARGET_FORBIDDEN"


def test_clean_parameters_pass():
    c = _cmd(parameters={"asset_path": "assets/ref.png", "meta": {"tags": ["a", "b"]}})
    assert c.parameters["asset_path"] == "assets/ref.png"


# ============================================================ K09-A F-2：apiKey/api-key 脱敏正規化

@pytest.mark.parametrize("key", ["apiKey", "api-key", "Api_Key", "API_KEY", "api_key",
                                 "Authorization", "auth-token", "UserPassword"])
def test_sensitive_key_variants_redacted(key):
    out = redact_sensitive({key: "sk-secret-value-123", "safe": "kept"})
    assert out[key] == REDACTED
    assert out["safe"] == "kept"
    assert "sk-secret-value-123" not in str(out)


def test_nested_redaction():
    out = redact_sensitive({"outer": {"api-key": "v", "ok": ["x", {"API_KEY": "y"}]}})
    assert out["outer"]["api-key"] == REDACTED
    assert out["outer"]["ok"][1]["API_KEY"] == REDACTED


# ============================================================ K09-A O-1：drive-relative 路徑拒止

def test_drive_relative_path_rejected():
    gw = CommandSecurityGateway()
    r = gw.submit(_cmd(parameters={"asset_path": "C:relative.png"}))
    assert r["ok"] is False and r["code"] == "PATH_NOT_ALLOWED"
    r2 = gw.submit(_cmd(command_id="c2", parameters={"p": "proj/data:x.png"}))   # ADS
    assert r2["ok"] is False and r2["code"] == "PATH_NOT_ALLOWED"


# ============================================================ K09-B F-1：lease/max_retries 型別嚴格化

def test_invalid_lease_rejected():
    wf = WorkflowEngine()
    wf.register_task("t")
    for bad in (True, False, float("nan"), float("inf"), 0, -5, "10", None):
        with pytest.raises(WorkflowError) as exc:
            wf.claim_task("t", "w1", bad)
        assert exc.value.code == "INVALID_LEASE", f"bad={bad!r}"


def test_invalid_max_retries_rejected():
    wf = WorkflowEngine()
    for bad in (True, -1, float("nan"), float("inf")):
        with pytest.raises(WorkflowError) as exc:
            wf.register_task("t", max_retries=bad)
        assert exc.value.code == "INVALID_MAX_RETRIES", f"bad={bad!r}"


# ============================================================ K09-B F-2：from_json 嚴格校驗

def _snapshot_engine():
    wf = WorkflowEngine()
    wf.register_task("a")
    wf.register_task("b", dependencies=["a"])
    return wf


def _mutate_snapshot(wf, **changes):
    data = wf.to_json()
    data["tasks"][0].update(changes)
    return data


def test_from_json_strict_validation():
    wf = _snapshot_engine()
    restored = WorkflowEngine.from_json(wf.to_json())                     # 合法快照→OK
    assert restored.get_task("a") is not None
    for bad_changes in ({"state": "flying"}, {"fencing_token": -1},
                        {"fencing_token": True}, {"retry_count": -2},
                        {"task_id": ""}, {"lease_until": "x"}):
        with pytest.raises(WorkflowError) as exc:
            WorkflowEngine.from_json(_mutate_snapshot(wf, **bad_changes))
        assert exc.value.code == "INVALID_SNAPSHOT", f"bad={bad_changes}"


def test_from_json_missing_dependency_and_cycle():
    wf = _snapshot_engine()
    data = wf.to_json()
    data["tasks"][1]["dependencies"] = ["ghost"]                          # 依賴不存在
    with pytest.raises(WorkflowError) as exc:
        WorkflowEngine.from_json(data)
    assert exc.value.code == "INVALID_SNAPSHOT"
    data = wf.to_json()
    data["tasks"][0]["dependencies"] = ["b"]                              # a↔b 循環
    with pytest.raises(WorkflowError):
        WorkflowEngine.from_json(data)


# ============================================================ K09-B O-1/O-2：恢復清 worker＋casefold 自核准

def test_recovery_clears_worker_id():
    clock = FakeClock()
    wf = WorkflowEngine(clock=clock)
    wf.register_task("job")
    wf.claim_task("job", "w1", 10)
    snapshot = wf.to_json()
    clock.advance(11)
    restored = WorkflowEngine.from_json(snapshot, clock=clock)
    task = restored.get_task("job")
    assert task.state == "claimable" and task.worker_id == "" and task.lease_until == 0.0


def test_self_approval_casefold():
    wf = WorkflowEngine()
    wf.register_task("pub", requires_human_approval=True)
    wf.claim_task("pub", "w1", 30)
    for bad_id in ("W1", " w1 ", "W1"):
        with pytest.raises(WorkflowError) as exc:
            wf.approve_task("pub", approver_role="human", approver_id=bad_id)
        assert exc.value.code == "SELF_APPROVAL_FORBIDDEN", f"bad={bad_id!r}"
    wf.approve_task("pub", approver_role="human", approver_id="boss")      # 不同人→放行
    assert wf.get_task("pub").approved is True


# ============================================================ 端到端整合（真實物件）

def test_e2e_dag_claim_gate_replay_approval_recovery():
    clock = FakeClock()
    wf = WorkflowEngine(clock=clock)
    wf.register_task("a")
    wf.register_task("b", dependencies=["a"])
    gw = CommandSecurityGateway()
    runner = AgentCommandRunner(workflow=wf, gateway=gw, clock=clock, lease_sec=30)
    cmd_a = _cmd(command_id="cmd-a", task_id="task-a")

    # 1) DAG 認領＋安全閘門執行
    r = runner.run_task("a", "w1", cmd_a)
    assert r["status"] == "succeeded" and r["replayed"] is False
    assert wf.get_task("a").state == "succeeded"

    # 2) 雙 worker 竞争：只成功 1 次（第二个 ALREADY_CLAIMED，绝不重複生成）
    wf.register_task("race")
    r_race = runner.run_task("race", "w1", _cmd(command_id="cmd-race"))
    assert r_race["status"] == "succeeded"
    wf.register_task("race2")
    runner.run_task("race2", "w1", _cmd(command_id="cmd-race2"))           # 先占
    # race2 完成後再認領→NOT_CLAIMABLE（终态）；竞争窗口以有效 lease 实证：
    wf.register_task("race3")
    token = wf.claim_task("race3", "wX", 30)
    with pytest.raises(WorkflowError) as exc:
        runner.run_task("race3", "wY", _cmd(command_id="cmd-race3"))
    assert exc.value.code == "ALREADY_CLAIMED"

    # 3) 重送命令 replay 無副作用
    replay = gw.submit(cmd_a)
    assert replay["ok"] is True and replay["replayed"] is True
    assert gw.submit(_cmd(command_id="cmd-a", parameters={"note": "different"}))["code"] == "IDEMPOTENCY_KEY_REUSED"

    # 4) 破壞性操作核准閘門：bot 代核准拒止 vs 獨立人類核准放行
    wf.register_task("pub", requires_human_approval=True)
    cmd_pub = _cmd(command_id="cmd-pub", operation="production_cancel_video",
                   authorization={"level": "DELETE", "human_approval_token": "tok-1"})
    r_pub = runner.run_task("pub", "w1", cmd_pub)
    assert r_pub["status"] == "pending_approval" and "fencing_token" in r_pub
    with pytest.raises(WorkflowError) as exc:
        wf.approve_task("pub", approver_role="bot", approver_id="boss")
    assert exc.value.code == "BOT_APPROVAL_FORBIDDEN"
    wf.approve_task("pub", approver_role="human", approver_id="boss-1")
    wf.complete_task("pub", "w1", r_pub["fencing_token"])
    assert wf.get_task("pub").state == "succeeded"

    # 5) 重啟恢復：已完成任務不重跑
    snapshot = wf.to_json()
    clock.advance(1)
    restored = WorkflowEngine.from_json(snapshot, clock=clock)
    assert restored.get_task("a").state == "succeeded"
    with pytest.raises(WorkflowError) as exc:
        restored.claim_task("a", "w9", 10)
    assert exc.value.code == "NOT_CLAIMABLE"

    # 6) 日誌可稽核（append-only，含 ts/event）
    journal = runner.journal
    assert journal and all("ts" in e and "event" in e for e in journal)
    events = [e["event"] for e in journal]
    assert "claimed" in events and "succeeded" in events and "awaiting_approval" in events


def test_e2e_rejected_command_marks_failed():
    wf = WorkflowEngine()
    wf.register_task("x")
    gw = CommandSecurityGateway()
    runner = AgentCommandRunner(workflow=wf, gateway=gw)
    # 安全閘門拒止（路徑穿越）→ runner 標記失敗（workflow fail_task＋不可變日誌）
    r = runner.run_task("x", "w1", _cmd(command_id="cmd-x",
                                        parameters={"asset_path": "../secret.png"}))
    assert r["status"] == "rejected" and r["code"] == "PATH_NOT_ALLOWED"
    task = wf.get_task("x")
    assert task.state == "failed" and task.error_code == "PATH_NOT_ALLOWED"
    assert any(e["event"] == "command_rejected" for e in runner.journal)