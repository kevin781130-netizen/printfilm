"""KNIFE 01 安全加固回歸測試：F-04（日誌路徑驗證）與 F-05（受信任 Manifest 驗證）。

所有測試皆使用隔離的暫存目錄（tmp_path）與 mock 程序執行，絕不寫入系統目錄，
亦絕不執行任何任意外部命令或 payload。
"""
from __future__ import annotations

import copy
import json
import struct
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.services.engine_controller import (
    EngineProcessSpec,
    LocalEngineController,
    create_engine_controller_app,
    load_log_roots_from_file,
    load_specs_from_file,
)
from app.services.engines.paths import AllowedRoots, PathAccessError, check_log_file, resolve_log_file
from app.services.engines.profile import EngineProfile
from app.services.engines.registry import get_engine_registry

AUTH_HEADERS = {"Authorization": "Bearer test-sec-token"}
H3_ID = "minimax-h3-fl2va"
H3_VER = "1.0.0"


def _write_gguf(path: Path) -> Path:
    path.write_bytes(b"GGUF" + b"\x03\x00\x00\x00" + b"\x00" * 64)
    return path


def _write_safetensors(path: Path) -> Path:
    header = json.dumps({"__metadata__": {}}).encode("utf-8")
    path.write_bytes(struct.pack("<Q", len(header)) + header + b"\x00" * 16)
    return path


def _setup_controller(tmp_path: Path, *, explicit_log_roots: list[str] | None = None):
    models_root = tmp_path / "models"
    logs_root = tmp_path / "logs"
    outside_dir = tmp_path / "outside"
    (models_root / "loras").mkdir(parents=True)
    logs_root.mkdir(parents=True)
    outside_dir.mkdir(parents=True)

    exe = models_root / "sd-server.exe"
    exe.write_bytes(b"MZ")
    tree = {
        "root": models_root,
        "logs_root": logs_root,
        "outside_dir": outside_dir,
        "exe": exe,
        "diffusion_model": _write_gguf(models_root / "h3.gguf"),
        "llm": _write_gguf(models_root / "te.gguf"),
        "video_vae": _write_safetensors(models_root / "vvae.safetensors"),
        "audio_vae": _write_safetensors(models_root / "avae.safetensors"),
        "lora_dir": models_root / "loras",
    }

    legacy_log_dir = tmp_path / "legacy_h3_logs"
    legacy_log_dir.mkdir()
    legacy_log = legacy_log_dir / "sd-server.log"

    config_path = tmp_path / "controller.json"
    config_data = {
        "local-video": {
            "command": [str(exe), "--listen-port", "8090"],
            "health_url": "http://127.0.0.1:8090/v1/models",
            "log_file": str(legacy_log),
        },
        "browse_roots": [str(models_root)],
        "log_roots": [str(logs_root)] if explicit_log_roots is None else explicit_log_roots,
    }
    config_path.write_text(json.dumps(config_data), encoding="utf-8")
    specs = load_specs_from_file(config_path)
    controller = LocalEngineController(
        specs,
        auth_token="test-sec-token",
        config_path=config_path,
        browse_roots=[str(models_root)],
        log_roots=[str(logs_root)] if explicit_log_roots is None else explicit_log_roots,
    )
    client = TestClient(create_engine_controller_app(controller))
    return controller, client, config_path, tree, legacy_log


def _h3_manifest_dict() -> dict:
    return get_engine_registry().manifest(H3_ID, H3_VER).public_dict()


def _h3_profile_dict(tree: dict[str, Path], *, log_file: str = "", extra_args: list[str] | None = None) -> dict:
    profile = EngineProfile.model_validate({
        "id": "h3-sec",
        "name": "H3 安全測試",
        "manifest_id": H3_ID,
        "manifest_version": H3_VER,
        "component_paths": {
            "diffusion_model": str(tree["diffusion_model"]),
            "llm": str(tree["llm"]),
            "video_vae": str(tree["video_vae"]),
            "audio_vae": str(tree["audio_vae"]),
            "lora_dir": str(tree["lora_dir"]),
        },
        "options": {"offload_to_cpu": True, "flash_attn": "off,diffusion=on"},
        "runtime": {
            "executable": str(tree["exe"]),
            "port": 8090,
            "log_file": log_file,
            "extra_args": extra_args or [],
        },
    })
    return profile.model_dump(mode="json")


# ---------------------------------------------------------------- F-04: 日誌路徑驗證


def test_f04_valid_log_path_and_legacy_h3_log_preservation(tmp_path):
    controller, client, config_path, tree, legacy_log = _setup_controller(tmp_path)
    assert load_log_roots_from_file(config_path) == [str(tree["logs_root"])]

    # 1. Profile 未填 log_file → 保留既有的受信任 H3 日誌路徑
    resp = client.put(
        "/engines/local-video",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file="")},
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    assert controller.spec_for("local-video").log_file == str(legacy_log)

    # 2. Profile 指定允許目錄內的合法日誌路徑 → 通過並存成規範化路徑
    valid_log = tree["logs_root"] / "h3-runtime.log"
    val_resp = client.post(
        "/fs/validate",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=str(valid_log))},
        headers=AUTH_HEADERS,
    )
    assert val_resp.status_code == 200, val_resp.text
    assert val_resp.json()["components"]["log_file"]["status"] == "OK"

    put_resp = client.put(
        "/engines/local-video",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=str(valid_log))},
        headers=AUTH_HEADERS,
    )
    assert put_resp.status_code == 200, put_resp.text
    assert controller.spec_for("local-video").log_file == str(valid_log.resolve())


def test_f04_rejects_unauthorized_directory(tmp_path):
    controller, client, _, tree, legacy_log = _setup_controller(tmp_path)
    unauthorized_log = tree["outside_dir"] / "evil.log"

    val_resp = client.post(
        "/fs/validate",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=str(unauthorized_log))},
        headers=AUTH_HEADERS,
    )
    assert val_resp.status_code == 200
    assert val_resp.json()["components"]["log_file"]["status"] == "PATH_OUTSIDE_ROOTS"

    put_resp = client.put(
        "/engines/local-video",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=str(unauthorized_log))},
        headers=AUTH_HEADERS,
    )
    assert put_resp.status_code == 400
    assert put_resp.json()["detail"]["code"] == "PATH_VALIDATION_FAILED"
    assert controller.spec_for("local-video").log_file == str(legacy_log)
    assert not unauthorized_log.exists()


def test_f04_rejects_path_traversal_and_relative_paths(tmp_path):
    _, client, _, tree, _ = _setup_controller(tmp_path)
    traversal_escape = str(tree["logs_root"]) + "/../outside/escaped.log"
    traversal_internal = str(tree["logs_root"]) + "/sub/../h3.log"

    for bad_path, expected_code in (
        (traversal_escape, "PATH_TRAVERSAL"),
        (traversal_internal, "PATH_TRAVERSAL"),
        ("relative/h3.log", "PATH_NOT_ABSOLUTE"),
    ):
        val_resp = client.post(
            "/fs/validate",
            json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=bad_path)},
            headers=AUTH_HEADERS,
        )
        assert val_resp.status_code == 200
        assert val_resp.json()["components"]["log_file"]["status"] == expected_code

        put_resp = client.put(
            "/engines/local-video",
            json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=bad_path)},
            headers=AUTH_HEADERS,
        )
        assert put_resp.status_code == 400
        assert put_resp.json()["detail"]["code"] == "PATH_VALIDATION_FAILED"


def test_f04_rejects_symlink_escape_file_and_parent_dir(tmp_path, monkeypatch):
    _, client, _, tree, _ = _setup_controller(tmp_path)
    roots = AllowedRoots.from_strings([str(tree["logs_root"])])
    outside_target = tree["outside_dir"] / "target.log"
    outside_target.write_text("do-not-touch", encoding="utf-8")

    # 情境 A：日誌檔案本身為符號連結（實際建立失敗時以 mock 模擬，確保跨權限環境皆驗證）
    link_file = tree["logs_root"] / "link.log"
    created_real_symlink = False
    try:
        link_file.symlink_to(outside_target)
        created_real_symlink = True
    except OSError:
        link_file.write_text("", encoding="utf-8")
        orig_is_symlink = Path.is_symlink

        def fake_is_symlink(self: Path) -> bool:
            if self == link_file or self == link_file.resolve():
                return True
            return orig_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    with pytest.raises(PathAccessError) as exc:
        resolve_log_file(roots, str(link_file))
    # 符號連結與 Junction 統一回報為 Reparse Point（見 paths.is_reparse_point）
    assert exc.value.code in {"SYMLINK_NOT_ALLOWED", "REPARSE_POINT_NOT_ALLOWED"}

    put_resp = client.put(
        "/engines/local-video",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=str(link_file))},
        headers=AUTH_HEADERS,
    )
    assert put_resp.status_code == 400
    assert put_resp.json()["detail"]["code"] == "PATH_VALIDATION_FAILED"

    # 情境 B：父目錄為指向外部的符號連結逃逸
    escaped_parent = tree["logs_root"] / "dir_link"
    escaped_log = escaped_parent / "escape.log"
    if created_real_symlink:
        escaped_parent.symlink_to(tree["outside_dir"], target_is_directory=True)
    else:
        escaped_parent.mkdir()
        orig_resolve = Path.resolve

        def fake_resolve(self: Path, strict: bool = False) -> Path:
            if self == escaped_parent:
                return orig_resolve(tree["outside_dir"], strict=strict)
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", fake_resolve)

    with pytest.raises(PathAccessError) as exc2:
        resolve_log_file(roots, str(escaped_log))
    # 真實連結會先被 Reparse Point 檢查攔下；模擬 resolve 的情境則落在允許目錄檢查
    assert exc2.value.code in {"PATH_OUTSIDE_ROOTS", "REPARSE_POINT_NOT_ALLOWED"}

    put_resp2 = client.put(
        "/engines/local-video",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=str(escaped_log))},
        headers=AUTH_HEADERS,
    )
    assert put_resp2.status_code == 400
    assert put_resp2.json()["detail"]["code"] == "PATH_VALIDATION_FAILED"


def test_f04_rejects_missing_directory_and_empty_log_roots(tmp_path):
    _, client, _, tree, _ = _setup_controller(tmp_path)
    missing_dir = tree["logs_root"] / "nonexistent_subdir"
    missing_log = missing_dir / "engine.log"

    val_resp = client.post(
        "/fs/validate",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=str(missing_log))},
        headers=AUTH_HEADERS,
    )
    assert val_resp.status_code == 200
    assert val_resp.json()["components"]["log_file"]["status"] == "LOG_DIR_MISSING"

    put_resp = client.put(
        "/engines/local-video",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree, log_file=str(missing_log))},
        headers=AUTH_HEADERS,
    )
    assert put_resp.status_code == 400
    assert put_resp.json()["detail"]["code"] == "PATH_VALIDATION_FAILED"
    assert not missing_dir.exists()

    # Fail closed when log_roots is empty
    empty_check = check_log_file(AllowedRoots.from_strings([]), str(tree["logs_root"] / "a.log"))
    assert empty_check["status"] == "NO_ALLOWED_ROOTS"


@pytest.mark.asyncio
async def test_f04_do_load_refuses_symlink_or_missing_log_dir_without_spawning(tmp_path, monkeypatch):
    controller, _, _, tree, _ = _setup_controller(tmp_path)
    missing_log = tmp_path / "does_not_exist" / "x.log"
    spec = EngineProcessSpec(
        engine="local-video",
        command=(str(tree["exe"]), "--listen-port", "8090"),
        health_url="http://127.0.0.1:8090/v1/models",
        log_file=str(missing_log),
    )
    controller._specs["local-video"] = spec
    with patch("app.services.engine_controller.subprocess.Popen") as mocked_popen:
        code, body = await controller._do_load(
            engine="local-video",
            model_id="sd-cpp-local",
            device_id="gpu:0",
            operation_id="op-1",
            request_id="req-1",
        )
    # 錯誤碼附上具體原因，例如 INVALID_LOG_FILE_PATH: LOG_DIR_MISSING
    assert code == 500 and body["error"].startswith("INVALID_LOG_FILE_PATH")
    mocked_popen.assert_not_called()
    assert not missing_log.parent.exists()


# ---------------------------------------------------------------- F-05: 受信任 Manifest 驗證


def test_f05_accepts_trusted_registered_manifest_and_preserves_h3(tmp_path):
    controller, client, _, tree, _ = _setup_controller(tmp_path)
    assert controller.engine_registry is get_engine_registry()

    # 附帶與本機註冊版本完全一致的 manifest
    resp = client.put(
        "/engines/local-video",
        json={"manifest": _h3_manifest_dict(), "profile": _h3_profile_dict(tree)},
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 200, resp.text
    cmd = controller.spec_for("local-video").command
    assert cmd[0] == str(tree["exe"])
    assert "--diffusion-model" in cmd and "--audio-vae" in cmd

    # 省略 payload.manifest，僅由 profile.manifest_id/version 向本機受信任 Registry 解析
    resp_profile_only = client.put(
        "/engines/local-video",
        json={"profile": _h3_profile_dict(tree)},
        headers=AUTH_HEADERS,
    )
    assert resp_profile_only.status_code == 200, resp_profile_only.text


def test_f05_rejects_unknown_and_forged_manifest(tmp_path):
    controller, client, _, tree, _ = _setup_controller(tmp_path)
    before = controller.spec_for("local-video").command

    forged = copy.deepcopy(_h3_manifest_dict())
    forged["manifest_id"] = "forged-evil-engine"
    forged["runtime"]["kind"] = "openai-compatible-server"
    forged["runtime"]["command_template"] = ["--not-executed", "placeholder"]

    profile = _h3_profile_dict(tree)
    profile["manifest_id"] = "forged-evil-engine"

    for endpoint, method in (("/engines/local-video", "put"), ("/fs/validate", "post")):
        resp = getattr(client, method)(endpoint, json={"manifest": forged, "profile": profile}, headers=AUTH_HEADERS)
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"]["code"] == "MANIFEST_NOT_TRUSTED"

    # 未知 manifest（不附帶 manifest 欄位）
    resp_unknown = client.put("/engines/local-video", json={"profile": profile}, headers=AUTH_HEADERS)
    assert resp_unknown.status_code == 400
    assert resp_unknown.json()["detail"]["code"] == "MANIFEST_NOT_TRUSTED"
    assert controller.spec_for("local-video").command == before


def test_f05_rejects_modified_command_template_and_tampered_bindings(tmp_path):
    controller, client, _, tree, _ = _setup_controller(tmp_path)
    before = controller.spec_for("local-video").command

    # 竄改 1：保留合法 H3 ID/版本，但改為 openai-compatible-server 並注入 command_template
    tampered_cmd_template = copy.deepcopy(_h3_manifest_dict())
    tampered_cmd_template["runtime"]["kind"] = "openai-compatible-server"
    tampered_cmd_template["runtime"]["command_template"] = ["-c", "benign_test_marker_never_run"]

    resp = client.put(
        "/engines/local-video",
        json={"manifest": tampered_cmd_template, "profile": _h3_profile_dict(tree)},
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["code"] == "MANIFEST_TAMPERED"

    # 竄改 2：僅在合法 H3 Manifest 的 runtime 中偷偷加入 command_template
    tampered_extra_template = copy.deepcopy(_h3_manifest_dict())
    tampered_extra_template["runtime"]["command_template"] = ["--injected-flag"]
    resp2 = client.put(
        "/engines/local-video",
        json={"manifest": tampered_extra_template, "profile": _h3_profile_dict(tree)},
        headers=AUTH_HEADERS,
    )
    assert resp2.status_code == 400
    assert resp2.json()["detail"]["code"] == "MANIFEST_TAMPERED"

    # 竄改 3：竄改元件 CLI binding
    tampered_binding = copy.deepcopy(_h3_manifest_dict())
    tampered_binding["components"][0]["binding"] = "--evil-flag"
    resp3 = client.put(
        "/engines/local-video",
        json={"manifest": tampered_binding, "profile": _h3_profile_dict(tree)},
        headers=AUTH_HEADERS,
    )
    assert resp3.status_code == 400
    assert resp3.json()["detail"]["code"] == "MANIFEST_TAMPERED"
    assert controller.spec_for("local-video").command == before


def test_f05_rejects_invalid_manifest_version_and_preserves_arg_allowlist(tmp_path):
    _, client, _, tree, _ = _setup_controller(tmp_path)

    bad_ver_manifest = copy.deepcopy(_h3_manifest_dict())
    bad_ver_manifest["manifest_version"] = "9.9.9"
    bad_ver_profile = _h3_profile_dict(tree)
    bad_ver_profile["manifest_version"] = "9.9.9"

    resp = client.put(
        "/engines/local-video",
        json={"manifest": bad_ver_manifest, "profile": bad_ver_profile},
        headers=AUTH_HEADERS,
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "MANIFEST_NOT_TRUSTED"

    # 既有 extra_args 白名單維持有效（拒絕含空白或路徑字元的額外參數）
    bad_args_profile = _h3_profile_dict(tree)
    bad_args_profile["runtime"]["extra_args"] = ["--flag", "C:\\unsafe\\path"]
    resp_args = client.put(
        "/engines/local-video",
        json={"manifest": _h3_manifest_dict(), "profile": bad_args_profile},
        headers=AUTH_HEADERS,
    )
    assert resp_args.status_code == 400
    assert resp_args.json()["detail"]["code"] == "INVALID_PAYLOAD"
