from __future__ import annotations

import json

from app.schemas_routing import (
    DefaultModels,
    SystemChannelAdvancedConfig,
    SystemModelChannel,
)
from app.services.media_models import (
    LocalAIImageStrategy,
    create_strategy_for_pack,
    get_strategy,
    register_localai_image_strategy,
)
from app.services.media_model_presets import clamp_default_to_preset
from app.services.model_pack_discovery import scan_model_pack_roots
from app.services.model_routing_config import (
    model_routing_validation_errors,
    synchronize_logical_models_with_channels,
)


def test_localai_image_strategy_is_registered_from_trusted_channel_model():
    model_id = "flux.1-dev-ggml-test"
    channel = SystemModelChannel(
        id="localai-image",
        name="LocalAI image",
        base_url="http://127.0.0.1:8080/v1",
        protocol="openai",
        api_format="openai",
        models=[model_id],
        advanced_config=SystemChannelAdvancedConfig(supported_capabilities=["image"]),
    )

    models = synchronize_logical_models_with_channels([], [channel])

    assert len(models) == 1
    assert models[0].capability == "image"
    assert models[0].strategy_id == model_id
    strategy = get_strategy(models[0].strategy_id)
    assert isinstance(strategy, LocalAIImageStrategy)
    assert strategy.model_id == model_id
    assert strategy.capability == "image"
    assert not model_routing_validation_errors(
        models, [channel], DefaultModels(image_model=models[0].id)
    )
    assert clamp_default_to_preset(
        "image", models[0].id, logical_models=models
    ) == models[0].id


def test_localai_strategy_uses_existing_image_size_and_reference_contract():
    strategy = register_localai_image_strategy("flux.1-dev-ggml-options")
    normalized = strategy.normalize_and_validate({
        "prompt": "a cinematic character portrait",
        "resolution": "1K",
        "aspect_ratio": "16:9",
        "reference_images": ["https://assets.example.test/reference.png"],
        "negative_prompt": "blurry",
    })
    request = strategy.build_provider_request(normalized, {"upstream_model": strategy.model_id})

    assert request["model"] == strategy.model_id
    assert request["size"] == "1424x800"
    assert request["ref_urls"] == ["https://assets.example.test/reference.png"]
    assert request["negative_prompt"] == "blurry"


def test_localai_model_pack_adapter_creates_only_a_data_backed_strategy():
    manifest = {
        "id": "flux.1-dev-ggml-pack",
        "architecture": "localai.stablediffusion-ggml",
        "capabilities": ["image"],
    }
    strategy = create_strategy_for_pack(manifest, capability="image")
    assert isinstance(strategy, LocalAIImageStrategy)
    assert strategy.model_id == manifest["id"]


def test_localai_auto_ratio_uses_a_valid_square_pixel_size():
    strategy = register_localai_image_strategy("localai-auto-size")
    normalized = strategy.normalize_and_validate({
        "prompt": "a test image",
        "resolution": "1K",
        "aspect_ratio": "auto",
    })
    request = strategy.build_provider_request(normalized, {"upstream_model": strategy.model_id})
    assert request["size"] == "1024x1024"



def test_localai_model_pack_is_discovered_but_not_marked_runtime_ready(tmp_path):
    pack = tmp_path / "flux.1-dev-ggml-pack"
    weights = pack / "weights" / "model.gguf"
    weights.parent.mkdir(parents=True)
    weights.write_bytes(b"local-model-fixture")
    manifest = {
        "schema_version": 1,
        "id": "flux.1-dev-ggml-pack",
        "name": "Flux local image",
        "version": "test",
        "family": "flux",
        "architecture": "localai.stablediffusion-ggml",
        "capabilities": ["image"],
        "components": [
            {"id": "weights", "kind": "gguf", "path": "weights/model.gguf"}
        ],
    }
    (pack / "modelpack.json").write_text(json.dumps(manifest), encoding="utf-8")

    report = scan_model_pack_roots([tmp_path])["packs"][0]

    assert report["status"] == "DISCOVERED"
    assert report["adapter_status"] == "REGISTERED"
    assert report["adapter_id"] == "localai.image.v1"
    assert report["runtime_compatibility"] == "NOT_VERIFIED"
