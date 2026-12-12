"""MODEL-02 observation-only contract tests."""
import json
from types import SimpleNamespace

import pytest

from app.services import model_selection_evidence as evidence
from app.services.model_selection_policy import ModelEvidence, select_model
from app.services.provider_adapters import ProviderProbeResult, ProviderCapabilities

KEY = ("wan", "local-video", "wan-upstream")


def test_catalog_lists_lora_without_making_it_selectable(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"schema_version": 1, "files": [{
        "path": "Components/LoRA/style.safetensors", "category": "Components/LoRA",
        "size_bytes": 42, "status": "ADAPTER_REQUIRED", "error": "C:/private/path",
    }]}))
    result = evidence.read_library_inventory(path)
    assert result["status"] == "SNAPSHOT_AVAILABLE"
    item = result["items"][0]
    assert item["name"] == "style.safetensors"
    assert item["selectable"] is False
    assert item["runtime_compatibility"] == "NOT_VERIFIED"
    assert "C:/private/path" not in str(result)
    assert "path" not in item


@pytest.mark.parametrize("bad", ["../secret.gguf", "C:/secret.gguf", "LLM/../../secret.gguf",
                                 "LLM\\secret.gguf", "/LLM/secret.gguf", "LLM//secret.gguf"])
def test_catalog_rejects_unsafe_paths(tmp_path, bad):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"schema_version": 1, "files": [{
        "path": bad, "category": "LLM", "size_bytes": 1, "status": "DETECTED",
    }]}))
    assert evidence.read_library_inventory(path)["items"] == []


def test_catalog_missing_and_oversize(tmp_path):
    assert evidence.read_library_inventory(None)["status"] == "CATALOG_NOT_CONFIGURED"
    path = tmp_path / "catalog.json"
    assert evidence.read_library_inventory(path)["status"] == "CATALOG_MISSING"
    path.write_bytes(b"x" * 1_048_577)
    assert evidence.read_library_inventory(path)["status"] == "CATALOG_INVALID_OR_UNREADABLE"


@pytest.mark.asyncio
async def test_scan_is_explicit_and_gpu_telemetry_is_not_a_budget(monkeypatch):
    monkeypatch.setattr(evidence, "get_settings",
                        lambda: SimpleNamespace(local_text_catalog_file=None))
    monkeypatch.setattr(evidence, "query_nvidia_smi",
                        lambda: {"available": True, "memory_total_mib": 32000, "memory_used_mib": 2000})
    calls = []
    monkeypatch.setattr(evidence, "scan_configured_model_packs",
                        lambda: calls.append(True) or {"packs": []})
    result = await evidence.inspect_configured_library()
    assert result["pack_discovery"] is None and calls == []
    assert result["gpu_observation"]["usable_workload_budget_mib"] is None
    assert (await evidence.inspect_configured_library(scan_packs=True))["pack_discovery"] == {"packs": []}
    assert calls == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_probe_exact_authorized_local_only(monkeypatch, listed):
    def route(key, url):
        return SimpleNamespace(logical_model_id=key[0], channel_id=key[1],
                               upstream_model=key[2], base_url=url, protocol="openai",
                               api_format="openai", api_key="secret")
    cloud = ("cloud", "remote", "cloud-upstream")
    denied = ("denied", "local-video", "denied-upstream")
    monkeypatch.setattr(evidence, "configured_recommendation_routes", lambda _: {
        KEY: route(KEY, "http://127.0.0.1:8090/v1"),
        cloud: route(cloud, "https://example.com/v1"),
        denied: route(denied, "http://127.0.0.1:8090/v1"),
    })
    calls = []
    class Adapter:
        def capabilities(self, conn, model):
            return ProviderCapabilities(frozenset({"video"}))
        async def probe(self, conn):
            calls.append(conn.upstream_model)
            return ProviderProbeResult(
                reachable=True, authenticated=True, model_found=True,
                readiness_state="AVAILABLE",
                available_models=(conn.upstream_model if listed else "another-model",),
            )
    monkeypatch.setattr(evidence, "resolve_provider_adapter", lambda *args: Adapter())
    observed = await evidence.observe_local_routes("video", authorized_routes=frozenset({KEY, cloud}))
    assert calls == [KEY[2]]
    assert set(observed) == {KEY}
    assert observed[KEY].model_listed is listed
    assert "secret" not in repr(observed)


def test_listing_never_creates_accepted_workload():
    observations = {KEY: evidence.RouteObservation(True, True, "AVAILABLE")}
    facts = evidence.narrow_workload_evidence(observations, {}, workload_key="i2v")
    assert facts[KEY].required_vram_mib is None
    assert not facts[KEY].components_complete
    assert not facts[KEY].ready
    assert select_model((KEY,), facts, mode="i2v", workload_key="i2v").selected is None


def test_live_failure_revokes_previously_accepted_ready():
    accepted = {KEY: ModelEvidence(workload_key="i2v", authorized=True,
                                   adapter_verified=True, ready=True)}
    facts = evidence.narrow_workload_evidence(
        {KEY: evidence.RouteObservation(True, False, "UNAVAILABLE")}, accepted, workload_key="i2v")
    assert not facts[KEY].ready
    stale = evidence.narrow_workload_evidence(
        {KEY: evidence.RouteObservation(True, True, "AVAILABLE")}, accepted, workload_key="other")
    assert not stale[KEY].ready


@pytest.mark.asyncio
async def test_no_probe_without_exact_local_authorization(monkeypatch):
    async def probe(capability, *, authorized_routes):
        assert not authorized_routes
        return {}
    monkeypatch.setattr(evidence, "observe_local_routes", probe)
    from app.services import logical_model_router as router
    monkeypatch.setattr(router, "configured_recommendation_routes", lambda capability: {KEY: None})
    result = await evidence.recommend_observed_local(
        "video", {KEY: ModelEvidence(local=True, workload_key="w", modes=frozenset({"i2v"}))},
        mode="i2v", workload_key="w")
    assert result.selected is None
