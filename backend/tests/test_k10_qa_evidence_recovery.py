"""K10 測試｜QA Gate＋Evidence Store＋Production Recovery（純 CPU、零第三方）。

≥28 正負向成对：P0 立即停止不返工、禁止自動放寬、返工/費用上限、bot 不可代核准、
12 欄證據與雜湊鏈竄改偵測、同 HEAD 先 FAIL 後 PASS 不可蓋過、NOT_RUN 不当 PASS、
五類快照與竄改拒止、Rollback 精確還原、故障注入＋JSON 重啟恢復不重复执行、
bool/NaN/負數參數全 fail-closed。L5 真 GPU／實機 GATED NOT RUN。
"""
from __future__ import annotations

import inspect
import json

import pytest

from app.services.qa_recovery import (
    QA_DOMAINS,
    SNAPSHOT_DOMAINS,
    InjectedFault,
    AutoReworkEngine,
    EvidenceError,
    EvidenceRecord,
    EvidenceStore,
    JobRecoveryLedger,
    QaError,
    QaFinding,
    QaGate,
    RecoveryError,
    SnapshotManager,
    classify_failure,
)


def _f(fid="f1", domain="character", sev="P1", msg="face drift", **kw):
    return QaFinding(finding_id=fid, domain=domain, severity=sev, message=msg, **kw)


# ============================================================ QA Gate 硬阻斷

def test_p0_blocks_immediately():
    gate = QaGate()
    r = gate.evaluate([_f(sev="P0", msg="identity mismatch")])
    assert r.decision == "BLOCK" and r.code == "P0_STOP" and not r.passed


def test_gate_has_no_relax_parameters():
    # 禁止自動放寬：构造器无任何绕过参数（relax_gate／skip_p0 不存在）。
    with pytest.raises(TypeError):
        QaGate(relax_gate=True)
    with pytest.raises(TypeError):
        QaGate(skip_p0=True)
    params = inspect.signature(QaGate.__init__).parameters
    assert "relax_gate" not in params and "skip_p0" not in params


def test_below_threshold_blocks_and_clean_passes():
    gate = QaGate()
    assert gate.evaluate([]).decision == "PASS"
    r = gate.evaluate([_f(sev="P2")])
    assert r.decision == "BLOCK" and r.code == "QA_BELOW_THRESHOLD"


def test_invalid_finding_fields_rejected():
    cases = [
        {"finding_id": "f", "domain": "vibes", "severity": "P1", "message": "m"},
        {"finding_id": "f", "domain": "character", "severity": "P9", "message": "m"},
        {"finding_id": "", "domain": "character", "severity": "P1", "message": "m"},
        {"finding_id": "f", "domain": "character", "severity": "P1", "message": " "},
        {"finding_id": "f", "domain": "character", "severity": "P1", "message": "m",
         "locked_asset": "yes"},
        {"finding_id": "f", "domain": "character", "severity": "P1", "message": "m",
         "category": "vibes"},
    ]
    for kw in cases:
        with pytest.raises(QaError):
            QaFinding(**kw)


def test_locked_asset_blocks_auto_modification():
    gate = QaGate(locked_asset_ids=["asset_hero"])
    r = gate.evaluate([_f(asset_id="asset_hero")])
    assert r.code == "LOCKED_ASSET_MUTATION_FORBIDDEN"
    r2 = gate.evaluate([_f(locked_asset=True)])
    assert r2.code == "LOCKED_ASSET_MUTATION_FORBIDDEN"


def test_classify_failure_categories():
    assert classify_failure("face identity mismatch") == "identity"
    assert classify_failure("audio dropout") == "audio"
    assert classify_failure("timeline clip overlap") == "timeline"
    assert classify_failure("database corrupt") == "integrity"
    assert classify_failure("credential leak") == "security"
    assert classify_failure("prop missing") == "asset"
    assert classify_failure("unknown weird thing") == "model"


# ============================================================ Auto-Rework 狀態機

def test_p0_stops_without_rework():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    calls = []

    def validate(attempt, category):
        calls.append(attempt)
        return [_f(sev="P0")]                       # 首次验证即 P0
    out = eng.run(task_id="t", validate=validate)
    assert out.state == "stopped" and out.code == "P0_STOP" and out.attempts == 0
    assert "regenerate" not in out.history          # P0 绝不返工


def test_rework_limit_exceeded():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=2, max_cost_usd=100.0)
    out = eng.run(task_id="t", validate=lambda a, c: [_f(sev="P1", fid=f"f{a}")])
    assert out.state == "stopped" and out.code == "MAX_RETRIES_EXCEEDED"
    assert out.attempts == 2


def test_cost_limit_exceeded():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=10, max_cost_usd=1.0,
                           cost_per_attempt=0.5)
    out = eng.run(task_id="t", validate=lambda a, c: [_f(sev="P1", fid=f"f{a}")])
    assert out.state == "stopped" and out.code == "COST_LIMIT_EXCEEDED"
    assert out.cost_usd <= 1.0 + 1e-9


def test_rework_accepts_after_fix():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    out = eng.run(task_id="t",
                  validate=lambda a, c: [] if a >= 1 else [_f(sev="P1")])
    assert out.state == "accepted" and out.attempts == 1
    assert out.history[-1] == "accept"


def test_bot_cannot_approve_rework():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    for role in ("bot", "agent", ""):
        with pytest.raises(QaError) as exc:
            eng.run(task_id="t", requires_human_approval=True, approver_role=role,
                    approver_id="boss", validate=lambda a, c: [])
        assert exc.value.code == "BOT_APPROVAL_FORBIDDEN", f"role={role!r}"
    # human 独立核准→放行。
    out = eng.run(task_id="t", requires_human_approval=True, approver_role="human",
                  approver_id="boss", validate=lambda a, c: [])
    assert out.state == "accepted"


def test_rework_strict_params_fail_closed():
    gate = QaGate()
    for bad in (True, -1, 1.5, "2", None):
        with pytest.raises(QaError):
            AutoReworkEngine(gate=gate, max_retries=bad)
    for bad in (True, False, float("nan"), float("inf"), -1, 0, "1", None):
        with pytest.raises(QaError):
            AutoReworkEngine(gate=gate, max_cost_usd=bad)
    eng = AutoReworkEngine(gate=gate)
    with pytest.raises(QaError):
        eng.run(task_id="t", cost_so_far=-5, validate=lambda a, c: [])
    with pytest.raises(QaError):
        eng.run(task_id="t", requires_human_approval="true", validate=lambda a, c: [])


def test_rework_locked_asset_stops():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    out = eng.run(task_id="t",
                  validate=lambda a, c: [_f(sev="P1", asset_id="a1", locked_asset=True)])
    assert out.state == "stopped" and out.code == "LOCKED_ASSET_MUTATION_FORBIDDEN"


# ============================================================ Evidence Store

def _ev(store, verdict="PASS", sha="a" * 40, test_id="t1", commit_sha=None):
    if commit_sha is not None:
        sha = commit_sha
    return store.append(test_id=test_id, task_id="task_1", commit_sha=sha,
                        environment="ci", command="pytest -q",
                        expected_result="exit 0", actual_result="exit 0",
                        screenshot="", log="", artifact="", verdict=verdict)


def test_evidence_requires_all_fields_and_valid_values():
    store = EvidenceStore()
    _ev(store)
    for bad in ({"commit_sha": "abc"}, {"commit_sha": "z" * 40},
                {"verdict": "MAYBE"}, {"test_id": ""}):
        with pytest.raises(EvidenceError):
            _ev(store, **bad)
    # 12 欄缺一（此处缺 command）→拒。
    with pytest.raises((TypeError, EvidenceError)):
        EvidenceRecord(test_id="t", task_id="k", commit_sha="a" * 40, environment="ci",
                       expected_result="e", actual_result="a",
                       screenshot="", log="", artifact="", verdict="PASS", timestamp=1.0)


def test_not_run_never_counts_as_pass():
    store = EvidenceStore()
    _ev(store, verdict="NOT_RUN")
    assert store.effective_verdict("a" * 40) == "NOT_RUN"
    assert store.is_head_trusted("a" * 40) is False               # NOT_RUN 不信任
    assert store.is_head_trusted("c" * 40) is False               # 無證據→不信任


def test_fail_taints_head_pass_cannot_override():
    store = EvidenceStore()
    sha = "d" * 40
    _ev(store, verdict="FAIL", sha=sha)
    _ev(store, verdict="PASS", sha=sha)                    # 後續追加 PASS
    assert store.is_head_trusted(sha) is False             # 绝不蓋過
    assert store.effective_verdict(sha) == "FAIL"


def test_trusted_head_after_clean_pass():
    store = EvidenceStore()
    sha = "e" * 40
    _ev(store, verdict="PASS", sha=sha)
    assert store.is_head_trusted(sha) is True
    assert store.effective_verdict(sha) == "PASS"


def test_chain_verify_detects_tampering_and_breaks():
    store = EvidenceStore()
    _ev(store, test_id="t1")
    _ev(store, test_id="t2")
    ok, anomalies = store.verify_chain()
    assert ok and anomalies == []
    # 竄改内容→False＋詳細异常。
    store._records[0].__dict__["actual_result"] = "TAMPERED"
    ok2, an2 = store.verify_chain()
    assert not ok2 and any("篡改" in a for a in an2)
    # 斷鏈→False。
    store2 = EvidenceStore()
    _ev(store2, test_id="t1")
    _ev(store2, test_id="t2")
    object.__setattr__(store2._records[1], "prev_record_sha256", "0" * 40)
    ok3, an3 = store2.verify_chain()
    assert not ok3 and any("斷鏈" in a for a in an3)


def test_evidence_jsonl_roundtrip_and_tamper_detection(tmp_path):
    p = str(tmp_path / "evidence.jsonl")
    store = EvidenceStore(path=p)
    _ev(store, test_id="t1")
    _ev(store, test_id="t2")
    loaded = EvidenceStore.load(p)
    assert len(loaded.records) == 2
    assert loaded.verify_chain()[0] is True
    # 档案篡改→載入即 CHAIN_BROKEN。
    lines = open(p, encoding="utf-8").read().splitlines()
    data = json.loads(lines[0])
    data["actual_result"] = "TAMPERED"
    lines[0] = json.dumps(data, ensure_ascii=False)
    open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    with pytest.raises(EvidenceError) as exc:
        EvidenceStore.load(p)
    assert exc.value.code in ("CHAIN_BROKEN", "INVALID_EVIDENCE")


# ============================================================ 快照与 Rollback

def test_five_snapshot_domains_and_invalid():
    mgr = SnapshotManager()
    for d in SNAPSHOT_DOMAINS:
        snap = mgr.create_snapshot(d, {"v": 1})
        assert snap.domain == d and len(snap.checksum) == 64
    with pytest.raises(RecoveryError):
        mgr.create_snapshot("vibes", {})
    with pytest.raises(RecoveryError):
        mgr.create_snapshot("project", ["not", "a", "dict"])


def test_snapshot_tamper_rejected():
    mgr = SnapshotManager()
    snap = mgr.create_snapshot("project", {"scenes": 3})
    assert mgr.verify(snap) is True
    snap.payload["scenes"] = 999                            # 竄改
    with pytest.raises(RecoveryError) as exc:
        mgr.verify(snap)
    assert exc.value.code == "SNAPSHOT_CORRUPTED"
    with pytest.raises(RecoveryError):
        mgr.rollback(snap)


def test_rollback_restores_exact_state():
    mgr = SnapshotManager()
    original = {"timeline": {"clips": [1, 2, 3]}, "nested": {"a": {"b": 1}}}
    snap = mgr.create_snapshot("timeline", original)
    original["timeline"]["clips"].append(99)                # 外部变更
    restored = mgr.rollback(snap)
    assert restored == {"timeline": {"clips": [1, 2, 3]}, "nested": {"a": {"b": 1}}}


def test_snapshot_isolated_from_mutation():
    mgr = SnapshotManager()
    payload = {"x": [1]}
    snap = mgr.create_snapshot("asset", payload)
    payload["x"].append(2)                                  # 建立後外部变更
    assert snap.payload == {"x": [1]}                       # 快照不受影响


def test_snapshot_json_roundtrip_and_tamper():
    mgr = SnapshotManager()
    snap = mgr.create_snapshot("database", {"tables": 5})
    items = mgr.to_json()
    mgr2 = SnapshotManager.from_json(items)
    assert mgr2.verify(mgr2.get(snap.snapshot_id)) is True
    items[0]["payload"]["tables"] = 999
    with pytest.raises(RecoveryError) as exc:
        SnapshotManager.from_json(items)
    assert exc.value.code == "SNAPSHOT_CORRUPTED"


# ============================================================ Job Resume 與故障注入

def test_succeeded_job_never_rerun():
    led = JobRecoveryLedger()
    led.register("j1")
    r = led.run_job("j1", lambda: None)
    assert r["status"] == "succeeded"
    with pytest.raises(RecoveryError) as exc:
        led.run_job("j1", lambda: None)
    assert exc.value.code == "ALREADY_SUCCEEDED"


def test_fault_injection_then_safe_resume():
    led = JobRecoveryLedger(max_retries=2)
    led.register("j1")
    r1 = led.run_job("j1", lambda: None, fault_at=1)
    assert r1["status"] == "failed" and r1["error_code"] == "InjectedFault"
    r2 = led.run_job("j1", lambda: None)                    # 安全续跑
    assert r2["status"] == "succeeded" and r2["attempts"] == 2


def test_max_retries_stops_resume():
    led = JobRecoveryLedger(max_retries=1)
    led.register("j1")
    led.run_job("j1", lambda: None, fault_at=1)
    r = led.run_job("j1", lambda: None, fault_at=2)
    assert r["status"] == "stopped" and r["error_code"] == "MAX_RETRIES_EXCEEDED"


def test_json_restart_recovery_no_rerun():
    led = JobRecoveryLedger(max_retries=2)
    led.register("done")
    led.run_job("done", lambda: None)
    led.register("part")
    led.run_job("part", lambda: None, fault_at=1)
    restored = JobRecoveryLedger.from_json(led.to_json())
    assert restored.succeeded_ids == ("done",)
    with pytest.raises(RecoveryError) as exc:
        restored.run_job("done", lambda: None)              # 重啟後绝不重复执行
    assert exc.value.code == "ALREADY_SUCCEEDED"
    r = restored.run_job("part", lambda: None)              # 失败 job 安全续跑
    assert r["status"] == "succeeded"


def test_ledger_strict_params_and_snapshot_validation():
    for bad in (True, -1, 1.5, "2"):
        with pytest.raises(RecoveryError):
            JobRecoveryLedger(max_retries=bad)
    with pytest.raises(RecoveryError):
        JobRecoveryLedger.from_json({"schema": "wrong"})
    with pytest.raises(RecoveryError):
        JobRecoveryLedger.from_json({"schema": "filmptr.job_recovery.v1",
                                     "jobs": [{"job_id": "j", "state": "flying"}]})


def test_domains_cover_eleven():
    assert len(QA_DOMAINS) == 11 and len(SNAPSHOT_DOMAINS) == 5
