from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app.config import Settings
from app.services import model_pack_discovery as discovery


def _manifest(*, components=None, **overrides):
    payload = {
        "schema_version": 1,
        "id": "qwen-image-q6",
        "name": "Qwen Image Q6",
        "version": "Q6_K",
        "family": "qwen-image",
        "architecture": "qwen-image-transformer",
        "capabilities": ["image", "vision"],
        "components": components or [
            {"id": "weights", "kind": "gguf", "path": "weights/model.gguf"},
        ],
    }
    payload.update(overrides)
    return payload


def _write_pack(parent: Path, *, payload=None, files=None, name="qwen-image-q6") -> Path:
    pack = parent / name
    pack.mkdir(parents=True, exist_ok=True)
    for relative, content in (files or {"weights/model.gguf": b"model-weights"}).items():
        target = pack / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    (pack / discovery.MODEL_PACK_MANIFEST).write_text(
        json.dumps(payload or _manifest(), ensure_ascii=False),
        encoding="utf-8",
    )
    return pack


def test_valid_pack_reports_explicit_capabilities_size_hash_and_unverified_runtime(tmp_path):
    pack = _write_pack(tmp_path)
    first = discovery.scan_model_pack_roots([tmp_path])
    second = discovery.scan_model_pack_roots([tmp_path])

    assert first == second
    assert len(first["packs"]) == 1
    report = first["packs"][0]
    component = report["components"][0]
    expected = hashlib.sha256(b"model-weights").hexdigest()
    assert report["status"] == "ADAPTER_REQUIRED"
    assert report["discovery_status"] == "DISCOVERED"
    assert report["adapter_status"] == "ADAPTER_REQUIRED"
    assert report["adapter_id"] is None
    assert report["runtime_compatibility"] == "NOT_VERIFIED"
    assert report["model"]["architecture"] == "qwen-image-transformer"
    assert report["model"]["capabilities"] == ["image", "vision"]
    assert component["status"] == "PRESENT"
    assert component["size_bytes"] == len(b"model-weights")
    assert component["sha256"] == expected
    assert pack.name == report["directory"]


@pytest.mark.parametrize(
    "payload",
    [
        _manifest(schema_version=2),
        _manifest(capabilities=["image", "image"]),
        _manifest(capabilities=["image", "not-a-capability"]),
        _manifest(untrusted_hook="print('must never run')"),
        _manifest(components=[
            {"id": "weights", "kind": "gguf", "path": "weights/model.gguf"},
            {"id": "weights", "kind": "lora", "path": "adapter.safetensors"},
        ]),
    ],
)
def test_invalid_manifest_is_rejected_without_loading_any_code(tmp_path, payload):
    pack = _write_pack(tmp_path, payload=payload)
    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "INVALID_MANIFEST"
    assert report["runtime_compatibility"] == "NOT_VERIFIED"
    assert not (pack / "must-never-exist.txt").exists()


def test_component_path_traversal_is_reported_unsafe_and_not_hashed(tmp_path):
    outside = tmp_path / "outside.gguf"
    outside.write_bytes(b"outside-secret-model")
    pack = _write_pack(
        tmp_path,
        payload=_manifest(components=[
            {"id": "weights", "kind": "gguf", "path": "../outside.gguf"},
        ]),
    )
    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "UNSAFE_PATH"
    assert report["components"][0]["status"] == "UNSAFE_PATH"
    assert report["components"][0]["sha256"] is None
    assert outside.exists()
    assert pack.exists()


def test_symlink_component_is_never_followed(tmp_path):
    external = tmp_path / "external.gguf"
    external.write_bytes(b"external-model")
    pack = tmp_path / "pack"
    pack.mkdir()
    try:
        (pack / "weights.gguf").symlink_to(external)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable on this platform")
    (pack / discovery.MODEL_PACK_MANIFEST).write_text(
        json.dumps(_manifest(components=[
            {"id": "weights", "kind": "gguf", "path": "weights.gguf"},
        ])),
        encoding="utf-8",
    )
    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "UNSAFE_PATH"
    assert report["components"][0]["sha256"] is None


def test_missing_required_and_optional_components_have_distinct_status(tmp_path):
    _write_pack(
        tmp_path,
        payload=_manifest(components=[
            {"id": "weights", "kind": "gguf", "path": "missing.gguf"},
            {"id": "optional-lora", "kind": "lora", "path": "optional.safetensors", "required": False},
        ]),
    )
    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "MISSING_COMPONENTS"
    assert [item["status"] for item in report["components"]] == ["MISSING", "MISSING_OPTIONAL"]


def test_optional_missing_component_does_not_block_discovery(tmp_path):
    _write_pack(
        tmp_path,
        payload=_manifest(components=[
            {"id": "weights", "kind": "gguf", "path": "weights/model.gguf"},
            {"id": "optional-lora", "kind": "lora", "path": "optional.safetensors", "required": False},
        ]),
    )
    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "ADAPTER_REQUIRED"
    assert report["discovery_status"] == "DISCOVERED"
    assert report["components"][1]["status"] == "MISSING_OPTIONAL"


@pytest.mark.parametrize(
    "components",
    [
        [
            {"id": "weights", "kind": "gguf", "path": "weights.gguf", "depends_on": ["unknown"]},
        ],
        [
            {"id": "weights", "kind": "gguf", "path": "weights.gguf", "depends_on": ["lora"]},
            {"id": "lora", "kind": "lora", "path": "lora.safetensors", "depends_on": ["weights"]},
        ],
    ],
)
def test_component_dependency_references_must_be_valid_and_acyclic(tmp_path, components):
    _write_pack(tmp_path, payload=_manifest(components=components))
    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "INVALID_MANIFEST"


def test_valid_component_dependency_is_preserved_in_report(tmp_path):
    _write_pack(
        tmp_path,
        payload=_manifest(components=[
            {"id": "base", "kind": "gguf", "path": "weights/model.gguf"},
            {"id": "lora", "kind": "lora", "path": "adapter.safetensors", "depends_on": ["base"]},
        ]),
        files={"weights/model.gguf": b"base", "adapter.safetensors": b"lora"},
    )
    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "ADAPTER_REQUIRED"
    assert report["discovery_status"] == "DISCOVERED"
    assert report["components"][1]["depends_on"] == ["base"]


def test_python_component_is_hashed_as_data_never_executed(tmp_path):
    sentinel = tmp_path / "executed.txt"
    script = f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('executed')\n"
    _write_pack(
        tmp_path,
        payload=_manifest(components=[
            {"id": "weights", "kind": "other", "path": "payload.py"},
        ]),
        files={"payload.py": script.encode("utf-8")},
    )
    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "ADAPTER_REQUIRED"
    assert report["discovery_status"] == "DISCOVERED"
    assert report["components"][0]["sha256"] == hashlib.sha256(script.encode("utf-8")).hexdigest()
    assert not sentinel.exists()


def test_only_explicitly_configured_roots_are_scanned(tmp_path, monkeypatch):
    configured = tmp_path / "configured"
    unconfigured = tmp_path / "unconfigured"
    _write_pack(configured)
    _write_pack(unconfigured)
    settings = Settings(_env_file=None, MODEL_PACK_ROOTS=[str(configured)])
    monkeypatch.setattr(discovery, "get_settings", lambda: settings)

    report = discovery.scan_configured_model_packs()
    assert len(report["packs"]) == 1
    assert report["packs"][0]["directory"] == "qwen-image-q6"
    assert str(unconfigured.resolve()) not in report["roots_scanned"]


def test_symlink_root_is_rejected(tmp_path):
    real_root = tmp_path / "real"
    real_root.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(real_root, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable on this platform")
    report = discovery.scan_model_pack_roots([alias])
    assert report["packs"] == []
    assert report["root_errors"][0]["code"] == "UNSAFE_ROOT"


def test_container_scanning_is_shallow_and_deterministic(tmp_path):
    _write_pack(tmp_path, name="z-pack")
    _write_pack(tmp_path, name="a-pack")
    nested_parent = tmp_path / "not-recursed"
    _write_pack(nested_parent, name="hidden-pack")
    report = discovery.scan_model_pack_roots([tmp_path])
    assert [item["directory"] for item in report["packs"]] == ["a-pack", "z-pack"]


def test_root_limit_is_enforced(tmp_path):
    roots = [tmp_path / f"root-{index}" for index in range(discovery.MAX_MODEL_PACK_ROOTS + 1)]
    report = discovery.scan_model_pack_roots(roots)
    assert report["root_errors"][0]["code"] == "TOO_MANY_ROOTS"
    assert report["roots_scanned"] == []


def test_pack_with_registered_architecture_adapter_is_discovered_but_not_runtime_verified(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _write_pack(tmp_path)
    adapter = SimpleNamespace(adapter_id="test.qwen-image.v1")
    monkeypatch.setattr(discovery, "resolve_architecture_adapter", lambda architecture, capabilities: adapter)

    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "DISCOVERED"
    assert report["discovery_status"] == "DISCOVERED"
    assert report["adapter_status"] == "REGISTERED"
    assert report["adapter_id"] == "test.qwen-image.v1"
    assert report["runtime_compatibility"] == "NOT_VERIFIED"


def test_pack_with_registered_architecture_adapter_is_discovered_but_not_runtime_verified(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _write_pack(tmp_path)
    adapter = SimpleNamespace(adapter_id="test.qwen-image.v1")
    monkeypatch.setattr(discovery, "resolve_architecture_adapter", lambda architecture, capabilities: adapter)

    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]
    assert report["status"] == "DISCOVERED"
    assert report["discovery_status"] == "DISCOVERED"
    assert report["adapter_status"] == "REGISTERED"
    assert report["adapter_id"] == "test.qwen-image.v1"
    assert report["runtime_compatibility"] == "NOT_VERIFIED"


def test_required_component_is_blocked_when_an_optional_dependency_is_missing(tmp_path):
    _write_pack(
        tmp_path,
        payload=_manifest(components=[
            {"id": "weights", "kind": "gguf", "path": "weights/model.gguf", "depends_on": ["vae"]},
            {"id": "vae", "kind": "vae", "path": "vae/model.safetensors", "required": False},
        ]),
        files={"weights/model.gguf": b"weights"},
    )

    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]

    assert report["status"] == "MISSING_COMPONENTS"
    assert report["components"][0]["status"] == "MISSING_DEPENDENCY"
    assert report["components"][0]["missing_dependencies"] == ["vae"]
    assert report["component_load_order"] == []


def test_optional_component_with_missing_dependency_does_not_block_base_model(tmp_path):
    _write_pack(
        tmp_path,
        payload=_manifest(components=[
            {"id": "weights", "kind": "gguf", "path": "weights/model.gguf"},
            {"id": "lora", "kind": "lora", "path": "lora/detail.safetensors", "required": False, "depends_on": ["vae"]},
            {"id": "vae", "kind": "vae", "path": "vae/model.safetensors", "required": False},
        ]),
        files={"weights/model.gguf": b"weights", "lora/detail.safetensors": b"lora"},
    )

    report = discovery.scan_model_pack_roots([tmp_path])["packs"][0]

    assert report["discovery_status"] == "DISCOVERED"
    assert report["components"][1]["status"] == "MISSING_DEPENDENCY"
    assert report["components"][1]["missing_dependencies"] == ["vae"]
    assert report["component_load_order"] == ["weights"]


def test_component_load_order_is_dependency_first_and_deterministic():
    manifest = discovery.ModelPackManifest.model_validate(_manifest(components=[
        {"id": "controlnet", "kind": "controlnet", "path": "controlnet/model.safetensors", "depends_on": ["vae", "clip"]},
        {"id": "vae", "kind": "vae", "path": "vae/model.safetensors", "depends_on": ["weights"]},
        {"id": "weights", "kind": "gguf", "path": "weights/model.gguf"},
        {"id": "clip", "kind": "clip", "path": "clip/model.safetensors", "depends_on": ["weights"]},
    ]))

    assert discovery.resolve_component_load_order(manifest) == ["weights", "vae", "clip", "controlnet"]
