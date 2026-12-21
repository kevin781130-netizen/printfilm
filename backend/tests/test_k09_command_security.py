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
)


def _cmd(operation="production_get_task_status", target="shot_001", revision=0,
         command_id="cmd_1", task_id="task_1", parameters=None,
         execution_status="pending", **auth):
    authorization = {"level": "READ"}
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
    gw = CommandSecurityGateway()
    r = gw.submit(_cmd(parameters={"asset_path": bad_path}))
    assert r["ok"] is False and r["code"] == "PATH_NOT_ALLOWED"


def test_path_gate_accepts_relative_and_rooted():
    gw = CommandSecurityGateway()
    assert gw.submit(_cmd(parameters={"asset_path": "assets/ref.png"}))["ok"] is True
    # K09-C QA O-1（严格規則）：凡含 ":" 一律 PATH_NOT_ALLOWED——Windows _drive 路徑（含
    # allowed_roots 下）全拒；rooted 闸以 POSIX 绝对路徑实证。
    gw2 = CommandSecurityGateway(allowed_roots=["/srv/projects"])
    assert gw2.submit(_cmd(parameters={"p": "/srv/projects/x/ref.png"}))["ok"] is True
    assert gw2.submit(_cmd(command_id="c2", parameters={"p": "/etc/x.png"}))["code"] == "PATH_NOT_ALLOWED"
    gw3 = CommandSecurityGateway(allowed_roots=["D:/AI/projects"])
    assert gw3.submit(_cmd(command_id="c3", parameters={"p": "C:relative.png"}))["code"] == "PATH_NOT_ALLOWED"
    assert gw3.submit(_cmd(command_id="c4", parameters={"p": "D:/AI/projects/x.png"}))["code"] == "PATH_NOT_ALLOWED"


# ============================================================ 冪等帳本

def test_idempotent_replay_no_side_effects():
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 3)
    r1 = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=3))
    assert r1["ok"] is True and r1["replayed"] is False and r1["new_revision"] == 4
    r2 = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=3))
    assert r2["ok"] is True and r2["replayed"] is True          # 同 id 同 payload→replay
    assert r2["new_revision"] == 4                              # 無副作用（未再 +1）


def test_same_id_different_payload_409():
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 1)
    assert gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=1))["ok"] is True
    r = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=1,
                       parameters={"note": "different"}))
    assert r["ok"] is False and r["code"] == "IDEMPOTENCY_KEY_REUSED" and r["http_status"] == 409


def test_failed_command_not_cached():
    gw = CommandSecurityGateway()
    bad = gw.submit(_cmd(command_id="cmd_x", parameters={"asset_path": "../x.png"}))
    assert bad["ok"] is False                                    # 路徑拒止→失敗
    fixed = gw.submit(_cmd(command_id="cmd_x", parameters={"note": "ok"}))
    assert fixed["ok"] is True and fixed["replayed"] is False    # 同 id 修正版→正常接受（非 replay）


# ============================================================ 樂觀併發

def test_revision_conflict_and_advance():
    gw = CommandSecurityGateway()
    gw.set_revision("shot_001", 5)
    r = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=4))
    assert r["ok"] is False and r["code"] == "REVISION_CONFLICT" and r["http_status"] == 409
    r2 = gw.submit(_cmd(operation="production_upsert_asset", level="WRITE", revision=5,
                        command_id="cmd_rev"))
    assert r2["ok"] is True and r2["new_revision"] == 6


# ============================================================ 憑證脱敏稽核

def test_audit_redacts_credentials_case_insensitive():
    gw = CommandSecurityGateway()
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
    r = gw.submit(_cmd(command_id="cmd_s1", scope_project="proj_b"))
    assert r["ok"] is False and r["code"] == "PROJECT_SCOPE_VIOLATION" and r["http_status"] == 403
    assert gw.submit(_cmd(command_id="cmd_s2", scope_project="proj_a"))["ok"] is True
    assert gw.submit(_cmd(command_id="cmd_s3", scope_project=""))["ok"] is True  # 空 scope→不检查