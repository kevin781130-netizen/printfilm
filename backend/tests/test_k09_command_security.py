"""K09-A 測試｜MCP Command Contract＋6 級權限＋安全閘門（純 CPU、零第三方）。

≥20 正負向成对覆盖：9 欄契約、冪等 replay 無副作用、同 id 異內容 409、版本衝突、
6 級權限越權拒止、DELETE/ADMIN 缺核准拒止、UI 座標／名稱模糊定位拒止、路徑穿越／UNC 拒止、
憑證脱敏稽核、project scope 越界拒止。L5 真 DS Bot／GPU GATED NOT RUN。
"""
from __future__ import annotations

import pytest

from app.services.mcp_command import (
    REDACTED,
    CommandSecurityError,
    CommandSecurityGateway,
    DirectorCommand,
    redact_sensitive,
)


def _cmd(operation="production_get_task_status", target="shot_001", revision=0,
         command_id="cmd_1", task_id="task_1", parameters=None,
         execution_status="pending", **auth):
    # K09-CLAUDE-FIX 條件 3：authorization 含 actor_id（gateway 以受信任 actor_permissions 定 granted 等级）。
    authorization = {"level": "READ", "actor_id": "w1"}
    authorization.update(auth)
    return DirectorCommand(
        command_id=command_id, task_id=task_id, target_object_id=target,
        expected_revision=revision, operation=operation,
        parameters=parameters if parameters is not None else {"note": "ok"},
        validation={}, authorization=authorization, execution_status=execution_status)


# ============================================================ 9 欄契約（正向＋反向）

def test_valid_command_all_nine_fields():
    c = _cmd()
    assert c.command_id == "cmd_1" and c.task_id == "task_1"
    assert c.target_object_id == "shot_001" and c.expected_revision == 0
    assert c.operation == "production_get_task_status"
    assert c.parameters == {"note": "ok"} and c.validation == {}
    assert c.authorization["level"] == "READ" and c.execution_status == "pending"
    assert c.required_permission == "READ" and c.effective_level == "READ"


def test_missing_required_field_raises():
    with pytest.raises(TypeError):                       # 9 欄缺一（無默认值欄）→dataclass 构造失败
        DirectorCommand(command_id="c", task_id="t", target_object_id="shot_1",
                        expected_revision=0, operation="discover_models",
                        parameters={}, validation={})    # 缺 authorization


def test_empty_fields_fail_closed():
    for kw in ({"command_id": ""}, {"task_id": " "}, {"operation": ""}, {"execution_status": ""}):
        with pytest.raises(CommandSecurityError):
            _cmd(**kw)


def test_expected_revision_validation():
    with pytest.raises(CommandSecurityError):
        _cmd(revision=-1)
    with pytest.raises(CommandSecurityError):
        DirectorCommand(command_id="c", task_id="t", target_object_id="shot_1",
                        expected_revision=True, operation="discover_models",
                        parameters={}, validation={}, authorization={})   # bool 拒止


# ============================================================ 穩定 Object ID／模糊定位拒止

@pytest.mark.parametrize("bad_target", ["chair_1", "shot_", "MY_SHOT_1", "scene_x y"])
def test_unstable_target_id_rejected(bad_target):
    with pytest.raises(CommandSecurityError) as exc:
        _cmd(target=bad_target)
    assert exc.value.code == "TARGET_ID_INVALID"


@pytest.mark.parametrize("good_target", ["proj_demo", "ep_02", "scene_a1", "shot_001",
                                         "asset_77", "cut_final"])
def test_stable_target_prefixes_accepted(good_target):
    assert _cmd(target=good_target).target_object_id == good_target


@pytest.mark.parametrize("forbidden_key", ["x", "y", "click_coords", "fuzzy_name",
                                           "fuzzy_name_match", "target_name"])
def test_fuzzy_or_coordinate_target_keys_rejected(forbidden_key):
    with pytest.raises(CommandSecurityError) as exc:
        _cmd(parameters={forbidden_key: "whatever"})
    assert exc.value.code == "FUZZY_OR_COORDINATE_TARGET_FORBIDDEN"


def test_coordinate_and_fuzzy_pair_rejected():
    with pytest.raises(CommandSecurityError):
        _cmd(parameters={"x": 100, "y": 200, "asset_path": "a.png"})


# ============================================================ operation 未知性

def test_unknown_operation_jsonrpc_minus_32602():
    with pytest.raises(CommandSecurityError) as exc:
        _cmd(operation="totally_unknown_op")
    assert exc.value.code == "UNKNOWN_OPERATION"
    assert exc.value.jsonrpc_code == -32602


# ============================================================ 6 級權限（越權拒止成对）

def test_permission_denial_and_pass_pairs():
    # READ 預設→READ op 通過；WRITE op 拒止
    assert _cmd().execution_status == "pending"
    with pytest.raises(CommandSecurityError) as e1:
        _cmd(operation="production_upsert_asset")            # 需 WRITE，預設 READ
    assert e1.value.code == "PERMISSION_DENIED" and e1.value.http_status == 403
    assert _cmd(operation="production_upsert_asset", level="WRITE").required_permission == "WRITE"
    # GENERATE
    with pytest.raises(CommandSecurityError):
        _cmd(operation="longstory_generate", level="WRITE")
    _cmd(operation="longstory_generate", level="GENERATE")
    # RENDER
    with pytest.raises(CommandSecurityError):
        _cmd(operation="production_compose_video", level="GENERATE")
    _cmd(operation="production_compose_video", level="RENDER")
    # 權限階層單調（READ 不能做任何高階 op）
    for op, req in (("production_upsert_asset", "WRITE"), ("longstory_generate", "GENERATE"),
                    ("production_compose_video", "RENDER"), ("production_cancel_video", "DELETE"),
                    ("admin_reset_project", "ADMIN")):
        with pytest.raises(CommandSecurityError) as exc:
            _cmd(operation=op, level="READ")
        assert exc.value.code == "PERMISSION_DENIED"


def test_invalid_permission_level_rejected():
    with pytest.raises(CommandSecurityError) as exc:
        _cmd(level="SUPERUSER")
    assert exc.value.code == "INVALID_PERMISSION_LEVEL"


# ============================================================ 破壞性操作核准（DELETE/ADMIN）

def test_destructive_without_token_rejected():
    for op in ("production_cancel_video", "admin_reset_project"):
        with pytest.raises(CommandSecurityError) as exc:
            _cmd(operation=op, level="DELETE" if op == "production_cancel_video" else "ADMIN")
        assert exc.value.code == "DESTRUCTIVE_APPROVAL_REQUIRED" and exc.value.http_status == 403


def test_destructive_with_token_passes():
    c = _cmd(operation="production_cancel_video", level="DELETE", human_approval_token="tok-1")
    assert c.required_permission == "DELETE"
    c2 = _cmd(operation="admin_reset_project", level="ADMIN", human_approval_token="tok-2")
    assert c2.required_permission == "ADMIN"


# ============================================================ 路徑閘門

@pytest.mark.parametrize("bad_path", [
    "../secrets.json", "assets/../../etc/passwd",
    "\\\\server\\share\\x.png", "//server/share/x.png",
    "C:\\Windows\\system32\\x.png", "/etc/x.png",
    "tool.exe", "archive.zip",
])
def test_path_gate_rejects(bad_path):
    # K09-CLAUDE-FIX 條件 4（C6）：只检 PATH_PARAM_KEYS——以 file_path 键实证。
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 0)
    r = gw.submit(_cmd(parameters={"file_path": bad_path}))
    assert r["ok"] is False and r["code"] == "PATH_NOT_ALLOWED"


def test_path_gate_accepts_relative_and_rooted():
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 0)
    assert gw.submit(_cmd(parameters={"file_path": "assets/ref.png"}))["ok"] is True
    # K09-C QA O-1（严格規則）：凡含 ":" 一律 PATH_NOT_ALLOWED——Windows _drive 路徑（含
    # allowed_roots 下）全拒；rooted 闸以 POSIX 绝对路徑实证。
    gw2 = CommandSecurityGateway(allowed_roots=["/srv/projects"])
    gw2.set_revision("shot_001", 0)
    assert gw2.submit(_cmd(parameters={"file_path": "/srv/projects/x/ref.png"}))["ok"] is True
    # 乐观锁检查先于路径闸——c2 需带当前 revision（1）。
    assert gw2.submit(_cmd(command_id="c2", revision=1, parameters={"file_path": "/etc/x.png"}))["code"] == "PATH_NOT_ALLOWED"
    gw3 = CommandSecurityGateway(allowed_roots=["D:/AI/projects"])
    gw3.set_revision("shot_001", 0)
    assert gw3.submit(_cmd(command_id="c3", parameters={"file_path": "C:relative.png"}))["code"] == "PATH_NOT_ALLOWED"
    assert gw3.submit(_cmd(command_id="c4", parameters={"file_path": "D:/AI/projects/x.png"}))["code"] == "PATH_NOT_ALLOWED"


# ============================================================ 冪等帳本

def _write_gw(**kw):
    # K09-CLAUDE-FIX 條件 3：伺服器側受信任 granted 等级（預設僅 READ；此處授 w1 WRITE）。
    return CommandSecurityGateway(actor_permissions={"w1": "WRITE"}, **kw)


def test_idempotent_replay_no_side_effects():
    gw = _write_gw()
    gw.set_revision("shot_001", 3)
    r1 = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=3))
    assert r1["ok"] is True and r1["replayed"] is False and r1["new_revision"] == 4
    r2 = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=3))
    assert r2["ok"] is True and r2["replayed"] is True          # 同 task+command 同 payload→replay
    assert r2["new_revision"] == 4                              # 無副作用（未再 +1）


def test_same_id_different_payload_409():
    gw = _write_gw()
    gw.set_revision("shot_001", 1)
    assert gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=1))["ok"] is True
    r = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=1,
                       parameters={"note": "different"}))
    assert r["ok"] is False and r["code"] == "IDEMPOTENCY_KEY_REUSED" and r["http_status"] == 409


def test_failed_command_not_cached():
    gw = _write_gw()
    gw.set_revision("shot_001", 0)
    bad = gw.submit(_cmd(command_id="cmd_x", parameters={"file_path": "../x.png"}))
    assert bad["ok"] is False                                    # 路徑拒止→失敗
    fixed = gw.submit(_cmd(command_id="cmd_x", parameters={"note": "ok"}))
    assert fixed["ok"] is True and fixed["replayed"] is False    # 同 id 修正版→正常接受（非 replay）


# ============================================================ 樂觀併發

def test_revision_conflict_and_advance():
    gw = _write_gw()
    gw.set_revision("shot_001", 5)
    r = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=4))
    assert r["ok"] is False and r["code"] == "REVISION_CONFLICT" and r["http_status"] == 409
    r2 = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=5,
                        command_id="cmd_rev"))
    assert r2["ok"] is True and r2["new_revision"] == 6


# ============================================================ 憑證脱敏稽核

def test_audit_redacts_credentials_case_insensitive():
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 0)
    r = gw.submit(_cmd(parameters={"asset_path": "a.png", "api_key": "sk-real-value-123",
                                   "API_KEY": "x", "Password": "p", "Authorization": "Bearer z"}))
    audit = r["audit"]
    assert audit["parameters"]["api_key"] == REDACTED
    assert audit["parameters"]["API_KEY"] == REDACTED
    assert audit["parameters"]["Password"] == REDACTED
    assert audit["parameters"]["Authorization"] == REDACTED
    assert audit["parameters"]["asset_path"] == "a.png"          # 非敏感保留
    blob = str(r)
    for leak in ("sk-real-value-123", "Bearer z"):
        assert leak not in blob                                   # 敏感值绝不進稽核輸出


def test_human_approval_token_redacted_in_audit():
    gw = CommandSecurityGateway()
    r = gw.submit(_cmd(operation="production_cancel_video", level="DELETE",
                       human_approval_token="secret-tok-xyz"))
    # "authorization" key 本身含敏感片段→整个 authorization 块红脱敏（更严格行为）
    assert r["audit"]["authorization"] == REDACTED
    assert "secret-tok-xyz" not in str(r)


# ============================================================ project scope 越界

def test_project_scope_violation_and_pass():
    gw = CommandSecurityGateway(project_id="proj_a")
    gw.set_revision("shot_001", 0)
    r = gw.submit(_cmd(command_id="cmd_s1", scope_project="proj_b"))
    assert r["ok"] is False and r["code"] == "PROJECT_SCOPE_VIOLATION" and r["http_status"] == 403
    assert gw.submit(_cmd(command_id="cmd_s2", scope_project="proj_a"))["ok"] is True
    # K09-CLAUDE-FIX 條件 3（C4）：project_id 設定時 scope_project 必填（空→拒，不再放行）。
    r3 = gw.submit(_cmd(command_id="cmd_s3", scope_project=""))
    assert r3["ok"] is False and r3["code"] == "PROJECT_SCOPE_VIOLATION"


# ============================================================ K09-CLAUDE-FIX 條件 2–6 負向測試

def test_server_side_permissions_not_self_declared():
    # 條件 3（C4）：请求方自报 ADMIN 但伺服器僅授予 READ→PERMISSION_DENIED。
    gw = CommandSecurityGateway(actor_permissions={"w1": "READ"})
    gw.set_revision("shot_001", 0)
    r = gw.submit(_cmd(operation="admin_reset_project", level="ADMIN",
                       human_approval_token="tok", command_id="cmd_adm"))
    assert r["ok"] is False and r["code"] == "PERMISSION_DENIED" and r["http_status"] == 403
    # 未設定 actor_permissions→預設僅 READ（WRITE 操作拒止）。
    gw2 = CommandSecurityGateway()
    gw2.set_revision("shot_001", 0)
    r2 = gw2.submit(_cmd(operation="production_upsert_asset", level="WRITE", command_id="cmd_w"))
    assert r2["ok"] is False and r2["code"] == "PERMISSION_DENIED"
    # 授予 WRITE→通过（条件 3 正向）。
    gw3 = CommandSecurityGateway(actor_permissions={"w1": "WRITE"})
    gw3.set_revision("shot_001", 0)
    assert gw3.submit(_cmd(operation="production_upsert_asset", level="WRITE",
                           command_id="cmd_w3"))["ok"] is True


def test_optimistic_lock_unknown_object_fail_closed():
    # 條件 4（C5）：未登記物件＋非建立操作→OBJECT_NOT_FOUND(404)（不得給任何 revision 就放行）。
    gw = CommandSecurityGateway()
    r = gw.submit(_cmd(operation="production_get_task_status", revision=999))
    assert r["ok"] is False and r["code"] == "OBJECT_NOT_FOUND" and r["http_status"] == 404
    # 建立类操作（production_create_shot，WRITE 授予）＋expected_revision=0→放行（new_revision=1）。
    gw2 = CommandSecurityGateway(actor_permissions={"w1": "WRITE"})
    r2 = gw2.submit(_cmd(operation="production_create_shot", level="WRITE", revision=0,
                         command_id="cmd_create"))
    assert r2["ok"] is True and r2["new_revision"] == 1
    # 建立类操作但物件已登記且 expected_revision 不符→REVISION_CONFLICT。
    gw2.set_revision("shot_002", 0)
    r3 = gw2.submit(_cmd(operation="production_create_shot", target="shot_002", level="WRITE",
                         revision=5, command_id="cmd_c2"))
    assert r3["ok"] is False and r3["code"] == "REVISION_CONFLICT"


def test_destructive_requires_server_issued_token():
    # 條件 3（F-01／H13）：任意字串 token→APPROVAL_TOKEN_INVALID；伺服器簽發绑定→通过。
    gw = CommandSecurityGateway(actor_permissions={"w1": "DELETE"})
    gw.set_revision("shot_001", 0)
    r = gw.submit(_cmd(operation="production_cancel_video", level="DELETE",
                       human_approval_token="tok", approval_token="anything",
                       command_id="cmd_del"))
    assert r["ok"] is False and r["code"] == "APPROVAL_TOKEN_INVALID" and r["http_status"] == 403
    # 簽發绑定 (task, command, operation)——绑定不符→拒。
    token = gw.issue_approval_token("task_other", "cmd_del", "production_cancel_video", "boss", "human")
    r2 = gw.submit(_cmd(operation="production_cancel_video", level="DELETE",
                        human_approval_token="tok", approval_token=token, command_id="cmd_del"))
    assert r2["ok"] is False and r2["code"] == "APPROVAL_TOKEN_INVALID"
    # 正確綁定→通过。
    good = gw.issue_approval_token("task_1", "cmd_del", "production_cancel_video", "boss", "human")
    assert gw.submit(_cmd(operation="production_cancel_video", level="DELETE",
                          human_approval_token="tok", approval_token=good,
                          command_id="cmd_del"))["ok"] is True
    # bot 角色簽發→BOT_APPROVAL_FORBIDDEN。
    with pytest.raises(CommandSecurityError) as exc:
        gw.issue_approval_token("task_1", "cmd_x", "delete_asset", "bot", "bot")
    assert exc.value.code == "BOT_APPROVAL_FORBIDDEN"


def test_path_gate_only_checks_path_keys_and_trailing_chars():
    # 條件 4（C6）：普通字串值（note）不当路徑——"Shot 1: wide angle"／"version 2.5" 不误挡。
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 0)
    r = gw.submit(_cmd(parameters={"note": "Shot 1: wide angle", "version": "2.5"}))
    assert r["ok"] is True
    # 尾端點／空白剥除：x.exe.／x.exe␠ 拦截至 PATH_NOT_ALLOWED（revision 检查先于路径闸→带当前 rev）。
    r2 = gw.submit(_cmd(command_id="c2", revision=1, parameters={"file_path": "a/x.exe."}))
    assert r2["ok"] is False and r2["code"] == "PATH_NOT_ALLOWED"
    r3 = gw.submit(_cmd(command_id="c3", revision=1, parameters={"file_path": "a/x.exe "}))
    assert r3["ok"] is False and r3["code"] == "PATH_NOT_ALLOWED"


def test_string_value_credential_redaction():
    # 條件 5（C7／F-08）：字串值中的 Bearer／URL 參數憑證／://user:pass@ 全脱敏。
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 0)
    r = gw.submit(_cmd(parameters={
        "url": "https://api.example.com/v1?token=SUPERSECRET123&x=1",
        "hdr": "Bearer SUPERSECRET456",
        "cred": "postgres://admin:DBPASS789@db.internal:5432/x",
        "note": "clean value"}))
    assert r["ok"] is True
    audit = str(r["audit"])
    for leak in ("SUPERSECRET123", "SUPERSECRET456", "DBPASS789"):
        assert leak not in audit
    assert "***REDACTED***" in audit
    # 擴充敏感鍵：private_key／passphrase／connection_string／dsn／jwt。
    r2 = gw.submit(_cmd(command_id="c2", parameters={
        "private_key": "PEMDATA", "passphrase": "pp", "connection_string": "cs",
        "dsn": "d", "jwt": "j"}))
    a2 = r2["audit"]["parameters"]
    assert all(a2[k] == REDACTED for k in ("private_key", "passphrase",
                                           "connection_string", "dsn", "jwt"))


def test_ledger_bound_to_task_command():
    # 條件 6（F-02/F-03）：同 command_id 不同 task→不同鍵（replay 不可完成另一任務）。
    gw = _write_gw()
    gw.set_revision("shot_001", 0)
    r1 = gw.submit(_cmd(command_id="cmd_same", task_id="task_a",
                        operation="production_upsert_asset", level="WRITE", revision=0))
    assert r1["ok"] is True
    # r1 成功後 revision 已 +1——r2 带当前 revision（不同 task→不同鍵→非 replay）。
    r2 = gw.submit(_cmd(command_id="cmd_same", task_id="task_b",
                        operation="production_upsert_asset", level="WRITE", revision=1))
    assert r2["ok"] is True and r2["replayed"] is False    # 不同 task→非 replay


def test_path_keys_coverage_and_nested():
    # 條件 4：PATH_PARAM_KEYS 全覆盖（output_path/source_path/dir/root）＋巢狀路徑键。
    # 路徑拒止→revision 不advance（恒 0）→ 全部带 revision=0。
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 0)
    for key in ("output_path", "source_path", "dir", "root"):
        r = gw.submit(_cmd(command_id=f"c_{key}", revision=0, parameters={key: "../x.png"}))
        assert r["code"] == "PATH_NOT_ALLOWED", f"key={key}"
    # 巢狀路徑键（非顶键）亦检。
    r2 = gw.submit(_cmd(command_id="c_nested", revision=0,
                        parameters={"meta": {"path": "a/x.exe"}}))
    assert r2["code"] == "PATH_NOT_ALLOWED"


def test_error_message_credentials_redacted():
    # 條件 5：错误訊息中的憑證段亦脱敏（://user:pass@）。
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 0)
    r = gw.submit(_cmd(parameters={"file_path": "://admin:SECRETPASS@evil/x.png"}))
    assert r["ok"] is False
    assert "SECRETPASS" not in str(r)


def test_url_param_variants_redacted():
    out = redact_sensitive("https://x/y?api_key=AAA&auth=BBB&secret=CCC&password=DDD&keep=ok")
    for leak in ("AAA", "BBB", "CCC", "DDD"):
        assert leak not in out
    assert "keep=ok" in out


def test_issue_token_unknown_operation():
    gw = CommandSecurityGateway()
    with pytest.raises(CommandSecurityError) as exc:
        gw.issue_approval_token("t1", "c1", "no_such_op", "boss", "human")
    assert exc.value.code == "UNKNOWN_OPERATION" and exc.value.jsonrpc_code == -32602


def test_threaded_gateway_ledger_atomicity():
    # 條件 2：多執行緒同時 submit 同 (task, command)→只 1 個非 replay，其余 replay。
    import threading
    gw = _write_gw()
    gw.set_revision("shot_001", 0)
    results = []
    barrier = threading.Barrier(4)

    def worker(i):
        barrier.wait()
        results.append(gw.submit(_cmd(operation="production_upsert_asset", level="WRITE",
                                      revision=0, command_id="cmd_t")))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    fresh = [r for r in results if not r.get("replayed")]
    replays = [r for r in results if r.get("replayed")]
    assert len(fresh) == 1 and len(replays) == 3
    assert gw._revisions["shot_001"] == 1                  # revision 只 +1（無重複副作用）


def test_max_retries_valid_ints():
    # F-07 正向：非負 int 合法（0／2）。
    wf_ok = WorkflowEngineLocal()
    assert wf_ok.register_task("t0", max_retries=0).max_retries == 0
    assert wf_ok.register_task("t2", max_retries=2).max_retries == 2


# 局部别名（避免顶部重复 import）
from app.services.agent_workflow import WorkflowEngine as WorkflowEngineLocal  # noqa: E402


def test_threaded_claim_atomicity():
    # 條件 2（C3）：强制交错多執行緒認領同一任務→只 1 個成功、token 唯一。
    import threading
    from app.services.agent_workflow import WorkflowEngine, WorkflowError as WFError
    wf = WorkflowEngine()
    wf.register_task("race")
    results = []
    barrier = threading.Barrier(4)

    def worker(i):
        barrier.wait()                                     # 强制交错
        try:
            tok = wf.claim_task("race", f"w{i}", 30)
            results.append(("ok", i, tok))
        except WFError as exc:
            results.append(("denied", i, exc.code))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    oks = [r for r in results if r[0] == "ok"]
    assert len(oks) == 1                                   # 只 1 個 worker 認領成功
    assert wf.get_task("race").fencing_token == oks[0][2]  # token 唯一遞增