"""Pure admission ranking policy, not a provider, scheduler or inference engine.

Inspired by LocalAI SelectVariant's filter-before-rank design. All evidence
must be produced by trusted server-side collectors for this exact workload.
No API accepts these evidence objects from end users.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Literal, Mapping

RouteKey = tuple[str, str, str]  # logical model, channel, upstream model
Preference = Literal["quality", "balanced", "speed"]


@dataclass(frozen=True)
class ModelEvidence:
    modes: frozenset[str] = frozenset()
    authorized: bool = False
    adapter_verified: bool = False
    components_complete: bool = False
    ready: bool = False
    local: bool = False
    remote: bool = False
    required_vram_mib: int | None = None
    # The budget is the verified usable budget after any permitted handoff,
    # not the model file size or the GPU's advertised total.
    usable_vram_mib: int | None = None
    compatible_lora_ids: frozenset[str] = frozenset()
    max_loras: int = 0
    workload_key: str = ""
    quality_score: float | None = None  # higher is better, same benchmark
    latency_ms: float | None = None    # lower is better, same benchmark
    benchmark_key: str = ""


@dataclass(frozen=True)
class ModelSelection:
    selected: RouteKey | None
    reason: str
    rejected: tuple[tuple[RouteKey, str], ...]


def _memory(value: int | None) -> bool:
    return type(value) is int and value > 0


def _metric(value: float | None) -> bool:
    return type(value) in (int, float) and isfinite(value)


def select_model(
    routes: tuple[RouteKey, ...],
    evidence: Mapping[RouteKey, ModelEvidence],
    *,
    mode: str,
    workload_key: str,
    preference: Preference = "balanced",
    allow_remote: bool = False,
    required_loras: tuple[str, ...] = (),
) -> ModelSelection:
    if preference not in ("quality", "balanced", "speed"):
        raise ValueError("UNKNOWN_SELECTION_PREFERENCE")
    if not mode or not workload_key:
        raise ValueError("WORKLOAD_REQUIRED")
    if len(set(required_loras)) != len(required_loras) or any(not x for x in required_loras):
        raise ValueError("INVALID_LORA_SELECTION")
    eligible: list[tuple[RouteKey, ModelEvidence]] = []
    rejected: list[tuple[RouteKey, str]] = []
    for key in sorted(set(routes)):
        item = evidence.get(key)
        reason = ""
        if item is None or item.workload_key != workload_key:
            reason = "MISSING_OR_MISMATCHED_EVIDENCE"
        elif item.authorized is not True:
            reason = "NOT_AUTHORIZED"
        elif mode not in item.modes:
            reason = "MODE_UNSUPPORTED"
        elif item.adapter_verified is not True:
            reason = "ADAPTER_REQUIRED"
        elif item.components_complete is not True:
            reason = "MISSING_OR_UNVERIFIED_COMPONENTS"
        elif item.ready is not True:
            reason = "MODEL_NOT_READY"
        elif item.local is True and item.remote is False:
            if not _memory(item.required_vram_mib) or not _memory(item.usable_vram_mib):
                reason = "VRAM_UNKNOWN"
            elif item.required_vram_mib > item.usable_vram_mib:
                reason = "VRAM_INSUFFICIENT"
        elif item.remote is True and item.local is False:
            if allow_remote is not True:
                reason = "REMOTE_NOT_ALLOWED"
        else:
            reason = "LOCATION_UNVERIFIED"
        if not reason and required_loras:
            if (type(item.max_loras) is not int or len(required_loras) > item.max_loras
                    or not set(required_loras).issubset(item.compatible_lora_ids)):
                reason = "LORA_INCOMPATIBLE_OR_UNSUPPORTED"
        if reason:
            rejected.append((key, reason))
        else:
            eligible.append((key, item))
    if not eligible:
        return ModelSelection(None, "NO_ELIGIBLE_MODEL", tuple(rejected))

    # A quality score or latency from a different benchmark is not comparable.
    # Only rank by metrics if all eligible candidates have comparable evidence.
    benchmarks = {item.benchmark_key for _, item in eligible}
    comparable = len(benchmarks) == 1 and "" not in benchmarks
    quality = comparable and all(_metric(item.quality_score) for _, item in eligible)
    speed = comparable and all(_metric(item.latency_ms) and item.latency_ms > 0
                               for _, item in eligible)
    if preference == "quality" and quality:
        selected = min(eligible, key=lambda pair: (-pair[1].quality_score, pair[0]))[0]
        reason = "MEASURED_QUALITY"
    elif preference == "speed" and speed:
        selected = min(eligible, key=lambda pair: (pair[1].latency_ms, pair[0]))[0]
        reason = "MEASURED_SPEED"
    elif preference == "balanced" and quality and speed:
        q = sorted({item.quality_score for _, item in eligible}, reverse=True)
        s = sorted({item.latency_ms for _, item in eligible})
        selected = min(eligible, key=lambda pair: (
            q.index(pair[1].quality_score) + s.index(pair[1].latency_ms), pair[0]))[0]
        reason = "MEASURED_BALANCED_ORDINAL_RANK"
    else:
        # Stable choice, explicitly not a claim of quality or speed superiority.
        selected = eligible[0][0]
        reason = "ELIGIBLE_STABLE_ORDER_UNBENCHMARKED"
    return ModelSelection(selected, reason, tuple(rejected))
