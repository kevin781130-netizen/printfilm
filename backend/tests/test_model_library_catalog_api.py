from __future__ import annotations

import json

from app.printfilm_studio.model_library_catalog import public_model_library_catalog


def _scan():
    return {
        "roots_scanned": ["E:/FILMPRINT/models/Video"],
        "root_errors": [{"root": "E:/private/models", "code": "ROOT_UNAVAILABLE", "message": "cannot read E:/private/models/private-secret"}],
        "packs": [{
            "status": "ADAPTER_REQUIRED",
            "discovery_status": "DISCOVERED",
            "adapter_status": "ADAPTER_REQUIRED",
            "adapter_id": None,
            "runtime_compatibility": "NOT_VERIFIED",
            "model": {
                "id": "wan-i2v",
                "name": "Wan I2V",
                "version": "fp8",
                "family": "wan",
                "architecture": "wan.i2v",
                "capabilities": ["video"],
                "description": "local video model",
            },
            "components": [
                {"id": "weights", "kind": "weights", "path": "weights/model.safetensors", "required": True,
                 "depends_on": [], "status": "PRESENT", "size_bytes": 100, "sha256": "a" * 64},
                {"id": "detail", "kind": "lora", "path": "loras/detail.safetensors", "required": False,
                 "depends_on": ["weights"], "status": "PRESENT", "size_bytes": 20, "sha256": "b" * 64},
            ],
            "errors": ["ADAPTER_REQUIRED: no trusted adapter", "permission denied: E:/private/models/secret/model.safetensors"],
        }],
    }


def test_public_catalog_exposes_base_model_and_lora_components():
    result = public_model_library_catalog(_scan(), discovery_enabled=True)
    assert result["discovery_enabled"] is True
    assert result["models"][0]["id"] == "wan-i2v"
    assert result["models"][0]["components"][1]["kind"] == "lora"
    assert result["loras"][0]["id"] == "wan-i2v:detail"
    assert result["loras"][0]["model_id"] == "wan-i2v"
    assert result["loras"][0]["status"] == "PRESENT"


def test_unverified_models_and_loras_are_not_advertised_as_selectable():
    result = public_model_library_catalog(_scan(), discovery_enabled=True)
    assert result["models"][0]["selectable"] is False
    assert result["models"][0]["selection_blocker"] == "ADAPTER_REQUIRED"
    assert result["loras"][0]["selectable"] is False
    # 基礎模型尚無 Adapter 是更根本的阻擋原因；LoRA 本身另外維持「Runtime 尚無 LoRA 注入實作」的派發阻擋
    assert result["loras"][0]["selection_blocker"] == "ADAPTER_REQUIRED"
    assert result["loras"][0]["dispatchable"] is False
    assert result["loras"][0]["dispatch_blocker"] == "LORA_RUNTIME_ADAPTER_NOT_IMPLEMENTED"


def test_public_catalog_never_leaks_model_or_root_paths():
    result = public_model_library_catalog(_scan(), discovery_enabled=True)
    serialized = json.dumps(result)
    assert "E:/FILMPRINT" not in serialized
    assert "E:/private" not in serialized
    assert "weights/model.safetensors" not in serialized
    assert "loras/detail.safetensors" not in serialized
    assert "secret/model.safetensors" not in serialized
    assert "E:/private/models/secret" not in serialized


def test_empty_catalog_explains_when_discovery_is_not_configured():
    result = public_model_library_catalog(
        {"roots_scanned": [], "root_errors": [], "packs": []},
        discovery_enabled=False,
    )
    assert result == {
        "schema_version": 1,
        "discovery_enabled": False,
        "models": [],
        "loras": [],
        "root_errors": [],
        "runtime_note": "DISCOVERED does not prove runtime compatibility; local inference remains disabled until hardware validation.",
    }


def test_registered_adapter_is_configurable_but_dispatch_waits_for_runtime_verification():
    scan = _scan()
    pack = scan["packs"][0]
    pack["status"] = "DISCOVERED"
    pack["adapter_status"] = "REGISTERED"
    pack["adapter_id"] = "local.video.v1"
    pack["runtime_compatibility"] = "NOT_VERIFIED"

    result = public_model_library_catalog(scan, discovery_enabled=True)
    model = result["models"][0]
    lora = result["loras"][0]

    assert model["configurable"] is True
    assert model["selectable"] is False
    assert model["dispatchable"] is False
    assert model["configurable"] is True
    assert model["dispatch_blocker"] == "RUNTIME_NOT_VERIFIED"
    assert lora["selectable"] is False
    assert lora["configurable"] is True
    assert lora["dispatchable"] is False
    assert lora["dispatch_blocker"] == "LORA_RUNTIME_ADAPTER_NOT_IMPLEMENTED"
