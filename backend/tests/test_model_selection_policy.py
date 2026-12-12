"""MODEL-01 pure policy regression; no GPU or external provider required."""
from dataclasses import replace

import pytest

from app.services.model_selection_policy import ModelEvidence, select_model

A = ("a", "local", "upstream-a")
B = ("b", "local", "upstream-b")
GOOD = ModelEvidence(
    modes=frozenset({"i2v"}), authorized=True, adapter_verified=True,
    components_complete=True, ready=True, local=True,
    required_vram_mib=12000, usable_vram_mib=24000,
    compatible_lora_ids=frozenset({"style"}), max_loras=1,
    workload_key="i2v-480p-5s", benchmark_key="bench-v1",
    quality_score=0.8, latency_ms=1000,
)


def pick(evidence, routes=(A, B), **kwargs):
    return select_model(routes, evidence, mode="i2v", workload_key="i2v-480p-5s", **kwargs)


@pytest.mark.parametrize(("changes", "reason"), [
    ({"authorized": False}, "NOT_AUTHORIZED"),
    ({"modes": frozenset({"t2v"})}, "MODE_UNSUPPORTED"),
    ({"adapter_verified": False}, "ADAPTER_REQUIRED"),
    ({"components_complete": False}, "MISSING_OR_UNVERIFIED_COMPONENTS"),
    ({"ready": False}, "MODEL_NOT_READY"),
    ({"required_vram_mib": None}, "VRAM_UNKNOWN"),
    ({"usable_vram_mib": 0}, "VRAM_UNKNOWN"),
    ({"required_vram_mib": 25000}, "VRAM_INSUFFICIENT"),
    ({"workload_key": "other"}, "MISSING_OR_MISMATCHED_EVIDENCE"),
    ({"local": False}, "LOCATION_UNVERIFIED"),
    ({"local": False, "remote": True}, "REMOTE_NOT_ALLOWED"),
    ({"local": True, "remote": True}, "LOCATION_UNVERIFIED"),
])
def test_gate(changes, reason):
    result = pick({A: replace(GOOD, **changes)}, routes=(A,))
    assert result.selected is None
    assert result.rejected == ((A, reason),)


def test_lora_exact_match_and_limit():
    assert pick({A: GOOD}, required_loras=("style",)).selected == A
    assert pick({A: GOOD}, required_loras=("wrong",)).selected is None
    assert pick({A: replace(GOOD, max_loras=0)}, required_loras=("style",)).selected is None


def test_unregistered_evidence_cannot_add_route():
    assert pick({B: GOOD}, routes=(A,)).selected is None


def test_remote_only_with_explicit_permission():
    remote = replace(GOOD, local=False, remote=True, required_vram_mib=None, usable_vram_mib=None)
    assert pick({A: remote}, allow_remote=True).selected == A
    assert pick({A: remote}).selected is None


def test_quality_speed_and_deterministic_balanced():
    evidence = {A: GOOD, B: replace(GOOD, quality_score=0.9, latency_ms=2000)}
    assert pick(evidence, preference="quality").selected == B
    assert pick(evidence, preference="speed").selected == A
    assert pick(evidence, preference="balanced", routes=(B, A)).selected == A


def test_incomparable_benchmark_does_not_claim_quality():
    result = pick({A: GOOD, B: replace(GOOD, quality_score=1.0, benchmark_key="other")},
                  preference="quality")
    assert result.selected == A
    assert result.reason == "ELIGIBLE_STABLE_ORDER_UNBENCHMARKED"


def test_unknown_metrics_and_empty_routes():
    result = pick({A: replace(GOOD, quality_score=float("nan")), B: GOOD}, preference="quality")
    assert result.reason == "ELIGIBLE_STABLE_ORDER_UNBENCHMARKED"
    assert pick({}, routes=()).reason == "NO_ELIGIBLE_MODEL"


def test_invalid_preferences_and_duplicate_loras():
    with pytest.raises(ValueError, match="UNKNOWN_SELECTION_PREFERENCE"):
        pick({A: GOOD}, preference="other")
    with pytest.raises(ValueError, match="INVALID_LORA_SELECTION"):
        pick({A: GOOD}, required_loras=("style", "style"))


def test_router_only_uses_enabled_exact_configured_routes(monkeypatch):
    from types import SimpleNamespace
    from app.services import logical_model_router as router

    models = [
        SimpleNamespace(id="a", enabled=True, capability="video"),
        SimpleNamespace(id="b", enabled=False, capability="video"),
        SimpleNamespace(id="c", enabled=True, capability="image"),
    ]
    monkeypatch.setattr(router, "get_routing_snapshot",
                        lambda: SimpleNamespace(logical_models=models))
    monkeypatch.setattr(router, "resolve_logical_model_candidates",
                        lambda capability, model: [
                            SimpleNamespace(logical_model_id="a", channel_id="local",
                                            upstream_model="upstream-a", capability="video"),
                            SimpleNamespace(logical_model_id="b", channel_id="local",
                                            upstream_model="upstream-b", capability="video"),
                        ])
    result = router.recommend_logical_model(
        "video", {A: GOOD, B: replace(GOOD, quality_score=1.0)},
        mode="i2v", workload_key="i2v-480p-5s", preference="quality")
    assert result.selected == A
