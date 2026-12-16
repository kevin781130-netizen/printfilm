"""Security Knife 01 獨立複審缺陷（D-01～D-04、R-01）與 F-05 的回歸測試。

全部在 tmp_path 內執行：不啟動任何外部程式（subprocess.Popen 一律 mock）、不連資料庫、
不讀寫真實模型或驗收證據。Windows 的 Junction 以 _winapi.CreateJunction 實際建立；
無法建立時以 pytest.skip 標記（報告中記為 NOT RUN，不視為通過）。
"""
from __future__ import annotations

import json
import os
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.services.engine_controller import (
    LocalEngineController,
    create_engine_controller_app,
    load_log_roots_from_file,
    load_specs_from_file,
)
from app.services.engine_controller_management import check_extra_args
from app.services.engines.paths import (
    AllowedRoots,
    PathAccessError,
    _open_windows_log,
    open_safe_log_file,
    resolve_log_file,
    validate_log_roots,
)
from app.services.engines.registry import get_engine_registry
from app.services.engines.service import _match_manifest, _profile_from_command

TOKEN = "remediation-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
H3_KEY = ("minimax-h3-fl2va", "1.0.0")
WINDOWS = os.name == "nt"


# ---------------------------------------------------------------- 共用 Fixture


def _gguf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"GGUF" + b"\x03\x00\x00\x00" + b"\x00" * 64)
    return path


def _safetensors(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = json.dumps({"__metadata__": {}}).encode("utf-8")
    path.write_bytes(struct.pack("<Q", len(header)) + header + b"\x00" * 16)
    return path


def _junction(target: Path, link: Path) -> None:
    """建立真實 NTFS Junction；環境不允許時 skip（NOT RUN）。"""
    if not WINDOWS:
        pytest.skip("NOT RUN：Junction 僅適用 Windows")
    import _winapi

    try:
        _winapi.CreateJunction(str(target), str(link))
    except OSError as exc:  # pragma: no cover - 取決於主機權限
        pytest.skip(f"NOT RUN：無法建立 Junction（{exc}）")


@pytest.fixture()
def uat(tmp_path: Path) -> SimpleNamespace:
    """脫敏後的實機 UAT Controller 設定（結構與旗標與實機相同，根目錄換成佔位資料夾）。

    實機：sd-server 位於 <H3_MODEL_ROOT>\\h3-sd-cpp\\runtime-stage\\sd，LoRA 在 <H3_IMAGE_ROOT>，
    日誌在 <REPO>\\.work\\real-machine\\evidence\\sd_server_video.log（**不在**任何模型目錄內），
    設定檔沒有 browse_roots／log_roots。實機 browse roots 由命令推導為磁碟最上層資料夾；
    tmp_path 位於系統資料夾 Users 之下會被推導規則排除，因此這裡明確傳入等價的兩個根目錄。
    """
    model_root = tmp_path / "H3_MODEL_ROOT"
    image_root = tmp_path / "H3_IMAGE_ROOT"
    repo = tmp_path / "REPO"
    sd_dir = model_root / "h3-sd-cpp" / "runtime-stage" / "sd"
    sd_dir.mkdir(parents=True)
    exe = sd_dir / "sd-server.exe"
    exe.write_bytes(b"MZ" + b"\x00" * 62)
    diffusion = _gguf(model_root / "h3-sglang-q4km" / "minimax_h3_fl2va-Q4_K_M.gguf")
    llm = _gguf(model_root / "h3-sd-cpp" / "text_encoders" / "qwen3vl_32b_minimax_h3-Q4_K_M.gguf")
    vae = _safetensors(model_root / "h3-sd-cpp" / "vae" / "minimax_h3_video_vae_fp16.safetensors")
    audio_vae = _safetensors(model_root / "h3-sd-cpp" / "vae" / "minimax_h3_audio_vae_fp32.safetensors")
    loras = image_root / "ComfyUI" / "models" / "loras"
    loras.mkdir(parents=True)
    interpreter = image_root / "py312" / "python.exe"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_bytes(b"MZ" + b"\x00" * 62)
    evidence = repo / ".work" / "real-machine" / "evidence"
    evidence.mkdir(parents=True)
    legacy_log = evidence / "sd_server_video.log"
    legacy_log.write_text("previous H3 run\n", encoding="utf-8")

    command = [
        str(exe), "--listen-ip", "127.0.0.1", "--listen-port", "8090",
        "--diffusion-model", str(diffusion), "--llm", str(llm), "--vae", str(vae), "--audio-vae", str(audio_vae),
        "--lora-model-dir", str(loras), "--offload-to-cpu", "--flash-attn", "off,diffusion=on",
    ]
    config = {
        "local-video": {
            "allowed_models": ["sd-cpp-local"],
            "command": command,
            "cwd": str(sd_dir),
            "health_url": "http://127.0.0.1:8090/sdcpp/v1/capabilities",
            "log_file": str(legacy_log),
            "manifest": "minimax-h3-fl2va@1.0.0",
            "profile_id": "minimax-h3-fl2va-sd-cpp-controller",
            "profile_revision": 1,
            "shutdown_timeout_sec": 30,
            "startup_timeout_sec": 600,
        }
    }
    config_path = tmp_path / "engine_controller_config.json"
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return SimpleNamespace(
        tmp=tmp_path, model_root=model_root, image_root=image_root, sd_dir=sd_dir, exe=exe, loras=loras,
        interpreter=interpreter, legacy_log=legacy_log, config_path=config_path, command=command,
        browse_roots=[str(model_root), str(image_root)],
    )


def _controller(uat: SimpleNamespace, **kwargs) -> tuple[LocalEngineController, TestClient]:
    controller = LocalEngineController(
        load_specs_from_file(uat.config_path),
        auth_token=TOKEN,
        config_path=kwargs.pop("config_path", uat.config_path),
        browse_roots=kwargs.pop("browse_roots", uat.browse_roots),
        **kwargs,
    )
    return controller, TestClient(create_engine_controller_app(controller))


def _imported_profile(controller: LocalEngineController) -> dict:
    """與管理端「從 Controller 匯入」相同的資料流（service._profile_from_command，保留原 log_file）。"""
    spec = controller.spec_for("local-video").describe()
    manifest = _match_manifest(get_engine_registry().manifests(), "local-video", spec["command"])
    assert manifest is not None and (manifest.manifest_id, manifest.manifest_version) == H3_KEY
    return {**_profile_from_command(manifest, spec["command"], spec), "id": "imported-h3", "name": "imported-h3"}


def _with(profile: dict, **runtime) -> dict:
    data = json.loads(json.dumps(profile))
    data["runtime"].update(runtime)
    return data


def _fake_popen_exiting(write: bytes = b""):
    """mock Popen：把資料寫進 Controller 傳入的日誌控制代碼，然後回報程序已結束（不啟動任何程式）。"""
    calls: list[dict] = []

    def _factory(argv, **kwargs):
        calls.append({"argv": list(argv), **kwargs})
        if write and kwargs.get("stdout") is not None:
            kwargs["stdout"].write(write)
            kwargs["stdout"].flush()
        return SimpleNamespace(poll=lambda: 1, pid=0)

    return _factory, calls


async def _load(controller: LocalEngineController):
    return await controller._do_load(
        engine="local-video", model_id="sd-cpp-local", device_id="gpu:0", operation_id="op", request_id="req",
    )


# ---------------------------------------------------------------- D-01：匯入的 H3 Profile 可套用


def test_d01_imported_h3_profile_validate_put_apply_keeps_original_log(uat):
    controller, client = _controller(uat)
    assert controller.log_roots_mode == "unset" and controller.log_roots.roots == ()
    profile = _imported_profile(controller)
    assert profile["runtime"]["log_file"] == str(uat.legacy_log)

    checks = client.post("/fs/validate", json={"profile": profile}, headers=AUTH).json()["components"]
    assert checks["log_file"]["status"] == "OK", checks["log_file"]
    assert checks["executable"]["status"] == "OK" and checks["working_dir"]["status"] == "OK"

    resp = client.put("/engines/local-video", json={"profile": profile}, headers=AUTH)
    assert resp.status_code == 200, resp.text
    applied = controller.spec_for("local-video")
    assert applied.log_file == str(uat.legacy_log.resolve())
    assert applied.cwd == str(uat.sd_dir)
    persisted = json.loads(uat.config_path.read_text(encoding="utf-8"))["local-video"]
    assert persisted["log_file"] == str(uat.legacy_log.resolve())
    assert uat.legacy_log.read_text(encoding="utf-8") == "previous H3 run\n"


@pytest.mark.asyncio
async def test_d01_applied_h3_profile_loads_and_appends_to_original_log(uat):
    controller, client = _controller(uat)
    assert client.put("/engines/local-video", json={"profile": _imported_profile(controller)}, headers=AUTH).status_code == 200
    factory, calls = _fake_popen_exiting(b"new H3 run\n")
    # 本測試驗證「套用後的 Profile 能啟動並沿用原日誌」，與主機連接埠保留範圍無關（該預檢另有專屬測試）
    with patch("app.services.engine_controller.subprocess.Popen", side_effect=factory), \
            patch("app.services.engine_controller.check_listen_port_bindable", return_value=None):
        code, body = await _load(controller)
    assert code == 500 and body["error"].startswith("ENGINE_EXITED_EARLY"), body  # mock 程序立即結束
    # KNIFE-10 P0-3：load 前基線捕獲經 query_nvidia_smi→subprocess.run→Popen，
    # 屬量測查詢非引擎啟動；排除後引擎啟動本身仍嚴格斷言恰好一次。
    engine_calls = [c for c in calls if not any("nvidia-smi" in str(a).lower() for a in c["argv"])]
    assert len(engine_calls) == 1 and engine_calls[0]["argv"][0] == str(uat.exe.resolve())
    assert uat.legacy_log.read_text(encoding="utf-8") == "previous H3 run\nnew H3 run\n"  # 附加，不截斷


def test_d01_legacy_trust_is_exact_file_not_whole_folder(uat):
    controller, client = _controller(uat)
    profile = _imported_profile(controller)
    sibling = uat.legacy_log.with_name("other.log")
    resp = client.put("/engines/local-video", json={"profile": _with(profile, log_file=str(sibling))}, headers=AUTH)
    assert resp.status_code == 400 and resp.json()["detail"]["reason"] == "NO_ALLOWED_ROOTS"


def test_d01_explicit_log_root_allows_new_log_and_never_uses_model_roots(uat):
    logs = uat.tmp / "LOG_ROOT"
    logs.mkdir()
    controller, client = _controller(uat, log_roots=[str(logs)])
    profile = _imported_profile(controller)
    ok = client.put("/engines/local-video", json={"profile": _with(profile, log_file=str(logs / "h3.log"))}, headers=AUTH)
    assert ok.status_code == 200, ok.text
    in_models = client.put(
        "/engines/local-video", json={"profile": _with(profile, log_file=str(uat.sd_dir / "server.log"))}, headers=AUTH,
    )
    assert in_models.status_code == 400 and in_models.json()["detail"]["reason"] == "PATH_OUTSIDE_ROOTS"


# ---------------------------------------------------------------- D-02：日誌目標檔案類型


@pytest.fixture()
def log_env(tmp_path: Path) -> SimpleNamespace:
    logs = tmp_path / "logs"
    logs.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    return SimpleNamespace(tmp=tmp_path, logs=logs, outside=outside, roots=AllowedRoots((logs.resolve(),)))


@pytest.mark.parametrize(
    ("name", "setup", "expected"),
    [
        ("model.gguf", lambda d: _gguf(d / "model.gguf"), "LOG_EXTENSION_NOT_ALLOWED"),
        ("sd-server.exe", lambda d: (d / "sd-server.exe").write_bytes(b"MZ"), "LOG_EXTENSION_NOT_ALLOWED"),
        ("engine_controller_config.json", lambda d: (d / "engine_controller_config.json").write_text("{}"), "LOG_EXTENSION_NOT_ALLOWED"),
        ("settings.yaml", lambda d: None, "LOG_EXTENSION_NOT_ALLOWED"),
        ("hook.py", lambda d: None, "LOG_EXTENSION_NOT_ALLOWED"),
        ("engine.dat", lambda d: None, "LOG_EXTENSION_NOT_ALLOWED"),
        ("model.gguf:hidden", lambda d: _gguf(d / "model.gguf"), "ADS_NOT_ALLOWED"),
        ("engine.log:hidden", lambda d: None, "ADS_NOT_ALLOWED"),
        ("engine.log::$DATA", lambda d: None, "ADS_NOT_ALLOWED"),
        ("disguised.log", lambda d: _gguf(d / "disguised.log"), "LOG_TARGET_FORBIDDEN"),
        ("pe.log", lambda d: (d / "pe.log").write_bytes(b"MZ\x90\x00"), "LOG_TARGET_FORBIDDEN"),
        ("folder.log", lambda d: (d / "folder.log").mkdir(), "KIND_MISMATCH"),
    ],
)
def test_d02_rejects_non_log_targets(log_env, name, setup, expected):
    setup(log_env.logs)
    with pytest.raises(PathAccessError) as exc:
        resolve_log_file(log_env.roots, str(log_env.logs / name))
    assert exc.value.code == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("relative\\engine.log", "PATH_NOT_ABSOLUTE"),
        ("engine.log", "PATH_NOT_ABSOLUTE"),
        ("{logs}\\..\\outside\\engine.log", "PATH_TRAVERSAL"),
        ("{logs}\\", "KIND_MISMATCH"),
        ("\\\\attacker-host\\share\\engine.log", "PATH_OUTSIDE_ROOTS"),
        ("\\\\?\\UNC\\attacker-host\\share\\engine.log", "PATH_INVALID"),  # 「?」為非法字元，先於 ADS 檢查
        ("{logs}\\CON.log", "PATH_INVALID"),
        ("{outside}\\engine.log", "PATH_OUTSIDE_ROOTS"),
    ],
)
def test_d02_rejects_path_forms(log_env, raw, expected):
    path = raw.format(logs=log_env.logs, outside=log_env.outside)
    with pytest.raises(PathAccessError) as exc:
        resolve_log_file(log_env.roots, path)
    assert exc.value.code == expected


_ATTACKER = "attacker-host"


@pytest.fixture()
def no_network_fs(monkeypatch):
    """記錄所有檔案系統呼叫；任何一次碰到攻擊者 UNC 主機都代表 Controller 會主動發起 SMB 連線。"""
    hits: list[str] = []

    def _wrap(original):
        def _inner(path, *args, **kwargs):
            if _ATTACKER in os.fspath(path) if isinstance(path, (str, os.PathLike)) else False:
                hits.append(f"{original.__name__}({path})")
                raise FileNotFoundError(path)
            return original(path, *args, **kwargs)
        return _inner

    for name in ("stat", "lstat", "scandir"):
        monkeypatch.setattr(os, name, _wrap(getattr(os, name)))
    monkeypatch.setattr(os.path, "realpath", _wrap(os.path.realpath))
    return hits


@pytest.mark.parametrize("unc", ["\\\\attacker-host\\share\\x", "//attacker-host/share/x", "\\/attacker-host\\share\\x"])
def test_d02_unc_paths_are_refused_before_any_filesystem_access(uat, no_network_fs, unc):
    controller, client = _controller(uat)
    profile = _imported_profile(controller)
    variants = {
        "log_file": _with(profile, log_file=unc + ".log"),
        "executable": _with(profile, executable=unc + "\\sd-server.exe"),
        "working_dir": _with(profile, working_dir=unc),
        "component": {**profile, "component_paths": {**profile["component_paths"], "llm": unc + ".gguf"}},
    }
    for field, body in variants.items():
        checks = client.post("/fs/validate", json={"profile": body}, headers=AUTH).json()["components"]
        key = "llm" if field == "component" else field
        assert checks[key]["status"] in {"PATH_OUTSIDE_ROOTS", "DEPENDS_ON_EXECUTABLE"}, (field, checks[key])
        assert client.put("/engines/local-video", json={"profile": body}, headers=AUTH).status_code == 400, field
    assert client.get("/fs/list", params={"path": unc}, headers=AUTH).status_code in {400, 403}
    assert no_network_fs == [], no_network_fs


def test_d02_rejects_protected_paths_even_with_log_extension(log_env):
    protected = log_env.logs / "protected.log"
    with pytest.raises(PathAccessError) as exc:
        resolve_log_file(log_env.roots, str(protected), forbidden_paths=[protected])
    assert exc.value.code == "LOG_TARGET_FORBIDDEN"


def test_d02_accepts_plain_text_log(log_env):
    (log_env.logs / "existing.log").write_text("text\n", encoding="utf-8")
    assert resolve_log_file(log_env.roots, str(log_env.logs / "existing.log")).name == "existing.log"
    assert resolve_log_file(log_env.roots, str(log_env.logs / "new.txt")).name == "new.txt"


def test_d02_rejects_symlink_escape(log_env):
    link = log_env.logs / "link.log"
    try:
        link.symlink_to(log_env.outside / "target.log")
    except OSError:
        pytest.skip("NOT RUN：此主機沒有建立符號連結的權限（需開發者模式或系統管理員）")
    with pytest.raises(PathAccessError) as exc:
        resolve_log_file(log_env.roots, str(link))
    assert exc.value.code == "REPARSE_POINT_NOT_ALLOWED"


def test_d02_rejects_junction_and_reparse_point_escape(log_env):
    _junction(log_env.outside, log_env.logs / "j")
    # 1. 父目錄是 Junction（指向允許目錄之外）
    with pytest.raises(PathAccessError) as exc:
        resolve_log_file(log_env.roots, str(log_env.logs / "j" / "engine.log"))
    assert exc.value.code == "REPARSE_POINT_NOT_ALLOWED"
    # 2. 目標本身是 Reparse Point（名稱偽裝成 .log 的 Junction）
    _junction(log_env.outside, log_env.logs / "fake.log")
    with pytest.raises(PathAccessError) as exc:
        resolve_log_file(log_env.roots, str(log_env.logs / "fake.log"))
    assert exc.value.code in {"REPARSE_POINT_NOT_ALLOWED", "KIND_MISMATCH"}
    assert list(log_env.outside.iterdir()) == []


def test_d02_log_root_itself_cannot_be_a_junction(log_env):
    _junction(log_env.outside, log_env.tmp / "root_link")
    with pytest.raises(ValueError, match="Junction"):
        validate_log_roots([str(log_env.tmp / "root_link")])


def test_d02_put_rejects_model_executable_and_config_targets(uat):
    controller, client = _controller(uat, log_roots=[str(uat.sd_dir)])
    profile = _imported_profile(controller)
    for target in (uat.exe, uat.model_root / "h3-sglang-q4km" / "minimax_h3_fl2va-Q4_K_M.gguf", uat.config_path):
        resp = client.put("/engines/local-video", json={"profile": _with(profile, log_file=str(target))}, headers=AUTH)
        assert resp.status_code == 400, target
        assert resp.json()["detail"]["reason"] in {"LOG_EXTENSION_NOT_ALLOWED", "PATH_OUTSIDE_ROOTS"}
    assert uat.exe.read_bytes().startswith(b"MZ")


# ---------------------------------------------------------------- D-03：啟動時重新驗證（TOCTOU）


def test_d03_safe_open_writes_inside_root(log_env):
    with open_safe_log_file(log_env.roots, str(log_env.logs / "run.log")) as handle:
        handle.write(b"ok\n")
    assert (log_env.logs / "run.log").read_bytes() == b"ok\n"


@pytest.mark.skipif(not WINDOWS, reason="NOT RUN：Windows 專用 Handle 驗證")
def test_d03_parent_swapped_to_junction_after_validation_is_refused_before_create(log_env):
    sub = log_env.logs / "sub"
    sub.mkdir()
    target = resolve_log_file(log_env.roots, str(sub / "run.log"))  # 驗證時合法
    sub.rename(log_env.logs / "sub_old")
    _junction(log_env.outside, sub)  # 驗證之後才把父目錄換成 Junction
    with pytest.raises(PathAccessError) as exc:
        _open_windows_log(target, log_env.roots, None)
    assert exc.value.code == "REPARSE_POINT_NOT_ALLOWED"
    assert list(log_env.outside.iterdir()) == []  # 拒絕發生在建立檔案之前


@pytest.mark.skipif(not WINDOWS, reason="NOT RUN：Windows 專用 Handle 驗證")
def test_d03_ancestor_swapped_to_junction_after_validation_is_refused_before_create(log_env):
    (log_env.logs / "a" / "b").mkdir(parents=True)
    (log_env.outside / "b").mkdir()
    target = resolve_log_file(log_env.roots, str(log_env.logs / "a" / "b" / "run.log"))
    (log_env.logs / "a").rename(log_env.logs / "a_old")
    _junction(log_env.outside, log_env.logs / "a")  # 祖先目錄被換掉，父目錄本身是一般資料夾
    with pytest.raises(PathAccessError) as exc:
        _open_windows_log(target, log_env.roots, None)
    assert exc.value.code in {"LOG_TOCTOU_MISMATCH", "PATH_OUTSIDE_ROOTS"}
    assert list((log_env.outside / "b").iterdir()) == []


@pytest.mark.asyncio
async def test_d03_do_load_revalidates_and_refuses_swapped_log_dir(uat):
    logs = uat.tmp / "LOG_ROOT"
    (logs / "h3").mkdir(parents=True)
    outside = uat.tmp / "OUTSIDE"
    outside.mkdir()
    controller, client = _controller(uat, log_roots=[str(logs)])
    profile = _with(_imported_profile(controller), log_file=str(logs / "h3" / "run.log"))
    assert client.put("/engines/local-video", json={"profile": profile}, headers=AUTH).status_code == 200
    (logs / "h3").rename(logs / "h3_old")
    _junction(outside, logs / "h3")  # PUT 驗證通過後才替換
    factory, calls = _fake_popen_exiting(b"should never be written\n")
    with patch("app.services.engine_controller.subprocess.Popen", side_effect=factory):
        code, body = await _load(controller)
    assert code == 500 and body["error"].startswith("INVALID_LOG_FILE_PATH"), body
    assert calls == []
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(not WINDOWS, reason="NOT RUN：Windows 專用 Handle 驗證")
def test_d03_rejects_hardlinked_log(log_env):
    real = log_env.outside / "real.log"
    real.write_text("x", encoding="utf-8")
    try:
        os.link(real, log_env.logs / "linked.log")
    except OSError:
        pytest.skip("NOT RUN：無法建立硬連結")
    with pytest.raises(PathAccessError) as exc:
        open_safe_log_file(log_env.roots, str(log_env.logs / "linked.log"))
    assert exc.value.code == "HARDLINK_NOT_ALLOWED"
    assert real.read_text(encoding="utf-8") == "x"


# ---------------------------------------------------------------- D-04：空／未設定 log_roots 一律 fail closed


def test_d04_log_roots_modes(tmp_path):
    good = tmp_path / "logs"
    good.mkdir()
    assert validate_log_roots(None)[0] == "unset" and validate_log_roots(None)[1].roots == ()
    assert validate_log_roots([])[0] == "disabled" and validate_log_roots([])[1].roots == ()
    mode, roots = validate_log_roots([str(good)])
    assert mode == "configured" and roots.roots == (good.resolve(),)
    for bad in (["relative\\logs"], [str(good / ".." / "logs")], ["C:\\Windows\\Temp"], [str(good / "f.txt")], "not-a-list", [1]):
        if bad == [str(good / "f.txt")]:
            (good / "f.txt").write_text("x")
        with pytest.raises(ValueError):
            validate_log_roots(bad)  # type: ignore[arg-type]


def test_d04_config_file_log_roots_semantics(tmp_path):
    cfg = tmp_path / "c.json"
    for content, expected in (({}, None), ({"log_roots": None}, None), ({"log_roots": []}, []), ({"log_roots": ["X:\\L"]}, ["X:\\L"])):
        cfg.write_text(json.dumps(content), encoding="utf-8")
        assert load_log_roots_from_file(cfg) == expected
    cfg.write_text(json.dumps({"log_roots": "X:\\L"}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_log_roots_from_file(cfg)


def _cli():
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import local_engine_controller as cli  # noqa: PLC0415

    return cli


def _cli_controller(uat, extra_args: list[str], config_patch: dict | None = None) -> LocalEngineController:
    if config_patch is not None:
        data = json.loads(uat.config_path.read_text(encoding="utf-8"))
        data.update(config_patch)
        uat.config_path.write_text(json.dumps(data), encoding="utf-8")
    cli = _cli()
    args = cli.build_parser().parse_args(["--config", str(uat.config_path), "--token", TOKEN, "--read-only-config",
                                          *[a for r in uat.browse_roots for a in ("--browse-root", r)], *extra_args])
    return cli.build_controller(args, uat.tmp / "model-library")


def test_d04_cli_missing_and_empty_log_roots_never_fall_back_to_browse_roots(uat):
    missing = _cli_controller(uat, [])
    assert missing.log_roots_mode == "unset" and missing.log_roots.roots == ()
    assert missing.trusted_legacy_log_for("local-video") == uat.legacy_log.resolve()  # 既有 H3 日誌仍可用
    empty = _cli_controller(uat, [], {"log_roots": []})
    assert empty.log_roots_mode == "disabled" and empty.log_roots.roots == ()
    assert empty.trusted_legacy_log_for("local-video") is None
    for controller in (missing, empty):
        assert not set(controller.log_roots.roots) & set(controller.browse_roots.roots)


def test_d04_cli_explicit_and_invalid_log_roots(uat):
    logs = uat.tmp / "LOG_ROOT"
    logs.mkdir()
    explicit = _cli_controller(uat, ["--log-root", str(logs)])
    assert explicit.log_roots_mode == "configured" and explicit.log_roots.roots == (logs.resolve(),)
    with pytest.raises(ValueError):
        _cli_controller(uat, ["--log-root", "relative\\logs"])
    with pytest.raises(ValueError):
        _cli_controller(uat, [], {"log_roots": "not-a-list"})


def test_d04_cli_and_api_reject_the_same_unrooted_log(uat):
    cli_controller = _cli_controller(uat, [])
    api_controller, _ = _controller(uat, config_path=None)
    target = str(uat.sd_dir / "new.log")
    for controller in (cli_controller, api_controller):
        client = TestClient(create_engine_controller_app(controller))
        resp = client.put("/engines/local-video",
                          json={"profile": _with(_imported_profile(controller), log_file=target)}, headers=AUTH)
        assert resp.status_code == 400 and resp.json()["detail"]["reason"] == "NO_ALLOWED_ROOTS"


# ---------------------------------------------------------------- R-01：執行檔、工作目錄與參數的信任邊界


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda u, p: _with(p, executable=str(u.interpreter)), "EXECUTABLE_FORBIDDEN"),
        (lambda u, p: _with(p, executable=str(_copy_exe(u, "other-server.exe"))), "EXECUTABLE_NOT_ALLOWED"),
        (lambda u, p: _with(p, executable=str(u.tmp / "OUTSIDE_ROOT" / "sd-server.exe")), "PATH_VALIDATION_FAILED"),
        (lambda u, p: _with(p, working_dir=str(u.loras)), "WORKING_DIR_NOT_TRUSTED"),
        (lambda u, p: _with(p, extra_args=["--diffusion-model", "other.gguf"]), "EXTRA_ARG_NOT_ALLOWED"),
        (lambda u, p: _with(p, extra_args=["--threads", "8"]), "EXTRA_ARG_NOT_ALLOWED"),
    ],
)
def test_r01_untrusted_executable_cwd_and_args_are_refused_without_spawning(uat, mutate, expected):
    (uat.tmp / "OUTSIDE_ROOT").mkdir(exist_ok=True)
    (uat.tmp / "OUTSIDE_ROOT" / "sd-server.exe").write_bytes(b"MZ")
    controller, client = _controller(uat)
    before = controller.spec_for("local-video").describe()
    with patch("app.services.engine_controller.subprocess.Popen") as popen:
        resp = client.put("/engines/local-video", json={"profile": mutate(uat, _imported_profile(controller))}, headers=AUTH)
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"]["code"] == expected
    popen.assert_not_called()
    assert controller.spec_for("local-video").describe() == before  # 設定未被改寫


def _copy_exe(uat, name: str) -> Path:
    path = uat.sd_dir / name
    path.write_bytes(b"MZ")
    return path


def test_r01_extra_args_follow_trusted_flag_allowlist():
    allowed = frozenset({"--threads", "--verbose"})
    assert check_extra_args(["--threads", "8"], allowed)["status"] == "OK"
    assert check_extra_args(["--threads=8", "--verbose"], allowed)["status"] == "OK"
    assert check_extra_args(["--threads", "1.5"], allowed)["status"] == "OK"
    for tokens in (["--threads", "evil.gguf"], ["--threads", "E:model.gguf"], ["--model", "x"], ["--threads=C:x"]):
        assert check_extra_args(tokens, allowed)["status"] == "EXTRA_ARG_NOT_ALLOWED", tokens


@pytest.mark.parametrize("value", ["--lora-model-dir", "E:other.gguf", "payload.dll", "../x.gguf"])
def test_r01_free_text_option_cannot_smuggle_flags_or_paths(uat, value):
    controller, client = _controller(uat)
    profile = _imported_profile(controller)
    profile["options"] = {**profile.get("options", {}), "max_vram": value}
    with patch("app.services.engine_controller.subprocess.Popen") as popen:
        resp = client.put("/engines/local-video", json={"profile": profile}, headers=AUTH)
    assert resp.status_code == 400 and resp.json()["detail"]["code"] == "OPTION_VALUE_NOT_ALLOWED", resp.text
    popen.assert_not_called()


def test_r01_numeric_free_text_option_still_accepted(uat):
    controller, client = _controller(uat)
    profile = _imported_profile(controller)
    profile["options"] = {**profile.get("options", {}), "max_vram": "24"}
    resp = client.put("/engines/local-video", json={"profile": profile}, headers=AUTH)
    assert resp.status_code == 200, resp.text
    command = list(controller.spec_for("local-video").command)
    assert command[command.index("--max-vram") + 1] == "24"


def test_r01_runtime_without_driver_has_no_trusted_executable(uat):
    """2026-12 起 ComfyUI 有 Driver，但仍不能由請求指定直譯器：Controller 沒有本機 trusted_runtimes.comfyui 時，
    任何 python 執行檔都被拒絕（TRUSTED_RUNTIME_NOT_CONFIGURED），PUT 也不會產生啟動規格。"""
    controller, client = _controller(uat)
    registry = get_engine_registry()
    comfy = next(m for m in registry.manifests() if m.runtime.kind == "comfyui")
    profile = {"id": "comfy", "name": "comfy", "manifest_id": comfy.manifest_id, "manifest_version": comfy.manifest_version,
               "runtime": {"executable": str(uat.interpreter)}}
    checks = client.post("/fs/validate", json={"profile": profile}, headers=AUTH).json()["components"]
    assert checks["executable"]["status"] == "TRUSTED_RUNTIME_NOT_CONFIGURED"
    from app.services.engines.profile import engine_slot_for
    slot = engine_slot_for(comfy)
    wrong = client.put("/engines/localai-image", json={"profile": profile}, headers=AUTH)
    assert wrong.status_code == 400 and wrong.json()["detail"]["code"] == "SLOT_MISMATCH"
    resp = client.put(f"/engines/{slot}", json={"profile": profile}, headers=AUTH)
    assert resp.status_code == 400 and resp.json()["detail"]["code"] == "TRUSTED_RUNTIME_NOT_CONFIGURED"
    assert controller.spec_for(slot) is None or str(uat.interpreter) not in controller.spec_for(slot).command


def test_r01_trusted_legacy_h3_launch_is_unchanged(uat):
    controller, client = _controller(uat)
    original = list(controller.spec_for("local-video").command)
    resp = client.put("/engines/local-video", json={"profile": _imported_profile(controller)}, headers=AUTH)
    assert resp.status_code == 200, resp.text
    rebuilt = list(controller.spec_for("local-video").command)
    assert rebuilt[0] == str(uat.exe.resolve())
    assert rebuilt[1:] == original[1:]


# ---------------------------------------------------------------- F-05：受信任 Manifest 不回退


@pytest.mark.parametrize(
    ("payload_patch", "expected"),
    [
        ({"profile": {"manifest_id": "not-registered"}}, "MANIFEST_NOT_TRUSTED"),
        ({"profile": {"manifest_version": "9.9.9"}}, "MANIFEST_NOT_TRUSTED"),
        ({"manifest": {"runtime": {"command_template": ["cmd.exe", "/c", "calc"]}}}, "MANIFEST_TAMPERED"),
        ({"manifest": {"components": "binding"}}, "MANIFEST_TAMPERED"),
        ({"manifest": {"runtime": {"kind": "openai-compatible-server"}}}, "MANIFEST_TAMPERED"),
    ],
)
def test_f05_trusted_manifest_still_enforced(uat, payload_patch, expected):
    controller, client = _controller(uat)
    profile = _imported_profile(controller)
    manifest = get_engine_registry().manifest(*H3_KEY).public_dict()
    if "profile" in payload_patch:
        profile = {**profile, **payload_patch["profile"]}
    if "manifest" in payload_patch:
        change = payload_patch["manifest"]
        if change.get("components") == "binding":
            manifest["components"][0]["binding"] = "--model"
        else:
            manifest["runtime"] = {**manifest["runtime"], **change["runtime"]}
    with patch("app.services.engine_controller.subprocess.Popen") as popen:
        resp = client.put("/engines/local-video", json={"manifest": manifest, "profile": profile}, headers=AUTH)
    assert resp.status_code == 400 and resp.json()["detail"]["code"] == expected, resp.text
    popen.assert_not_called()


def test_f05_registered_manifest_accepted_with_or_without_copy(uat):
    controller, client = _controller(uat)
    profile = _imported_profile(controller)
    manifest = get_engine_registry().manifest(*H3_KEY).public_dict()
    assert client.put("/engines/local-video", json={"profile": profile}, headers=AUTH).status_code == 200
    assert client.put("/engines/local-video", json={"manifest": manifest, "profile": profile}, headers=AUTH).status_code == 200
