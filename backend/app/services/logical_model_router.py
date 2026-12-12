"""Resolve logical model requests to concrete upstream channels."""

from __future__ import annotations

from typing import Mapping

from app.services.model_selection_policy import (
    ModelEvidence, ModelSelection, Preference, RouteKey, select_model,
)

from app.schemas_routing import DefaultModels, LogicalModel, LogicalModelCapability, ResolvedModelRoute, SystemModelChannel
from app.services.model_routing_config import (
    channel_connection_ready,
    channel_supports_model,
    infer_model_capability,
)
from app.services.model_settings import get_routing_snapshot
from app.services.model_availability import (
    canonical_model_key, direct_binding_enabled, has_managed_models,
    is_managed_model, is_model_enabled,
)


# 解析某逻辑模型的可用路由
def _routes_for_logical_model(
    logical: LogicalModel,
    capability: LogicalModelCapability,
    channels: list[SystemModelChannel],
    *,
    preferred_channel_id: str = "",
) -> list[ResolvedModelRoute]:
    if not logical.enabled:
        return []
    bindings = sorted(
        [binding for binding in logical.bindings if binding.enabled],
        key=lambda binding: (
            0 if preferred_channel_id and binding.channel_id == preferred_channel_id else 1,
            binding.priority,
            -(binding.weight or 100),
            binding.id,
        ),
    )
    routes: list[ResolvedModelRoute] = []
    for binding in bindings:
        channel = next((item for item in channels if item.id == binding.channel_id), None)
        if not channel or not channel_connection_ready(channel):
            continue
        if not channel_supports_model(channel, binding.upstream_model):
            continue
        route = _build_route(capability, logical.id, binding.upstream_model, channel)
        if route:
            routes.append(route)
    return routes


# 解析逻辑模型到运行时路由（含 failover 候选列表）
def _resolve_logical_model_candidates(
    capability: LogicalModelCapability,
    requested_model_id: str,
    *,
    preferred_channel_id: str = "",
) -> list[ResolvedModelRoute]:
    """Resolve exact text provider selections; media/text must not silently change models."""
    snapshot = get_routing_snapshot()
    requested = (requested_model_id or "").strip()
    if capability == "text":
        from app.services.local_text import LOCAL_TEXT_CHANNEL_ID, universal_text_active
        if universal_text_active():
            # Exact logical selection: local by default, cloud only when explicitly
            # selected (or when it is the sole configured text provider).
            selected = requested or snapshot.default_models.text_model
            logical = next((m for m in snapshot.logical_models
                            if m.enabled and m.capability == "text" and m.id == selected), None)
            if logical is None:
                return []
            local_binding = next((binding for binding in logical.bindings
                                  if binding.enabled and binding.channel_id == LOCAL_TEXT_CHANNEL_ID), None)
            if local_binding is not None:
                if preferred_channel_id and preferred_channel_id != LOCAL_TEXT_CHANNEL_ID:
                    return []
                channel = next((c for c in snapshot.channels if c.id == LOCAL_TEXT_CHANNEL_ID), None)
                if channel is None or not channel.enabled or local_binding.upstream_model not in channel.models:
                    return []
                route = _build_route(capability, logical.id, local_binding.upstream_model,
                                     channel, allow_unauthenticated=True)
                return [route] if route else []
            routes = _routes_for_logical_model(logical, capability, snapshot.channels,
                                               preferred_channel_id=preferred_channel_id)
            return [route for route in routes if not preferred_channel_id or route.channel_id == preferred_channel_id]
    if not requested:
        requested = _default_model_id(snapshot.default_models, capability)
        if not requested and has_managed_models(capability, snapshot.logical_models):
            return []
    if requested and not is_model_enabled(capability, requested, snapshot.logical_models):
        return []

    if requested:
        logical = next(
            (
                model
                for model in snapshot.logical_models
                if model.enabled
                and model.capability == capability
                and canonical_model_key(capability, model.id) == canonical_model_key(capability, requested)
            ),
            None,
        )
        if logical:
            routes = _routes_for_logical_model(
                logical,
                capability,
                snapshot.channels,
                preferred_channel_id=preferred_channel_id,
            )
            if routes:
                return routes
        else:
            # Custom logical names may bind a known upstream alias (for example Qwen/Omni).
            key = canonical_model_key(capability, requested)
            matching_models = [
                model for model in snapshot.logical_models
                if model.enabled and model.capability == capability
                and any(binding.enabled and canonical_model_key(capability, binding.upstream_model) == key
                        for binding in model.bindings)
            ]
            # A raw upstream ID shared by multiple provider-scoped text models
            # is ambiguous. Require the caller to select the provider-scoped ID.
            if capability == "text" and len(matching_models) > 1:
                return []
            routes = []
            for model in matching_models:
                routes.extend(route for route in _routes_for_logical_model(
                    model, capability, snapshot.channels, preferred_channel_id=preferred_channel_id,
                ) if canonical_model_key(capability, route.upstream_model) == key)
            if routes:
                return routes

    # 用户点名的上游模型在渠道清单里时，不要静默换成同能力的另一个逻辑模型
    if requested:
        direct = _direct_channel_routes(
            capability,
            requested,
            snapshot.channels,
            logical_models=snapshot.logical_models,
            preferred_channel_id=preferred_channel_id,
        )
        if direct:
            return direct

    if requested and is_managed_model(capability, requested, snapshot.logical_models):
        return []
    if requested and capability == "text":
        # A misspelled or stale text model must not silently switch provider/model.
        return []

    # Media compatibility fallback only; text model selection is always explicit.
    if capability in {"image", "video"}:
        # Media requests never switch model, including when the requested route is unavailable.
        return []
    for model in snapshot.logical_models:
        if not model.enabled or model.capability != capability:
            continue
        if requested and model.id.lower() == requested.lower():
            continue
        routes = _routes_for_logical_model(
            model,
            capability,
            snapshot.channels,
            preferred_channel_id=preferred_channel_id,
        )
        if routes:
            return routes

    if snapshot.logical_models:
        return []

    if not requested:
        return []
    return _direct_channel_routes(
        capability,
        requested,
        snapshot.channels,
        logical_models=snapshot.logical_models,
        preferred_channel_id=preferred_channel_id,
    )


def _direct_channel_routes(
    capability: LogicalModelCapability,
    requested: str,
    channels: list[SystemModelChannel],
    *,
    logical_models: list[LogicalModel] | None = None,
    preferred_channel_id: str = "",
) -> list[ResolvedModelRoute]:
    """按渠道 models 清单精确匹配用户点名的上游模型。"""
    ordered = list(channels)
    if preferred_channel_id:
        ordered = [
            *([item for item in channels if item.id == preferred_channel_id]),
            *[item for item in channels if item.id != preferred_channel_id],
        ]
    routes: list[ResolvedModelRoute] = []
    for channel in ordered:
        if not direct_binding_enabled(capability, requested, channel.id, logical_models or []):
            continue
        if not channel.enabled or not channel_connection_ready(channel):
            continue
        if not channel_supports_model(channel, requested):
            continue
        # TokenFree 渠道 protocol=openai；能力靠价目 tags + 名字推断，不再整渠道路径当 text
        if infer_model_capability(requested) != capability:
            continue
        route = _build_route(capability, requested, requested, channel)
        if route:
            routes.append(route)
    return routes


# 解析首选逻辑模型路由
def resolve_logical_model_candidates(capability: LogicalModelCapability, requested_model_id: str,
                                     *, preferred_channel_id: str = "") -> list[ResolvedModelRoute]:
    from app.services.effective_compute import route_allowed
    snapshot = get_routing_snapshot()
    return [route for route in _resolve_logical_model_candidates(capability, requested_model_id,
            preferred_channel_id=preferred_channel_id) if route_allowed(snapshot, capability, route)]


def resolve_logical_model(
    capability: LogicalModelCapability,
    requested_model_id: str,
    *,
    preferred_channel_id: str = "",
) -> ResolvedModelRoute | None:
    candidates = resolve_logical_model_candidates(
        capability,
        requested_model_id,
        preferred_channel_id=preferred_channel_id,
    )
    return candidates[0] if candidates else None


# 将前端 alias 映射为逻辑模型 ID
def resolve_logical_model_id(
    capability: LogicalModelCapability,
    model_id: str | None,
) -> str:
    raw = (model_id or "").strip()
    aliases = _capability_aliases(capability)
    if not raw:
        snapshot = get_routing_snapshot()
        return _default_model_id(snapshot.default_models, capability) or raw
    return aliases.get(raw.lower(), raw)


# 解析上游 endpoint（兼容旧 alias 逻辑）
def resolve_upstream_model(
    capability: LogicalModelCapability,
    model_id: str | None,
) -> str:
    if capability in {"image", "video"}:
        from app.services.media_models.runtime import current_snapshot, operation_for, restore_route

        if current_snapshot.get():
            operation = operation_for(capability, model=model_id)
            if operation:
                return restore_route(operation["route"]).upstream_model
    snapshot = get_routing_snapshot()
    if model_id and not is_model_enabled(capability, model_id, snapshot.logical_models):
        raise ValueError(f"model: {model_id} 已停用")
    logical_id = resolve_logical_model_id(capability, model_id)
    if not logical_id and has_managed_models(capability, snapshot.logical_models):
        raise ValueError(f"model: 未配置可用的默认{capability}模型")
    if logical_id and not is_model_enabled(capability, logical_id, snapshot.logical_models):
        raise ValueError(f"model: {logical_id} 已停用")
    route = resolve_logical_model(capability, logical_id)
    if route:
        return route.upstream_model
    from app.services.effective_compute import source_for
    expected_source = source_for(snapshot, capability)
    if expected_source == "unconfigured" and capability == "text" and model_id:
        raise ValueError(f"model: {logical_id} 不符合有效运算来源；不会自动切换 Provider")
    if expected_source and expected_source != "unconfigured":
        raise ValueError(f"model: {logical_id or '(default)'} 不存在、离线或不符合有效运算来源；不会自动切换 Provider")
    if capability == "text":
        from app.services.local_text import universal_text_active
        if universal_text_active():
            raise ValueError(f"model: {logical_id} has no explicitly configured text route")
        if model_id and has_managed_models("text", snapshot.logical_models):
            raise ValueError(f"model: {logical_id} is not a configured text model")
        has_explicit_text_provider = any(
            channel.enabled and channel.advanced_config
            and "text" in channel.advanced_config.supported_capabilities
            for channel in snapshot.channels
        )
        if has_explicit_text_provider:
            raise ValueError("no registered model route for the configured text providers")
    if is_managed_model(capability, logical_id, snapshot.logical_models):
        raise ValueError(f"model: {logical_id} 没有启用的可用渠道绑定")
    fallback = _legacy_upstream_fallback(capability, model_id, snapshot.default_models)
    if fallback:
        return fallback
    from app.config import get_settings

    settings = get_settings()
    if capability == "text":
        return settings.model_llm
    if capability == "image":
        return settings.model_image
    if capability == "video":
        return settings.model_video
    return settings.model_audio


def _build_route(
    capability: LogicalModelCapability,
    logical_model_id: str,
    upstream_model: str,
    channel: SystemModelChannel,
    *, allow_unauthenticated: bool = False,
) -> ResolvedModelRoute | None:
    from app.services.local_text import loopback_request
    allow_unauthenticated = allow_unauthenticated or loopback_request(channel.base_url)
    api_key = channel.api_key or ""
    if not api_key and not allow_unauthenticated:
        return None
    protocol = channel.protocol if channel.protocol != "auto" else _auto_protocol(channel, upstream_model)
    return ResolvedModelRoute(
        capability=capability,
        logical_model_id=logical_model_id,
        upstream_model=upstream_model,
        channel_id=channel.id,
        channel_name=channel.name,
        base_url=(channel.base_url or "").rstrip("/"),
        api_key=api_key,
        protocol=protocol,
        api_format=channel.api_format,
    )


def _auto_protocol(channel: SystemModelChannel, upstream_model: str) -> str:
    """未写明协议时按 OpenAI 兼容处理，不再回落方舟原生。"""
    del upstream_model
    explicit = (channel.protocol or "auto").lower()
    if explicit not in {"", "auto"}:
        return explicit
    return "openai"


def _default_model_id(defaults: DefaultModels, capability: LogicalModelCapability) -> str:
    if capability == "text":
        return defaults.text_model
    if capability == "image":
        return defaults.image_model
    if capability == "video":
        return defaults.video_model
    return defaults.audio_model


def _capability_aliases(capability: LogicalModelCapability) -> dict[str, str]:
    if capability == "image":
        # 旧 UI 别名 → TokenFree 价目真实 id（逻辑模型与上游同名，不做换绑）
        return {
            "seedream-5.0": "seedream-5.0",
            "seedream-5": "seedream-5.0",
            "5.0": "seedream-5-0-pro",
            "seedream-4.5": "seedream-4-5",
            "seedream-4": "seedream-4-5",
            "4.5": "seedream-4-5",
        }
    if capability == "video":
        return {
            "seedance-2.5": "seedance-2.5",
            "seedance-2-5": "seedance-2.5",
            "seedance-2.0": "seedance-2.0",
            "seedance-2-0": "seedance-2.0",
            "seedance-2": "seedance-2.0",
            "seedance-2.0-mini": "seedance-2.0",
            "seedance-2-0-mini": "seedance-2.0",
            "doubao-seedance-2-0-mini-260615": "seedance-2.0",
            "seedance-2.0-fast": "seedance-2.0-fast",
            "seedance-2-0-fast": "seedance-2.0-fast",
            "seedance-1.5": "seedance-2.0",
            "seedance-1": "seedance-2.0",
        }
    return {}


def _legacy_upstream_fallback(
    capability: LogicalModelCapability,
    model_id: str | None,
    defaults: DefaultModels,
) -> str:
    from app.config import get_settings

    settings = get_settings()
    raw = (model_id or "").strip()
    if capability == "image":
        mid = raw.lower()
        if mid in {"", "5.0"}:
            route = resolve_logical_model("image", defaults.image_model or "seedream-5-0-pro")
            return route.upstream_model if route else settings.model_image
        if mid in {"seedream-5.0", "seedream-5"}:
            route = resolve_logical_model("image", "seedream-5.0")
            return route.upstream_model if route else "seedream-5.0"
        if mid in {"seedream-4.5", "seedream-4", "4.5"}:
            route = resolve_logical_model("image", "seedream-4-5")
            return route.upstream_model if route else ((settings.model_image_45 or "").strip() or settings.model_image)
        return raw or settings.model_image
    if capability == "video":
        aliases = _capability_aliases("video")
        logical = aliases.get(raw.lower(), raw) if raw else defaults.video_model
        route = resolve_logical_model("video", logical or defaults.video_model)
        if route:
            return route.upstream_model
        if logical in {"seedance-2", "seedance-2.0", "seedance-2-0"}:
            from app.services.tokenfree_pricing import canonicalize_channel_model_id

            return canonicalize_channel_model_id(
                (settings.model_video_2 or "").strip() or settings.model_video
            )
        from app.services.tokenfree_pricing import canonicalize_channel_model_id

        return canonicalize_channel_model_id(
            settings.model_video or (settings.model_video_2 or "").strip()
        )
    return raw


def recommend_logical_model(
    capability: LogicalModelCapability,
    evidence: "Mapping[RouteKey, ModelEvidence]",
    *,
    mode: str,
    workload_key: str,
    preference: "Preference" = "balanced",
    allow_remote: bool = False,
    required_loras: tuple[str, ...] = (),
) -> "ModelSelection":
    """Opt-in server-side recommendation; does not alter manual routing or dispatch.

    Use the existing enabled logical-model/channel resolver. Only exact
    configured model/channel/upstream identities may enter selection.
    The caller must collect current trusted evidence and revalidate on admission.
    """
    routes = configured_recommendation_routes(capability)
    return select_model(
        tuple(routes), evidence, mode=mode, workload_key=workload_key,
        preference=preference, allow_remote=allow_remote, required_loras=required_loras,
    )


def configured_recommendation_routes(
    capability: LogicalModelCapability,
) -> dict[RouteKey, ResolvedModelRoute]:
    """Internal exact route identities shared by observation and recommendation."""
    snapshot = get_routing_snapshot()
    routes: dict[RouteKey, ResolvedModelRoute] = {}
    for logical in snapshot.logical_models:
        if not logical.enabled or logical.capability != capability:
            continue
        for route in resolve_logical_model_candidates(capability, logical.id):
            if route.logical_model_id == logical.id and route.capability == capability:
                key = (route.logical_model_id, route.channel_id, route.upstream_model)
                routes[key] = route
    return routes
