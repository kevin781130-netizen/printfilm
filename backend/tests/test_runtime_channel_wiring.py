from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_status_includes_dedicated_comfy_channels_and_only_probes_on_request(monkeypatch):
    from app.api.capabilities import runtime_status

    channels = [SimpleNamespace(id=f"local-comfyui-{kind}", protocol="comfyui", api_format="comfyui",
                                name=kind, enabled=True, advanced_config=None, base_url="http://127.0.0.1:8188",
                                models=[kind]) for kind in ("image", "video")]
    monkeypatch.setattr("app.services.model_settings.get_routing_snapshot", lambda: SimpleNamespace(channels=channels))
    probe = AsyncMock(return_value=SimpleNamespace(readiness_state="READY", reachable=True, error_code="", latency_ms=1))
    monkeypatch.setattr("app.services.provider_adapters.resolve_provider_adapter",
                        lambda *args: SimpleNamespace(probe=probe))
    rows = (await runtime_status(probe=False))["local_providers"]
    assert [r["capabilities"] for r in rows] == [["image"], ["video"]]
    assert all(r["models"][0]["readiness"] == "NOT_PROBED" for r in rows)
    probe.assert_not_awaited()
    rows = (await runtime_status(probe=True))["local_providers"]
    assert [call.args[0].provider_id for call in probe.await_args_list] == [ch.id for ch in channels]
    assert all(r["models"][0]["readiness"] == "READY" for r in rows)
