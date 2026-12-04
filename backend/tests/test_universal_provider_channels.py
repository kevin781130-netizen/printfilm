"""UNI-01C: independent provider channels survive bootstrap and routing sync."""
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import config
from app.models_settings import AppSettings, SystemModelChannelRow
from app.schemas_routing import (
    AdminRoutingSettingsPatch, DefaultModels, SystemChannelAdvancedConfig,
    SystemModelChannelIn,
)
from app.services import model_settings
from app.services.media_model_presets import all_preset_channel_models
from app.services.model_routing_config import channel_connection_ready
from app.services.tokenfree_gateway import locked_tokenfree_channel


@pytest.fixture
async def provider_db(monkeypatch):
    previous_snapshot = model_settings._routing_snapshot
    previous_overlay = model_settings.get_overlay_dict()
    original_config_get_settings = config.get_settings
    original_model_get_settings = model_settings.get_settings
    settings = config.Settings(_env_file=None)
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(model_settings, "get_settings", lambda: settings)

    async def no_rates():
        return None
    monkeypatch.setattr("app.services.tokenfree_pricing.ensure_official_rates", no_rates)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(AppSettings.__table__.create)
        await connection.run_sync(SystemModelChannelRow.__table__.create)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    tokenfree = locked_tokenfree_channel(
        api_key="tokenfree-secret", models=all_preset_channel_models(), enabled=True
    )
    logical, defaults = model_settings._bootstrap_logical_from_channels([tokenfree])
    async with sessions() as db:
        db.add(SystemModelChannelRow(
            id=tokenfree.id, name=tokenfree.name, base_url=tokenfree.base_url,
            api_key_ciphertext=model_settings._encrypt_secret(tokenfree.api_key),
            models=tokenfree.models, enabled=True, protocol=tokenfree.protocol,
        ))
        db.add(AppSettings(id="default", config_json={
            "flat": {}, "logical_models": [m.model_dump() for m in logical],
            "default_models": model_settings.default_models_to_dict(defaults),
        }))
        await db.commit()
        try:
            yield db
        finally:
            model_settings._routing_snapshot = previous_snapshot
            model_settings._refresh_overlay({"flat": previous_overlay})
            # reload_settings requires the original lru-cached accessor.
            monkeypatch.setattr(config, "get_settings", original_config_get_settings)
            monkeypatch.setattr(model_settings, "get_settings", original_model_get_settings)
            config.reload_settings()
    await engine.dispose()


def _text_channel(channel_id, name, url, models, api_key=None):
    return SystemModelChannelIn(
        id=channel_id, name=name, base_url=url, api_key=api_key,
        protocol="openai", models=models, enabled=True,
        advanced_config=SystemChannelAdvancedConfig(
            supported_capabilities=["text"],
            model_capabilities={model: "text" for model in models},
        ),
    )


async def test_provider_channels_are_independent_and_survive_bootstrap(provider_db):
    local = _text_channel(
        "lm-studio", "LM Studio", "http://127.0.0.1:1234/v1", ["qwen3.6-27b"]
    )
    cloud = _text_channel(
        "cloud-openai", "Custom Cloud", "https://api.example.test/v1",
        ["qwen3.6-27b"], "cloud-secret",
    )
    saved, _ = await model_settings.patch_admin_routing_settings(
        provider_db,
        AdminRoutingSettingsPatch(
            system_channels=[local, cloud],
            default_models=DefaultModels(text_model="lm-studio:qwen3.6-27b"),
        ),
    )
    ids = {m.id for m in saved.logical_models if m.capability == "text"}
    assert "lm-studio:qwen3.6-27b" in ids
    assert "cloud-openai:qwen3.6-27b" in ids
    assert saved.default_models.text_model == "lm-studio:qwen3.6-27b"
    assert {c.id for c in saved.system_channels} >= {"tokenfree", "lm-studio", "cloud-openai"}

    await model_settings._ensure_bootstrapped_channels(provider_db)
    rows = list((await provider_db.execute(select(SystemModelChannelRow))).scalars())
    by_id = {row.id: row for row in rows}
    assert by_id["lm-studio"].enabled is True
    assert by_id["cloud-openai"].enabled is True
    assert model_settings._decrypt_secret(by_id["cloud-openai"].api_key_ciphertext) == "cloud-secret"
    assert model_settings._decrypt_secret(by_id["tokenfree"].api_key_ciphertext) == "tokenfree-secret"


async def test_loopback_channel_can_be_ready_without_api_key(provider_db):
    local = _text_channel(
        "lm-studio", "LM Studio", "http://127.0.0.1:1234/v1", ["qwen3.6-27b"]
    )
    saved, _ = await model_settings.patch_admin_routing_settings(
        provider_db, AdminRoutingSettingsPatch(system_channels=[local])
    )
    channel = next(item for item in saved.system_channels if item.id == "lm-studio")
    runtime = model_settings._channel_row_to_runtime(
        (await provider_db.execute(
            select(SystemModelChannelRow).where(SystemModelChannelRow.id == "lm-studio")
        )).scalar_one()
    )
    assert channel.has_api_key is False
    assert channel_connection_ready(runtime) is True


@pytest.mark.parametrize("url,key", [
    ("http://api.example.test/v1", "cloud-secret"),
    ("https://api.example.test/v1", ""),
    ("https://user:pass@api.example.test/v1", "cloud-secret"),
    ("https://api.example.test/v1?token=x", "cloud-secret"),
])
async def test_invalid_remote_provider_endpoints_fail_closed(provider_db, url, key):
    channel = _text_channel("cloud-invalid", "Invalid Cloud", url, ["model-x"], key or None)
    with pytest.raises(ValueError):
        await model_settings.patch_admin_routing_settings(
            provider_db, AdminRoutingSettingsPatch(system_channels=[channel])
        )


async def test_non_tokenfree_key_is_never_migrated_into_tokenfree(provider_db):
    # A separately configured provider's secret must never become TokenFree's key.
    row = SystemModelChannelRow(
        id="other-cloud", name="Other Cloud", base_url="https://api.example.test/v1",
        api_key_ciphertext=model_settings._encrypt_secret("other-secret"),
        models=["text-model"], enabled=True, protocol="openai",
        advanced_config={"supported_capabilities": ["text"],
                         "model_capabilities": {"text-model": "text"}},
    )
    provider_db.add(row)
    tokenfree = (await provider_db.execute(
        select(SystemModelChannelRow).where(SystemModelChannelRow.id == "tokenfree")
    )).scalar_one()
    tokenfree.api_key_ciphertext = None
    await provider_db.commit()
    await model_settings._ensure_bootstrapped_channels(provider_db)
    assert model_settings._decrypt_secret(tokenfree.api_key_ciphertext or "") == ""
    assert tokenfree.models == []


async def test_identical_upstream_ids_resolve_to_distinct_provider_routes(provider_db):
    from app.services.logical_model_router import resolve_logical_model_candidates
    local = _text_channel(
        "lm-studio", "LM Studio", "http://127.0.0.1:1234/v1", ["same-model"]
    )
    cloud = _text_channel(
        "cloud-openai", "Cloud", "https://api.example.test/v1", ["same-model"], "cloud-secret"
    )
    await model_settings.patch_admin_routing_settings(
        provider_db, AdminRoutingSettingsPatch(system_channels=[local, cloud])
    )
    await model_settings.load_model_settings_cache(provider_db)
    local_routes = resolve_logical_model_candidates("text", "lm-studio:same-model")
    cloud_routes = resolve_logical_model_candidates("text", "cloud-openai:same-model")
    assert len(local_routes) == 1
    assert len(cloud_routes) == 1
    assert local_routes[0].channel_id == "lm-studio"
    assert cloud_routes[0].channel_id == "cloud-openai"
    assert local_routes[0].upstream_model == cloud_routes[0].upstream_model == "same-model"
    # An unqualified upstream ID must not become an implicit two-provider fallback.
    assert resolve_logical_model_candidates("text", "same-model") == []


async def test_tokenfree_without_key_does_not_claim_models_or_block_direct_ark(provider_db, monkeypatch):
    from app.services.media_models import runtime as media_runtime
    from app.services.tokenfree_gateway import DEFAULT_ARK_BASE_URL

    tokenfree = (await provider_db.execute(
        select(SystemModelChannelRow).where(SystemModelChannelRow.id == "tokenfree")
    )).scalar_one()
    tokenfree.api_key_ciphertext = None
    await provider_db.commit()
    await model_settings._ensure_bootstrapped_channels(provider_db)
    assert tokenfree.models == []
    await model_settings.load_model_settings_cache(provider_db)

    settings = config.Settings(_env_file=None, ark_api_key="direct-ark-key",
                               ark_base_url=DEFAULT_ARK_BASE_URL)
    monkeypatch.setattr(media_runtime, "get_settings", lambda: settings)
    route = media_runtime.pin_route("image", "seedream-5.0")
    assert route["channel_id"] == "__runtime__"
    assert route["base_url"] == DEFAULT_ARK_BASE_URL


async def test_empty_enabled_text_provider_blocks_implicit_legacy_fallback(provider_db):
    from app.services.logical_model_router import resolve_upstream_model
    tokenfree = (await provider_db.execute(
        select(SystemModelChannelRow).where(SystemModelChannelRow.id == "tokenfree")
    )).scalar_one()
    tokenfree.api_key_ciphertext = None
    await provider_db.commit()
    await model_settings._ensure_bootstrapped_channels(provider_db)
    local = _text_channel(
        "lm-studio", "LM Studio", "http://127.0.0.1:1234/v1", []
    )
    await model_settings.patch_admin_routing_settings(
        provider_db, AdminRoutingSettingsPatch(system_channels=[local])
    )
    await model_settings.load_model_settings_cache(provider_db)
    with pytest.raises(ValueError, match="no registered model route"):
        resolve_upstream_model("text", None)


async def test_unused_tokenfree_does_not_fetch_public_pricing(provider_db, monkeypatch):
    tokenfree = (await provider_db.execute(
        select(SystemModelChannelRow).where(SystemModelChannelRow.id == "tokenfree")
    )).scalar_one()
    tokenfree.api_key_ciphertext = None
    await provider_db.commit()

    async def unexpected_rates(*args, **kwargs):
        pytest.fail("TokenFree pricing must remain dormant without its own credential")

    monkeypatch.setattr("app.services.tokenfree_pricing.ensure_official_rates", unexpected_rates)
    await model_settings._compose_runtime_state(provider_db)
