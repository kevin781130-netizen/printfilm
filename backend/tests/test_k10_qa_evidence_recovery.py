"""K10 測試｜QA Gate＋Evidence Store＋Production Recovery（純 CPU、零第三方）。

≥28 正負向成对＋K10-CLAUDE-FIX 12 條結案條件負向实证（Q1–Q6／E1–E4／J1–J3／S1–S4）。
涵蓋：P0 立即停止、鎖定資產绝不 regenerate、預算呼叫前檢查、validate fail-closed、
自核准拒止、構造即載入驗鏈、尾端截斷偵測、NOT_RUN 不当 PASS、非 str 拒寫、
重試上限執行前挡、running 重入拒止、重複 job_id 拒止、快照計數器還原與隔離、
checksum 涵蓋 domain、int key 往返。L5 真 GPU／實機 GATED NOT RUN。
"""
from __future__ import annotations

import inspect
import json

import pytest

from app.services.qa_recovery import (
    QA_DOMAINS,
    SNAPSHOT_DOMAINS,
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


def test_q1_locked_asset_never_regenerates():
    # Q1：鎖定資產缺陷→直接停止，绝不呼叫 regenerate。
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    regen_calls = []
    out = eng.run(task_id="t",
                  validate=lambda a, c: [_f(sev="P1", asset_id="a1", locked_asset=True)],
                  regenerate=lambda a, c: regen_calls.append(a))
    assert out.state == "stopped" and out.code == "LOCKED_ASSET_MUTATION_FORBIDDEN"
    assert regen_calls == [] and out.attempts == 0


def test_rework_limit_exceeded():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=2, max_cost_usd=100.0)
    out = eng.run(task_id="t", validate=lambda a, c: [_f(sev="P1", fid=f"f{a}")])
    assert out.state == "stopped" and out.code == "MAX_RETRIES_EXCEEDED"
    assert out.attempts == 2


def test_cost_limit_exceeded():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=10, max_cost_usd=1.0, unit_cost=0.5)
    out = eng.run(task_id="t", validate=lambda a, c: [_f(sev="P1", fid=f"f{a}")])
    assert out.state == "stopped" and out.code == "COST_LIMIT_EXCEEDED"
    assert out.cost_usd <= 1.0 + 1e-9


def test_q2_cost_so_far_nan_rejected():
    # Q2：cost_so_far=NaN 绝不接受（費用上限不得因此失效）。
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate)
    with pytest.raises(QaError):
        eng.run(task_id="t", cost_so_far=float("nan"), validate=lambda a, c: [])
    with pytest.raises(QaError):
        eng.run(task_id="t", cost_so_far=float("inf"), validate=lambda a, c: [])
    with pytest.raises(QaError):
        eng.run(task_id="t", cost_so_far=True, validate=lambda a, c: [])


def test_q3_unit_cost_over_limit_blocked_before_run():
    # Q3：上限 1.0、單次 100→執行前即擋（花費必須停在 0）。
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=10, max_cost_usd=1.0, unit_cost=100.0)
    regen_calls = []
    out = eng.run(task_id="t",
                  validate=lambda a, c: [_f(sev="P1", fid=f"f{a}")],
                  regenerate=lambda a, c: regen_calls.append(a))
    assert out.state == "stopped" and out.code == "COST_LIMIT_EXCEEDED"
    assert out.cost_usd == 0.0 and regen_calls == []


def test_q4_validate_none_or_bad_type_fail_closed():
    # Q4：validate 回 None／非序列／含非 QaFinding→拒绝（绝不視作無缺陷通過）。
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    for bad in (None, "no findings", 42):
        with pytest.raises(QaError) as exc:
            eng.run(task_id="t", validate=lambda a, c, _b=bad: _b)
        assert exc.value.code == "INVALID_VALIDATION_RESULT", f"bad={bad!r}"
    with pytest.raises(QaError):
        eng.run(task_id="t", validate=lambda a, c: [123])
    # 返工後回 None 亦拒（不只初次）。
    seq = iter([[_f(sev="P1")], None])
    with pytest.raises(QaError):
        eng.run(task_id="t", validate=lambda a, c: next(seq))


def test_q5_self_approval_rejected():
    # Q5：approver==作者（正規化後）→SELF_APPROVAL_FORBIDDEN。
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    for aid in ("boss", " BOSS ", "Boss"):
        with pytest.raises(QaError) as exc:
            eng.run(task_id="t", requires_human_approval=True, approver_role="human",
                    approver_id=aid, author_id="boss", validate=lambda a, c: [])
        assert exc.value.code == "SELF_APPROVAL_FORBIDDEN", f"aid={aid!r}"
    # 非作者 human→放行。
    out = eng.run(task_id="t", requires_human_approval=True, approver_role="human",
                  approver_id="boss2", author_id="boss", validate=lambda a, c: [])
    assert out.state == "accepted"


def test_bot_cannot_approve_rework():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    for role in ("bot", "agent", "", "bot-agent"):
        with pytest.raises(QaError) as exc:
            eng.run(task_id="t", requires_human_approval=True, approver_role=role,
                    approver_id="boss", validate=lambda a, c: [])
        assert exc.value.code == "BOT_APPROVAL_FORBIDDEN", f"role={role!r}"
    # human 独立核准（带 author_id）→放行。
    out = eng.run(task_id="t", requires_human_approval=True, approver_role="human",
                  approver_id="boss2", author_id="boss", validate=lambda a, c: [])
    assert out.state == "accepted"


def test_c1_missing_author_id_fail_closed():
    # 條件 1：requires_human_approval 時 author_id 未傳／空白→拒止（防略過自核准檢查）。
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    for bad_author in ("", "   ", None):
        with pytest.raises(QaError) as exc:
            eng.run(task_id="t", requires_human_approval=True, approver_role="human",
                    approver_id="boss", author_id=bad_author, validate=lambda a, c: [])
        assert exc.value.code == "INVALID_AUTHOR_ID", f"bad={bad_author!r}"


def test_rework_accepts_after_fix():
    gate = QaGate()
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    out = eng.run(task_id="t",
                  validate=lambda a, c: [] if a >= 1 else [_f(sev="P1")])
    assert out.state == "accepted" and out.attempts == 1
    assert out.history[-1] == "accept"


def test_rework_strict_params_fail_closed():
    gate = QaGate()
    for bad in (True, -1, 1.5, "2", None):
        with pytest.raises(QaError):
            AutoReworkEngine(gate=gate, max_retries=bad)
    for bad in (True, False, float("nan"), float("inf"), -1, 0, "1", None):
        with pytest.raises(QaError):
            AutoReworkEngine(gate=gate, max_cost_usd=bad)
    for bad in (True, float("nan"), -1, "1"):
        with pytest.raises(QaError):
            AutoReworkEngine(gate=gate, unit_cost=bad)
    eng = AutoReworkEngine(gate=gate)
    with pytest.raises(QaError):
        eng.run(task_id="t", cost_so_far=-5, validate=lambda a, c: [])
    with pytest.raises(QaError):
        eng.run(task_id="t", requires_human_approval="true", validate=lambda a, c: [])


def test_q6_locked_ids_reject_bare_string():
    # Q6：裸字串被拆成字元静默失效→直接拒收。
    with pytest.raises(QaError) as exc:
        QaGate(locked_asset_ids="hero")
    assert exc.value.code == "INVALID_LOCKED_ASSET_IDS"
    with pytest.raises(QaError):
        QaGate(locked_asset_ids=(1,))
    with pytest.raises(QaError):
        QaGate(locked_asset_ids=("hero", ""))
    gate = QaGate(locked_asset_ids=("hero",))
    assert gate.is_locked("hero") is True and gate.is_locked("h") is False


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
    # 12 欄缺一（此處缺 command）→拒。
    with pytest.raises((TypeError, EvidenceError)):
        EvidenceRecord(test_id="t", task_id="k", commit_sha="a" * 40, environment="ci",
                       expected_result="e", actual_result="a",
                       screenshot="", log="", artifact="", verdict="PASS", timestamp=1.0)


def test_e4_append_rejects_non_string():
    # E4：非 str 寫入→構造前即拒（绝不寫壞帳本）。
    store = EvidenceStore()
    with pytest.raises(EvidenceError):
        store.append(test_id=123, task_id="k", commit_sha="a" * 40, environment="ci",
                     command="c", expected_result="e", actual_result="a",
                     screenshot="", log="", artifact="", verdict="PASS")


def test_not_run_never_counts_as_pass():
    store = EvidenceStore()
    _ev(store, verdict="NOT_RUN")
    assert store.effective_verdict("a" * 40) == "NOT_RUN"
    assert store.is_head_trusted("a" * 40) is False               # NOT_RUN 不信任
    assert store.is_head_trusted("c" * 40) is False               # 無證據→不信任


def test_e3_mixed_pass_not_run_untrusted():
    # E3：同 HEAD 一項 PASS、另一項 NOT_RUN／BLOCKED→不信任。
    store = EvidenceStore()
    sha = "f" * 40
    _ev(store, verdict="PASS", sha=sha, test_id="t1")
    _ev(store, verdict="NOT_RUN", sha=sha, test_id="t2")
    assert store.is_head_trusted(sha) is False
    assert store.effective_verdict(sha) == "NOT_RUN"
    store2 = EvidenceStore()
    _ev(store2, verdict="PASS", sha=sha, test_id="t1")
    _ev(store2, verdict="BLOCKED", sha=sha, test_id="t2")
    assert store2.is_head_trusted(sha) is False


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


def test_e1_tail_truncation_detected_with_expected_head(tmp_path):
    # E1：外部錨點→尾端刪行偵測到；無錨點→文件明寫偵測不到。
    p = str(tmp_path / "ev.jsonl")
    store = EvidenceStore(path=p)
    _ev(store, test_id="t1")
    r2 = _ev(store, verdict="FAIL", test_id="t2")
    head = r2.record_sha256
    store.save()
    lines = open(p, encoding="utf-8").read().splitlines()
    open(p, "w", encoding="utf-8").write("\n".join(lines[:-1]) + "\n")   # 刪掉最後一行 FAIL
    restored = EvidenceStore.load(p)
    assert restored.verify_chain()[0] is True              # 無錨點：偵測不到（如实）
    ok, an = restored.verify_chain(expected_head=head)
    assert not ok and any("尾端截斷" in a for a in an)     # 有錨點：擋下
    ok2, _ = restored.verify_chain(expected_head=restored.records[-1].record_sha256)
    assert ok2


def test_e2_existing_ledger_loaded_and_verified_on_construct(tmp_path):
    # E2：開啟既有帳本→構造即載入驗鏈；舊 FAIL 绝不忽略、鏈不覆蓋。
    p = str(tmp_path / "ev.jsonl")
    s1 = EvidenceStore(path=p)
    sha = "9" * 40
    _ev(s1, verdict="FAIL", sha=sha, test_id="t1")
    s1.save()
    s2 = EvidenceStore(path=p)                             # 重開：自動載入
    assert len(s2.records) == 1
    _ev(s2, verdict="PASS", sha=sha, test_id="t2")         # 追加 PASS
    assert s2.is_head_trusted(sha) is False                # 舊 FAIL 仍在→不信任
    s2.save()
    s3 = EvidenceStore.load(p)                             # 鏈完整可載入（未寫壞）
    assert len(s3.records) == 2 and s3.verify_chain()[0] is True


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


def test_s3_domain_relabel_breaks_checksum():
    # S3：checksum 涵蓋 domain——改標 domain 必失效。
    mgr = SnapshotManager()
    snap = mgr.create_snapshot("project", {"x": 1})
    items = mgr.to_json()
    items[0]["domain"] = "database"
    with pytest.raises(RecoveryError) as exc:
        SnapshotManager.from_json(items)
    assert exc.value.code == "SNAPSHOT_CORRUPTED"


def test_s4_int_keys_roundtrip():
    # S4：payload 含 int key（合法資料）→JSON 往返正規化後讀得回。
    mgr = SnapshotManager()
    snap = mgr.create_snapshot("database", {2: "b", 10: "a"})
    restored = SnapshotManager.from_json(mgr.to_json())
    got = restored.rollback(restored.get(snap.snapshot_id))
    assert got == {"2": "b", "10": "a"}                     # 正規化後確定性


def test_s1_snapshot_counter_restored_no_overwrite():
    # S1：from_json 還原計數器——下一快照不覆蓋舊 id。
    mgr = SnapshotManager()
    mgr.create_snapshot("project", {"a": 1})
    mgr.create_snapshot("project", {"b": 2})
    restored = SnapshotManager.from_json(mgr.to_json())
    assert len(restored.to_json()) == 2
    s3 = restored.create_snapshot("project", {"c": 3})
    assert s3.snapshot_id not in ("snap_project_1", "snap_project_2")
    assert len(restored.to_json()) == 3


def test_s2_json_export_import_isolated():
    # S2：to_json() 回傳與 from_json 輸入皆 deepcopy 隔离——匯出後改副本、
    # 匯入後改輸入，內部快照都不受影响（改 payload 内容则属篡改，checksum 正确拒止）。
    mgr = SnapshotManager()
    snap = mgr.create_snapshot("timeline", {"clips": [{"id": 1}]})
    exported = mgr.to_json()
    exported[0]["payload"]["clips"].append({"id": 2})        # 改匯出副本
    exported[0]["checksum"] = "f" * 64
    assert mgr.verify(snap) is True                          # 内部不受影响
    assert mgr.rollback(snap) == {"clips": [{"id": 1}]}
    items = mgr.to_json()
    mgr2 = SnapshotManager.from_json(items)
    items[0]["payload"]["clips"].append({"id": 3})           # 匯入後改輸入
    items[0]["domain"] = "project"
    inner = mgr2.get("snap_timeline_1")
    assert mgr2.rollback(inner) == {"clips": [{"id": 1}]}    # 内部仍精確


def test_c2_returned_snapshot_deepcopy_isolated():
    # 條件 2：create_snapshot／get 回傳 deepcopy——修改回傳物件绝不污染内部快照。
    mgr = SnapshotManager()
    snap = mgr.create_snapshot("project", {"scenes": [1, 2]})
    snap.payload["scenes"].append(99)                        # 修改回傳物件
    snap.payload["injected"] = True
    got = mgr.get(snap.snapshot_id)
    got.payload["scenes"].append(100)                        # 修改 get 回傳
    inner = mgr.rollback(mgr.get(snap.snapshot_id))          # 内部仍精確
    assert inner == {"scenes": [1, 2]}


def test_c4_is_locked_strips_whitespace():
    # 條件 4："hero " 帶尾端空白仍命中鎖定（防绕過鎖定被返工）。
    gate = QaGate(locked_asset_ids=("hero",))
    assert gate.is_locked("hero ") is True
    assert gate.is_locked(" hero\t") is True
    eng = AutoReworkEngine(gate=gate, max_retries=3, max_cost_usd=10.0)
    out = eng.run(task_id="t",
                  validate=lambda a, c: [_f(sev="P1", asset_id="hero ")])
    assert out.state == "stopped" and out.code == "LOCKED_ASSET_MUTATION_FORBIDDEN"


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


# ============================================================ Job Resume 與故障注入

def test_succeeded_job_never_rerun():
    led = JobRecoveryLedger()
    led.register("j1")
    r = led.run_job("j1", lambda: None)
    assert r["status"] == "succeeded"
    with pytest.raises(RecoveryError) as exc:
        led.run_job("j1", lambda: None)
    assert exc.value.code == "ALREADY_SUCCEEDED"


def test_fault_then_safe_resume():
    # 故障注入：executor 自行抛例外（产品碼無測試鉤子）。
    state = {"fail": True}

    def executor():
        if state["fail"]:
            raise RuntimeError("simulated crash")
    led = JobRecoveryLedger(max_retries=2)
    led.register("j1")
    r1 = led.run_job("j1", executor)
    assert r1["status"] == "failed" and r1["error_code"] == "RuntimeError"
    state["fail"] = False
    r2 = led.run_job("j1", executor)                        # 安全续跑
    assert r2["status"] == "succeeded" and r2["attempts"] == 2


def test_j1_retry_limit_blocks_before_execution():
    # J1＋條件 3：初始 1 次＋最多 max_retries 次重試；超過即拒跑，不再超額执行。
    runs = []

    def failing():
        runs.append(1)
        raise RuntimeError("x")
    led = JobRecoveryLedger(max_retries=1)
    led.register("j1")
    r1 = led.run_job("j1", failing)                          # 初始執行
    assert r1["status"] == "failed" and len(runs) == 1
    r2 = led.run_job("j1", failing)                          # 第 1 次重試（允许）
    assert r2["status"] == "failed" and len(runs) == 2
    for _ in range(5):                                       # 超過上限→立即拒跑
        r = led.run_job("j1", lambda: runs.append(1))
        assert r["status"] == "stopped" and r["error_code"] == "MAX_RETRIES_EXCEEDED"
    assert len(runs) == 2                                    # executor 只跑过 2 次（1＋1 重試）


def test_c3_max_retries_zero_runs_once():
    # 條件 3：max_retries=0→只跑 1 次；max_retries=1→最多 2 次。
    runs0 = []

    def fail0():
        runs0.append(1)
        raise RuntimeError("x")
    led0 = JobRecoveryLedger(max_retries=0)
    led0.register("j")
    assert led0.run_job("j", fail0)["status"] == "failed"
    assert led0.run_job("j", fail0)["status"] == "stopped"
    assert len(runs0) == 1


def test_j3_running_reentry_forbidden():
    # J3：running 禁止重入；重啟殘留 running 需明確 mark_interrupted。
    data = {"schema": "filmptr.job_recovery.v1",
            "max_retries": 2,
            "jobs": [{"job_id": "j1", "state": "running", "attempts": 1, "error_code": ""}]}
    led = JobRecoveryLedger.from_json(data)
    with pytest.raises(RecoveryError) as exc:
        led.run_job("j1", lambda: None)
    assert exc.value.code == "JOB_RUNNING_REENTRY"
    led.mark_interrupted("j1")                              # 明確復原呼叫
    r = led.run_job("j1", lambda: None)
    assert r["status"] == "succeeded"


def test_j2_duplicate_job_id_rejected():
    # J2：from_json 拒重複 job_id（不覆蓋前項）。
    data = {"schema": "filmptr.job_recovery.v1", "max_retries": 2,
            "jobs": [{"job_id": "j1", "state": "succeeded", "attempts": 1, "error_code": ""},
                     {"job_id": "j1", "state": "pending", "attempts": 0, "error_code": ""}]}
    with pytest.raises(RecoveryError) as exc:
        JobRecoveryLedger.from_json(data)
    assert exc.value.code == "INVALID_SNAPSHOT"


def test_json_restart_recovery_no_rerun():
    led = JobRecoveryLedger(max_retries=2)
    led.register("done")
    led.run_job("done", lambda: None)
    led.register("part")
    state = {"fail": True}

    def executor():
        if state["fail"]:
            raise RuntimeError("crash")
    led.run_job("part", executor)
    restored = JobRecoveryLedger.from_json(led.to_json())
    assert restored.succeeded_ids == ("done",)
    with pytest.raises(RecoveryError) as exc:
        restored.run_job("done", lambda: None)              # 重啟後绝不重复执行
    assert exc.value.code == "ALREADY_SUCCEEDED"
    state["fail"] = False
    r = restored.run_job("part", executor)                  # 失败 job 安全续跑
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
