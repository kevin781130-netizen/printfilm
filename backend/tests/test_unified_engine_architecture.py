"""統一 AI 引擎架構：Manifest、Registry、Runtime Driver、Adapter、路徑存取、Controller 管理端點。

不需要 GPU、真實模型或 PostgreSQL；真實 H3 推論由實機驗收另行記錄。
"""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services.engines.adapters import MiniMaxH3Adapter, SdCppVideoEngineAdapter
from app.services.engines.manifest import EngineManifest, load_manifests, parse_manifest
from app.services.engines.paths import AllowedRoots, PathAccessError, check_component, list_directory, sniff_format
from app.services.engines.profile import EngineProfile, engine_slot_for, required_component_issues
from app.services.engines.registry import EngineRegistry, get_engine_registry
from app.services.engines.runtimes import RuntimeConfigError, SdCppServerRuntime
from app.services.engines.service import _match_manifest, _profile_from_command

H3_KEY = ("minimax-h3-fl2va", "1.0.0")


def _h3() -> EngineManifest:
    return get_engine_registry().manifest(*H3_KEY)


def _write_gguf(path: Path) -> Path:
    path.write_bytes(b"GGUF" + b"\x03\x00\x00\x00" + b"\x00" * 64)
    return path


def _write_safetensors(path: Path) -> Path:
    header = json.dumps({"__metadata__": {}}).encode()
    path.write_bytes(struct.pack("<Q", len(header)) + header + b"\x00" * 16)
    return path


def _h3_tree(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "models"
    (root / "loras").mkdir(parents=True)
    exe = root / "sd-server.exe"
    exe.write_bytes(b"MZ")
    return {
        "root": root, "exe": exe,
        "diffusion_model": _write_gguf(root / "h3.gguf"),
        "llm": _write_gguf(root / "te.gguf"),
        "video_vae": _write_safetensors(root / "vvae.safetensors"),
        "audio_vae": _write_safetensors(root / "avae.safetensors"),
        "lora_dir": root / "loras",
    }


def _h3_profile(tree: dict[str, Path], **overrides) -> EngineProfile:
    data = {
        "id": "h3-test", "name": "H3 測試", "manifest_id": H3_KEY[0], "manifest_version": H3_KEY[1],
        "component_paths": {k: str(tree[k]) for k in ("diffusion_model", "llm", "video_vae", "audio_vae", "lora_dir")},
        "options": {"offload_to_cpu": True, "flash_attn": "off,diffusion=on"},
        "runtime": {"executable": str(tree["exe"]), "port": 8090},
    }
    data.update(overrides)
    return EngineProfile.model_validate(data)


# ---------------------------------------------------------------- Manifest / Registry

def test_builtin_manifests_load_and_h3_is_compatible():
    manifests, issues = load_manifests([])
    keys = {m.key for m in manifests}
    assert "minimax-h3-fl2va@1.0.0" in keys and "minimax-h3-image-comfyui@1.0.0" in keys
    assert issues == []
    registry = get_engine_registry()
    compat = registry.compatibility(_h3())
    assert compat == {"compatible": True, "problems": [], "adapter_id": "minimax-h3.sdcpp.v1",
                      "runtime_kind": "sdcpp-server", "engine_slot": "local-video"}


def test_image_manifest_is_runnable_only_after_comfyui_driver_and_adapter_exist():
    """2026-12：ComfyUI Runtime Driver 與 comfyui.image.v1 Adapter 已實作，H3 Image Manifest 才變為相容；
    未實作的 Runtime（例如 sglang）仍必須明確回報 RUNTIME_DRIVER_REQUIRED／ADAPTER_REQUIRED，不能假裝可執行。"""
    registry = get_engine_registry()
    compat = registry.compatibility(registry.manifest("minimax-h3-image-comfyui"))
    assert compat["compatible"] is True and compat["engine_slot"] == "local-comfyui-image"
    data = registry.manifest("minimax-h3-image-comfyui").public_dict()
    data.update(manifest_id="virtual-sglang-image", adapter_id="sglang.image.v1", test_only=True)
    data["runtime"] = {**data["runtime"], "kind": "sglang"}
    compat = registry.compatibility(parse_manifest(data))
    codes = {p["code"] for p in compat["problems"]}
    assert compat["compatible"] is False
    assert {"ADAPTER_REQUIRED", "RUNTIME_DRIVER_REQUIRED"} <= codes




def test_comfyui_manifests_use_dedicated_image_and_video_slots():
    from app.services.engine_channels import LOCAL_COMFYUI_IMAGE_CHANNEL_ID, LOCAL_COMFYUI_VIDEO_CHANNEL_ID

    image_manifest = get_engine_registry().manifest("minimax-h3-image-comfyui")
    assert engine_slot_for(image_manifest) == LOCAL_COMFYUI_IMAGE_CHANNEL_ID
    video_manifest = image_manifest.model_copy(update={"capability": "video"})
    assert engine_slot_for(video_manifest) == LOCAL_COMFYUI_VIDEO_CHANNEL_ID


@pytest.mark.asyncio
async def test_comfyui_channel_is_created_off_and_preserves_manual_enable():
    from app.services.engine_channels import LOCAL_COMFYUI_IMAGE_CHANNEL_ID
    from app.services.engines.service import upsert_local_channel

    class FakeDb:
        def __init__(self):
            self.rows = {}

        async def get(self, model, key):
            return self.rows.get(key)

        def add(self, row):
            self.rows[row.id] = row

        async def flush(self):
            return None

    db = FakeDb()
    manifest = get_engine_registry().manifest("minimax-h3-image-comfyui", "1.0.0")
    profile = EngineProfile(
        id="comfy-h3-off", name="ComfyUI H3", manifest_id=manifest.manifest_id,
        manifest_version=manifest.manifest_version,
    )
    await upsert_local_channel(
        db, LOCAL_COMFYUI_IMAGE_CHANNEL_ID, manifest, profile,
        "http://127.0.0.1:8188", "comfyui", manifest.model_id,
    )
    row = db.rows[LOCAL_COMFYUI_IMAGE_CHANNEL_ID]
    assert row.enabled is False

    row.enabled = True  # operator explicitly enabled it in System Settings
    await upsert_local_channel(
        db, LOCAL_COMFYUI_IMAGE_CHANNEL_ID, manifest, profile,
        "http://127.0.0.1:8188", "comfyui", manifest.model_id,
    )
    assert row.enabled is True


def test_channel_sync_registers_strategy_for_dedicated_comfyui_image_slot(monkeypatch):
    from app.schemas_routing import SystemChannelAdvancedConfig, SystemModelChannel
    from app.services.engine_channels import LOCAL_COMFYUI_IMAGE_CHANNEL_ID
    from app.services.media_models import registry as media_registry
    from app.services.model_routing_config import synchronize_logical_models_with_channels

    monkeypatch.setattr(
        media_registry._DEFAULT_REGISTRY, "_strategies",
        dict(media_registry._DEFAULT_REGISTRY._strategies),
    )
    served = "isolated-comfyui-image-test"
    channel = SystemModelChannel(
        id=LOCAL_COMFYUI_IMAGE_CHANNEL_ID, name="ComfyUI Image",
        base_url="http://127.0.0.1:8188", protocol="comfyui", api_format="comfyui",
        models=[served], enabled=True,
        advanced_config=SystemChannelAdvancedConfig(supported_capabilities=["image"]),
    )
    logical = synchronize_logical_models_with_channels([], [channel])
    assert len(logical) == 1
    assert logical[0].id == f"{LOCAL_COMFYUI_IMAGE_CHANNEL_ID}:{served}"
    assert logical[0].capability == "image" and logical[0].strategy_id == served


@pytest.mark.asyncio
async def test_set_compute_source_refuses_disabled_comfyui_slot(monkeypatch):
    from types import SimpleNamespace
    from app.schemas_routing import DefaultModels
    from app.services import model_settings
    from app.services.engines import service, store
    from app.services.engines.service import EngineServiceError, set_compute_source

    manifest = get_engine_registry().manifest("minimax-h3-image-comfyui", "1.0.0")
    profile = EngineProfile(
        id="comfy-h3-gated", name="ComfyUI H3", manifest_id=manifest.manifest_id,
        manifest_version=manifest.manifest_version,
    )

    class FakeDb:
        async def get(self, model, key):
            return SimpleNamespace(enabled=False)

    async def fake_routing(db):
        return SimpleNamespace(default_models=DefaultModels(image_model="cloud-image"))

    async def fake_selection(db):
        return {"image": {"cloud_model_id": "cloud-image", "source": "cloud", "profile_id": None}}

    async def fake_profile(db, profile_id):
        return profile

    async def should_not_apply(db, profile_id):
        raise AssertionError("disabled ComfyUI profile must be rejected before apply")

    monkeypatch.setattr(model_settings, "get_admin_routing_settings", fake_routing)
    monkeypatch.setattr(store, "get_selection", fake_selection)
    monkeypatch.setattr(store, "get_profile", fake_profile)
    monkeypatch.setattr(service, "apply_profile", should_not_apply)
    with pytest.raises(EngineServiceError) as exc:
        await set_compute_source(FakeDb(), "image", source="local", profile_id=profile.id)
    assert exc.value.code == "COMFYUI_CHANNEL_DISABLED" and exc.value.status_code == 409


def test_manifest_preserves_unknown_fields_and_rejects_duplicates():
    data = _h3().public_dict()
    data["future_field"] = {"keep": 1}
    data["components"][0]["vendor_hint"] = "x"
    manifest = parse_manifest(data)
    dumped = manifest.model_dump(mode="json")
    assert dumped["future_field"] == {"keep": 1}
    assert dumped["components"][0]["vendor_hint"] == "x"
    data["components"].append(dict(data["components"][0]))
    with pytest.raises(ValueError, match="components"):
        parse_manifest(data)


def test_manifest_loader_reports_bad_file_without_crashing(tmp_path):
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "invalid.json").write_text(json.dumps({"manifest_id": "Bad ID"}), encoding="utf-8")
    manifests, issues = load_manifests([tmp_path])
    assert {i.source for i in issues} == {"broken.json", "invalid.json"}
    assert any(m.manifest_id == "minimax-h3-fl2va" for m in manifests)


def test_virtual_h4_manifest_registers_without_touching_h3_adapter():
    """未來模型擴充：只新增 Manifest（沿用通用 sd.cpp 影片 Adapter），H3 Adapter 不需修改。"""
    h4 = _h3().public_dict()
    h4.update(manifest_id="minimax-h4-test", manifest_version="0.1.0", engine_id="minimax-h4", engine_version="h4",
              model_id="minimax-h4-test", model_name="MiniMax H4（測試用虛擬 Manifest）", adapter_id="sdcpp.video.v1",
              test_only=True, generation_defaults={"fps": 30})
    h4["components"] = [
        {"id": "dit", "label": "DiT 主模型", "role": "diffusion_model", "kind": "file", "extensions": [".gguf"],
         "formats": ["gguf"], "binding": "--diffusion-model"},
        {"id": "omni_encoder", "label": "全模態編碼器", "role": "text_encoder", "kind": "file", "extensions": [".gguf"],
         "formats": ["gguf"], "binding": "--llm"},
        {"id": "av_vae", "label": "影音 VAE", "role": "vae", "kind": "file", "required": False, "binding": "--vae"},
    ]
    real = get_engine_registry()
    registry = EngineRegistry()
    for adapter in real.adapters():
        registry.register_adapter(adapter)
    for driver in real.runtimes():
        registry.register_runtime(driver)
    registry.register_manifest(_h3())
    manifest = registry.register_manifest(parse_manifest(h4))
    assert registry.compatibility(manifest)["compatible"] is True
    assert registry.adapter_for(manifest).adapter_id == "sdcpp.video.v1"
    assert registry.adapter_for(_h3()).adapter_id == "minimax-h3.sdcpp.v1"
    assert registry.manifests() == [_h3()]  # 測試 Manifest 預設不出現在正式清單
    assert manifest in registry.manifests(include_test=True)
    profile = EngineProfile(id="h4", name="H4", manifest_id="minimax-h4-test", manifest_version="0.1.0",
                            component_paths={"dit": "E:/m/h4.gguf", "omni_encoder": "E:/m/enc.gguf"},
                            runtime={"executable": "E:/rt/sd-server.exe", "port": 8091})
    command = SdCppServerRuntime().build_command(manifest, profile)
    assert command[:5] == ["E:/rt/sd-server.exe", "--listen-ip", "127.0.0.1", "--listen-port", "8091"]
    assert ["--diffusion-model", "E:/m/h4.gguf", "--llm", "E:/m/enc.gguf"] == command[5:9]
    assert "--vae" not in command  # 選填元件未設定 → 不傳
    params = registry.adapter_for(manifest).prepare_generation_parameters(manifest, {"prompt": "x"})
    assert params["fps"] == 30


# ---------------------------------------------------------------- Runtime / Profile

def test_sdcpp_runtime_builds_h3_command_from_manifest(tmp_path):
    tree = _h3_tree(tmp_path)
    profile = _h3_profile(tree, options={"offload_to_cpu": True, "flash_attn": "off,diffusion=on", "max_vram": ""})
    spec = SdCppServerRuntime().build_launch_spec(_h3(), profile)
    cmd = spec["command"]
    assert cmd[0] == str(tree["exe"])
    for flag, key in (("--diffusion-model", "diffusion_model"), ("--llm", "llm"), ("--vae", "video_vae"),
                      ("--audio-vae", "audio_vae"), ("--lora-model-dir", "lora_dir")):
        assert cmd[cmd.index(flag) + 1] == str(tree[key])
    assert "--offload-to-cpu" in cmd
    assert cmd[cmd.index("--flash-attn") + 1] == "off,diffusion=on"
    assert "--max-vram" not in cmd
    assert spec["health_url"] == "http://127.0.0.1:8090/v1/models"
    assert spec["allowed_models"] == ["sd-cpp-local"]


def test_runtime_rejects_missing_required_and_unsafe_settings(tmp_path):
    tree = _h3_tree(tmp_path)
    profile = _h3_profile(tree, component_paths={"diffusion_model": str(tree["diffusion_model"])})
    with pytest.raises(RuntimeConfigError, match="必要元件"):
        SdCppServerRuntime().build_launch_spec(_h3(), profile)
    assert {i["component"] for i in required_component_issues(_h3(), profile)} == {"llm", "video_vae", "audio_vae"}
    with pytest.raises(ValueError, match="127.0.0.1"):
        _h3_profile(tree, runtime={"executable": "x", "host": "0.0.0.0"})
    with pytest.raises(ValueError, match="額外參數"):
        _h3_profile(tree, runtime={"executable": "x", "extra_args": ["--model", "C:\\evil.gguf"]})
    with pytest.raises(ValueError, match="enum|只能是"):
        SdCppServerRuntime().build_command(_h3(), _h3_profile(tree, options={"flash_attn": "turbo"}))


# 固定的合成路徑（不對應任何真實機器）：只驗證匯入／重建的對應關係，不讀取檔案系統
H3_RUNTIME_ROOT = r"X:\H3_RUNTIME_ROOT"
H3_MODEL_ROOT = r"X:\H3_MODEL_ROOT"
LORA_MODEL_ROOT = r"X:\LORA_MODEL_ROOT\models\loras"


def test_import_existing_controller_command_preserves_h3_paths():
    command = [
        rf"{H3_RUNTIME_ROOT}\sd-server.exe", "--listen-ip", "127.0.0.1", "--listen-port", "8090",
        "--diffusion-model", rf"{H3_MODEL_ROOT}\h3-sglang-q4km\minimax_h3_fl2va-Q4_K_M.gguf",
        "--llm", rf"{H3_MODEL_ROOT}\h3-sd-cpp\text_encoders\qwen3vl_32b_minimax_h3-Q4_K_M.gguf",
        "--vae", rf"{H3_MODEL_ROOT}\h3-sd-cpp\vae\minimax_h3_video_vae_fp16.safetensors",
        "--audio-vae", rf"{H3_MODEL_ROOT}\h3-sd-cpp\vae\minimax_h3_audio_vae_fp32.safetensors",
        "--lora-model-dir", LORA_MODEL_ROOT, "--offload-to-cpu", "--diffusion-fa",
    ]
    manifest = _match_manifest(get_engine_registry().manifests(), "local-video", command)
    assert manifest is not None and manifest.manifest_id == "minimax-h3-fl2va"
    data = _profile_from_command(manifest, command, {"cwd": H3_RUNTIME_ROOT, "log_file": ""})
    assert data["component_paths"]["diffusion_model"].endswith("minimax_h3_fl2va-Q4_K_M.gguf")
    assert data["component_paths"]["lora_dir"].endswith(r"models\loras")
    assert data["options"]["offload_to_cpu"] is True
    assert data["options"]["flash_attn"] == "off,diffusion=on"
    assert data["runtime"]["port"] == 8090 and data["runtime"]["extra_args"] == []
    profile = EngineProfile.model_validate({**data, "id": "imported", "name": "imported"})
    rebuilt = SdCppServerRuntime().build_command(manifest, profile)
    # 舊 --diffusion-fa 轉為等價的 --flash-attn off,diffusion=on，其餘參數一致
    assert [t for t in command if t != "--diffusion-fa"] == [t for t in rebuilt if t not in {"--flash-attn", "off,diffusion=on"}]


def test_adapters_prepare_model_specific_parameters():
    h3 = _h3()
    assert MiniMaxH3Adapter().prepare_generation_parameters(h3, {"prompt": "p", "fps": 16})["fps"] == 24
    assert SdCppVideoEngineAdapter().prepare_generation_parameters(h3, {"prompt": "p"})["fps"] == 24
    assert SdCppVideoEngineAdapter().prepare_generation_parameters(h3, {"prompt": "p", "fps": 12})["fps"] == 12
    # H3 文生影片在負向提示詞為空時會失敗（實機確認）：Manifest 預設值補上空白值，但不覆寫使用者輸入
    for blank in (None, "", "   "):
        params = {"prompt": "p"} if blank is None else {"prompt": "p", "negative_prompt": blank}
        assert MiniMaxH3Adapter().prepare_generation_parameters(h3, params)["negative_prompt"] == h3.generation_defaults["negative_prompt"]
    assert MiniMaxH3Adapter().prepare_generation_parameters(h3, {"prompt": "p", "negative_prompt": "rain"})["negative_prompt"] == "rain"


def test_engine_generation_parameters_uses_active_manifest():
    from app.services.engines import active

    active._ACTIVE.pop("local-video", None)
    assert active.engine_generation_parameters("local-video", {"fps": 16}) == {"fps": 16}
    active.set_active_manifest("local-video", *H3_KEY)
    try:
        assert active.engine_generation_parameters("local-video", {"fps": 16})["fps"] == 24
    finally:
        active._ACTIVE.pop("local-video", None)


# ---------------------------------------------------------------- 路徑存取

def test_allowed_roots_block_traversal_and_outside_paths(tmp_path):
    tree = _h3_tree(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    roots = AllowedRoots.from_strings([str(tree["root"])])
    assert roots.resolve(str(tree["diffusion_model"])) == tree["diffusion_model"].resolve()
    for bad in (str(outside), str(tree["root"] / ".." / "secret.txt"), "relative/model.gguf", ""):
        with pytest.raises(PathAccessError):
            roots.resolve(bad)
    with pytest.raises(PathAccessError) as exc:
        AllowedRoots.from_strings([]).resolve(str(outside))
    assert exc.value.code == "NO_ALLOWED_ROOTS"


def test_component_check_detects_format_and_missing(tmp_path):
    tree = _h3_tree(tmp_path)
    roots = AllowedRoots.from_strings([str(tree["root"])])
    assert sniff_format(tree["diffusion_model"]) == "gguf"
    assert sniff_format(tree["video_vae"]) == "safetensors"
    ok = check_component(roots, str(tree["diffusion_model"]), kind="file", extensions=[".gguf"], formats=["gguf"])
    assert ok["status"] == "OK" and ok["format"] == "gguf"
    fake = tree["root"] / "fake.gguf"
    fake.write_bytes(b"not a gguf file")
    assert check_component(roots, str(fake), kind="file", extensions=[".gguf"], formats=["gguf"])["status"] == "FORMAT_MISMATCH"
    assert check_component(roots, str(tree["root"] / "nope.gguf"), kind="file", extensions=[], formats=[])["status"] == "PATH_NOT_FOUND"
    assert check_component(roots, str(tree["lora_dir"]), kind="file", extensions=[], formats=[])["status"] == "KIND_MISMATCH"
    assert check_component(roots, "", kind="file", extensions=[], formats=[])["status"] == "NOT_SET"


def test_list_directory_filters_and_stays_inside_roots(tmp_path):
    tree = _h3_tree(tmp_path)
    roots = AllowedRoots.from_strings([str(tree["root"])])
    top = list_directory(roots, "")
    assert [e["path"] for e in top["entries"]] == [str(tree["root"].resolve())]
    listing = list_directory(roots, str(tree["root"]), extensions=[".gguf"])
    names = [e["name"] for e in listing["entries"]]
    assert names[0] == "loras" and "h3.gguf" in names and "vvae.safetensors" not in names
    assert listing["parent"] is None  # 根目錄之上不可再往上
    with pytest.raises(PathAccessError):
        list_directory(roots, str(tmp_path))


# ---------------------------------------------------------------- Controller 管理端點

def _controller_app(tmp_path, tree, *, token="tok"):
    from app.services.engine_controller import EngineProcessSpec, LocalEngineController, create_engine_controller_app

    config = tmp_path / "controller.json"
    original = {"local-video": {"command": [str(tree["exe"]), "--listen-port", "8090"],
                                "health_url": "http://127.0.0.1:8090/v1/models", "log_file": str(tmp_path / "sd.log")},
                "browse_roots": [str(tree["root"])]}
    config.write_text(json.dumps(original), encoding="utf-8")
    specs = {"local-video": EngineProcessSpec.from_dict("local-video", original["local-video"])}
    controller = LocalEngineController(specs, auth_token=token, config_path=config, browse_roots=[str(tree["root"])])
    return controller, TestClient(create_engine_controller_app(controller)), config


def test_controller_management_requires_token(tmp_path):
    tree = _h3_tree(tmp_path)
    _, client, _ = _controller_app(tmp_path, tree, token="")
    assert client.get("/engines").status_code == 403
    assert client.get("/fs/list").status_code == 403
    _, client, _ = _controller_app(tmp_path, tree, token="tok")
    assert client.get("/engines").status_code == 401
    assert client.get("/engines", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/health").json()["management"] == {"enabled": True, "browse_roots": 1}


def test_controller_put_engine_validates_paths_and_persists(tmp_path):
    tree = _h3_tree(tmp_path)
    controller, client, config = _controller_app(tmp_path, tree)
    auth = {"Authorization": "Bearer tok"}
    body = {"manifest": _h3().public_dict(), "profile": _h3_profile(tree).model_dump(mode="json")}
    resp = client.put("/engines/local-video", json=body, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] is True and resp.json()["persisted"] is True
    stored = json.loads(config.read_text(encoding="utf-8"))
    assert stored["browse_roots"] == [str(tree["root"])]  # 其他鍵保留
    assert "--audio-vae" in stored["local-video"]["command"]
    assert stored["local-video"]["log_file"] == str(tmp_path / "sd.log")  # 沿用既有日誌
    assert (tmp_path / "controller.json.bak").is_file()
    assert controller.spec_for("local-video").profile_id == "h3-test"
    # 路徑不在允許目錄 → 拒絕且不改設定
    outside = tmp_path / "other.gguf"
    _write_gguf(outside)
    bad = _h3_profile(tree)
    bad.component_paths["diffusion_model"] = str(outside)
    resp = client.put("/engines/local-video", json={"manifest": body["manifest"], "profile": bad.model_dump(mode="json")}, headers=auth)
    assert resp.status_code == 400 and resp.json()["detail"]["code"] == "PATH_VALIDATION_FAILED"
    assert controller.spec_for("local-video").command[controller.spec_for("local-video").command.index("--diffusion-model") + 1] == str(tree["diffusion_model"])
    # 錯誤槽位
    resp = client.put("/engines/localai-image", json=body, headers=auth)
    assert resp.status_code == 400 and resp.json()["detail"]["code"] == "SLOT_MISMATCH"


def test_controller_fs_endpoints(tmp_path):
    tree = _h3_tree(tmp_path)
    _, client, _ = _controller_app(tmp_path, tree)
    auth = {"Authorization": "Bearer tok"}
    listing = client.get("/fs/list", params={"path": str(tree["root"]), "extensions": ".gguf"}, headers=auth).json()
    assert {e["name"] for e in listing["entries"]} == {"loras", "h3.gguf", "te.gguf"}
    assert client.get("/fs/list", params={"path": str(tmp_path)}, headers=auth).status_code == 403
    profile = _h3_profile(tree)
    profile.component_paths["video_vae"] = str(tree["root"] / "missing.safetensors")
    result = client.post("/fs/validate", json={"manifest": _h3().public_dict(), "profile": profile.model_dump(mode="json")}, headers=auth).json()
    comps = result["components"]
    assert comps["diffusion_model"]["status"] == "OK" and comps["diffusion_model"]["format"] == "gguf"
    assert comps["video_vae"]["status"] == "PATH_NOT_FOUND"
    assert comps["executable"]["status"] == "OK"


@pytest.mark.asyncio
async def test_controller_refuses_spec_change_while_engine_running(tmp_path):
    from app.services.engine_controller import _ManagedProcess

    tree = _h3_tree(tmp_path)
    controller, _, _ = _controller_app(tmp_path, tree)

    class _Alive:
        pid = 1

        def poll(self):
            return None

    spec = controller.spec_for("local-video")
    controller._active["gpu:0"] = _ManagedProcess("local-video", "sd-cpp-local", "gpu:0", spec, _Alive(), 0.0)
    code, body = await controller.replace_spec("local-video", {"command": ["other.exe"], "health_url": "http://127.0.0.1:1/x"})
    assert code == 409 and body["code"] == "ENGINE_BUSY"
    assert controller.spec_for("local-video").command == spec.command


# ---------------------------------------------------------------- 雲端 Provider 保留

def test_sdcpp_protocol_only_allowed_on_local_engine_channels():
    from app.services.model_settings import _coerce_api_format, _coerce_channel_protocol

    assert _coerce_channel_protocol("sdcpp", "local-video") == "sdcpp"
    assert _coerce_api_format("sdcpp", "local-video") == "sdcpp"
    assert _coerce_channel_protocol("comfyui", "local-comfyui-image") == "comfyui"
    assert _coerce_api_format("comfyui", "local-comfyui-video") == "comfyui"
    assert _coerce_channel_protocol("sdcpp", "tokenfree") == "auto"
    assert _coerce_channel_protocol("sdcpp", "my-cloud") == "auto"
    assert _coerce_api_format("sdcpp", "my-cloud") == "openai"
    assert _coerce_channel_protocol("openai", "my-cloud") == "openai"
    assert _coerce_channel_protocol(None) == "auto"


def test_profile_merge_keeps_unknown_fields():
    from app.services.engines.store import merge_profile_data

    stored = {"id": "a", "name": "A", "runtime": {"executable": "x", "port": 8090, "vendor": 1},
              "component_paths": {"llm": "a", "diffusion_model": "b"}, "future": {"k": 1}}
    merged = merge_profile_data(stored, {"runtime": {"port": 8091}, "component_paths": {"llm": "c"}})
    assert merged["runtime"] == {"executable": "x", "port": 8091, "vendor": 1}
    assert merged["component_paths"] == {"llm": "c", "diffusion_model": "b"}
    assert merged["future"] == {"k": 1}
    profile = EngineProfile.model_validate({**merged, "manifest_id": "m", "manifest_version": "1"})
    assert profile.model_dump(mode="json")["future"] == {"k": 1}


# ---------------------------------------------------------------- Swagger 繁體中文

def test_openapi_docs_are_traditional_chinese_without_changing_contract():
    from app.main import app
    from app.openapi_zh_tw import to_traditional

    app.openapi_schema = None
    schema = app.openapi()
    assert "帳號與認證" in {tag["name"] for tag in schema["tags"]}
    login = schema["paths"]["/api/auth/login"]["post"]
    assert login["tags"] == ["帳號與認證"]
    descriptions = {resp.get("description") for item in schema["paths"].values() for op in item.values()
                    if isinstance(op, dict) for resp in (op.get("responses") or {}).values()}
    assert "請求成功" in descriptions and "请求成功" not in descriptions
    engines = schema["paths"]["/api/admin/engines/profiles/{profile_id}/load"]["post"]
    assert "载" not in engines["summary"] and "載" in engines["summary"]
    # 路徑、欄位名稱與錯誤結構不變
    assert "/api/admin/engines/overview" in schema["paths"]
    assert set(schema["components"]["schemas"]["ValidationError"]["properties"]) >= {"loc", "msg", "type"}
    assert to_traditional("当前参数无法报价，卸载模型，账号") == "當前參數無法報價，卸載模型，帳號"
    assert to_traditional("model_id sd-cpp-local") == "model_id sd-cpp-local"


# ---------------------------------------------------------------- 運算來源切換

def _routing(models):
    from types import SimpleNamespace

    from app.schemas_routing import DefaultModels

    return SimpleNamespace(logical_models=models, default_models=DefaultModels(video_model="local-video:sd-cpp-local"))


def _logical(model_id, channel, *, enabled=True, capability="video"):
    from types import SimpleNamespace

    return SimpleNamespace(id=model_id, name=model_id, capability=capability, enabled=enabled,
                           bindings=[SimpleNamespace(channel_id=channel)])


def test_cloud_model_ids_exclude_local_and_disabled_models():
    from app.services.engines.service import cloud_model_ids

    routing = _routing([
        _logical("local-video:sd-cpp-local", "local-video"),
        _logical("local-comfyui-video:comfy-video", "local-comfyui-video"),
        _logical("seedance-2.0", "tokenfree"),
        _logical("off", "tokenfree", enabled=False),
        _logical("local-comfyui-image:comfy-image", "local-comfyui-image", capability="image"),
        _logical("img", "tokenfree", capability="image"),
    ])
    assert cloud_model_ids(routing, "video") == ["seedance-2.0"]
    assert cloud_model_ids(routing, "image") == ["img"]


@pytest.mark.asyncio
async def test_switch_to_cloud_without_cloud_model_is_refused_before_any_change(monkeypatch):
    """實機發現：預設模型留空會被既有路由規則回退到本機模型；沒有雲端模型時必須拒絕且不寫入。"""
    from app.services import model_settings
    from app.services.engines import service, store
    from app.services.engines.service import EngineServiceError, set_compute_source

    routing = _routing([_logical("local-video:sd-cpp-local", "local-video")])
    patched = []

    async def fake_routing(db):
        return routing

    async def fake_patch(db, body):
        patched.append(body)
        return routing, []

    async def fake_selection(db):
        return {"video": {"cloud_model_id": "", "source": "local", "profile_id": "p"}}

    monkeypatch.setattr(model_settings, "get_admin_routing_settings", fake_routing)
    monkeypatch.setattr(model_settings, "patch_admin_routing_settings", fake_patch)
    monkeypatch.setattr(store, "get_selection", fake_selection)
    with pytest.raises(EngineServiceError) as exc:
        await set_compute_source(object(), "video", source="cloud")
    assert exc.value.code == "NO_CLOUD_MODEL" and exc.value.status_code == 409
    with pytest.raises(EngineServiceError) as exc:
        await set_compute_source(object(), "video", source="cloud", cloud_model_id="local-video:sd-cpp-local")
    assert exc.value.code == "CLOUD_MODEL_INVALID"
    assert patched == []
    assert service  # 模組已載入


@pytest.mark.asyncio
async def test_engine_schema_check_is_read_only_and_reports_missing_tables():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app import engine_schema
    from app.media_schema import MediaSchemaNotReady

    conn = SimpleNamespace(scalar=AsyncMock(side_effect=["engine_model_profiles", None, "engine_compute_selection", "model_state_evidence", "comfy_workflow_templates"]),
                           run_sync=AsyncMock(), execute=AsyncMock())
    with pytest.raises(MediaSchemaNotReady) as exc:
        await engine_schema.assert_engine_schema_ready(conn)
    assert exc.value.missing == ["engine_model_profile_history"]
    assert all(str(call.args[0]).startswith("SELECT to_regclass") for call in conn.scalar.await_args_list)
    conn.run_sync.assert_not_awaited()
    conn.execute.assert_not_awaited()
    await engine_schema.apply_engine_schema(conn)
    assert conn.run_sync.await_count == 5
