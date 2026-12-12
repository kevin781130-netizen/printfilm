"""Synchronize and validate logical models against upstream channels."""

from __future__ import annotations

import re

from app.services.engine_channels import LOCAL_IMAGE_CHANNEL_IDS, LOCAL_VIDEO_CHANNEL_IDS
from app.schemas_routing import (
    DefaultModels,
    LogicalModel,
    LogicalModelBinding,
    LogicalModelCapability,
    SystemModelChannel,
)

CAPABILITY_DEFAULT_KEYS: dict[LogicalModelCapability, str] = {
    "text": "text_model",
    "image": "image_model",
    "video": "video_model",
    "audio": "audio_model",
}


# 规范化模型名用于比较
def normalize_model_name(value: str) -> str:
    return re.sub(r"\s+", "", (value or "").strip()).lower()


# 从模型名推断能力类型（优先 TokenFree 价目 tags / endpoints）
def infer_model_capability(model: str) -> LogicalModelCapability:
    mid = normalize_model_name(model)
    if not mid:
        return "text"
    try:
        from app.services.tokenfree_pricing import lookup_tokenfree_capability

        priced = lookup_tokenfree_capability(model)
        if priced in {"text", "image", "video", "audio"}:
            return priced  # type: ignore[return-value]
    except Exception:  # noqa: BLE001 — 价目未就绪时回退名字规则
        pass
    if (
        "tts" in mid
        or "text-to-speech" in mid
        or "text-to-dialogue" in mid
        or "elevenlabs" in mid
        or mid.startswith("zh_")
        or "speaker" in mid
        or mid.startswith("s_")
    ):
        return "audio"
    if (
        "seedance" in mid
        or "veo" in mid
        or "video" in mid
        or "i2v" in mid
        or "minimax-h" in mid
        or "hailuo" in mid
    ):
        return "video"
    if (
        "seedream" in mid
        or "nano-banana" in mid
        or "banana" in mid
        or "dream" in mid
        or mid.startswith("gpt-image")
        or "grok-imagine" in mid
        or "image" in mid
    ):
        return "image"
    return "text"


# 判断渠道是否具备连接信息
def channel_connection_ready(channel: SystemModelChannel) -> bool:
    if not channel.enabled or not channel.base_url:
        return False
    if (channel.api_key or '').strip().lower() in {'dummy', 'placeholder', 'your-api-key'}:
        return False
    if channel.has_api_key or bool(channel.api_key):
        return True
    from urllib.parse import urlsplit
    try:
        parsed = urlsplit(channel.base_url)
        return parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "::1", "localhost"} and not parsed.username and not parsed.password
    except ValueError:
        return False


# 判断渠道是否包含指定上游模型
def channel_supports_model(channel: SystemModelChannel, upstream_model: str) -> bool:
    from app.services.tokenfree_pricing import canonicalize_channel_model_id

    target = normalize_model_name(upstream_model)
    if not target:
        return False
    target_c = canonicalize_channel_model_id(target)
    return any(
        normalize_model_name(item) == target or canonicalize_channel_model_id(item) == target_c
        for item in channel.models
    )


# 解析渠道下单模型的能力
def resolve_channel_model_capability(channel: SystemModelChannel, upstream_model: str) -> LogicalModelCapability:
    protocol = (channel.protocol or "auto").lower()
    advanced = channel.advanced_config
    if advanced:
        mapped = next((value for key, value in advanced.model_capabilities.items()
                       if normalize_model_name(key) == normalize_model_name(upstream_model)), None)
        if mapped:
            return mapped
        if len(advanced.supported_capabilities) == 1:
            return advanced.supported_capabilities[0]
        if advanced.text_model and normalize_model_name(upstream_model) == normalize_model_name(advanced.text_model):
            return "text"
        if advanced.image_model and normalize_model_name(upstream_model) == normalize_model_name(advanced.image_model):
            return "image"
        if advanced.video_model and normalize_model_name(upstream_model) == normalize_model_name(advanced.video_model):
            return "video"
    # Explicit per-model metadata wins over ID heuristics for every protocol.
    if protocol in {"openai", "auto"}:
        return infer_model_capability(upstream_model)
    return infer_model_capability(upstream_model)


# 根据渠道列表同步逻辑模型
def synchronize_logical_models_with_channels(
    existing_models: list[LogicalModel],
    channels: list[SystemModelChannel],
) -> list[LogicalModel]:
    """Sync catalog without merging identical model IDs across providers.

    TokenFree keeps historical public model IDs. Other channels receive scoped
    logical IDs so selecting one provider never silently falls through to another.
    """
    # Local media model IDs are trusted only when the operator explicitly
    # creates the dedicated loopback channel and marks its capability.
    from app.services.media_models import register_local_video_strategy, register_localai_image_strategy
    for channel in channels:
        if channel.id in LOCAL_IMAGE_CHANNEL_IDS:
            for upstream_model in channel.models:
                if resolve_channel_model_capability(channel, upstream_model) == "image":
                    register_localai_image_strategy(upstream_model)
        elif channel.id in LOCAL_VIDEO_CHANNEL_IDS:
            for upstream_model in channel.models:
                if resolve_channel_model_capability(channel, upstream_model) == "video":
                    register_local_video_strategy(upstream_model)

    catalog: dict[str, dict] = {}
    for channel_index, channel in enumerate(channels):
        if not channel.enabled:
            continue
        for upstream_model in channel.models:
            raw = (upstream_model or "").strip()
            if not raw:
                continue
            model_key = normalize_model_name(raw)
            scoped_key = model_key if channel.id == "tokenfree" else f"{channel.id}::{model_key}"
            entry = catalog.get(scoped_key)
            if not entry:
                entry = {
                    "upstream_model": raw,
                    "capability": resolve_channel_model_capability(channel, raw),
                    "bindings": [],
                    "scope_channel_id": channel.id,
                }
                catalog[scoped_key] = entry
            if not any(item["channel"].id == channel.id for item in entry["bindings"]):
                entry["bindings"].append(
                    {"channel": channel, "channel_index": channel_index, "upstream_model": raw}
                )

    used_existing_ids: set[str] = set()
    used_model_ids: set[str] = set()
    result: list[LogicalModel] = []
    for scoped_key, catalog_model in sorted(catalog.items(), key=lambda item: item[0]):
        scope_channel_id = catalog_model["scope_channel_id"]
        upstream_key = normalize_model_name(catalog_model["upstream_model"])
        matching = [
            model for model in existing_models
            if any(binding.channel_id == scope_channel_id
                   and normalize_model_name(binding.upstream_model) == upstream_key
                   for binding in model.bindings)
        ]
        existing = next(
            (model for model in matching
             if model.id.lower() not in used_existing_ids
             and normalize_model_name(model.id) in {upstream_key, normalize_model_name(scoped_key.replace("::", ":"))}),
            None,
        ) or next((model for model in matching if model.id.lower() not in used_existing_ids), None)
        if existing:
            used_existing_ids.add(existing.id.lower())
        default_id = (
            catalog_model["upstream_model"] if scope_channel_id == "tokenfree"
            else f"{scope_channel_id}:{catalog_model['upstream_model']}"
        )
        logical_id = _unique_logical_model_id(existing.id if existing else default_id, used_model_ids)
        bindings: list[LogicalModelBinding] = []
        for item in catalog_model["bindings"]:
            channel: SystemModelChannel = item["channel"]
            upstream = item["upstream_model"]
            stored = _find_stored_binding(existing_models, channel.id, upstream)
            bindings.append(
                LogicalModelBinding(
                    id=(stored.id if stored else f"{channel.id}:{upstream}"),
                    channel_id=channel.id,
                    upstream_model=upstream,
                    enabled=stored.enabled if stored else True,
                    priority=stored.priority if stored else int(item["channel_index"]) + 1,
                    weight=stored.weight if stored else None,
                )
            )
        bindings.sort(key=lambda binding: (binding.priority, binding.id))
        catalog_cap = catalog_model["capability"]
        if existing and existing.capability == "text" and catalog_cap in {"image", "video", "audio"}:
            synced_cap = catalog_cap
        else:
            synced_cap = existing.capability if existing else catalog_cap
        result.append(
            LogicalModel(
                id=logical_id,
                name=(existing.name if existing and existing.name else catalog_model["upstream_model"]),
                capability=synced_cap,
                strategy_id=(
                    catalog_model["upstream_model"]
                    if (
                        (scope_channel_id in LOCAL_IMAGE_CHANNEL_IDS and catalog_cap == "image")
                        or (scope_channel_id in LOCAL_VIDEO_CHANNEL_IDS and catalog_cap == "video")
                    )
                    else existing.strategy_id if existing else None
                ),
                enabled=existing.enabled if existing else True,
                bindings=bindings,
            )
        )
    return result



# 规范化默认模型 ID
def normalize_default_models(
    defaults: DefaultModels | None,
    logical_models: list[LogicalModel],
    channels: list[SystemModelChannel],
) -> DefaultModels:
    raw = defaults or DefaultModels()
    normalized = DefaultModels()
    for capability, attr in CAPABILITY_DEFAULT_KEYS.items():
        model_id = getattr(raw, attr, "") or ""
        if model_id and is_logical_model_resolvable(logical_models, channels, capability, model_id):
            setattr(normalized, attr, model_id)
            continue
        fallback = next(
            (
                model
                for model in logical_models
                if model.enabled
                and model.capability == capability
                and is_logical_model_resolvable(logical_models, channels, capability, model.id)
            ),
            None,
        )
        setattr(normalized, attr, fallback.id if fallback else "")
    return normalized


# 判断逻辑模型是否可解析到可用渠道
def is_logical_model_resolvable(
    logical_models: list[LogicalModel],
    channels: list[SystemModelChannel],
    capability: LogicalModelCapability,
    model_id: str,
) -> bool:
    return resolve_logical_model_config(logical_models, channels, capability, model_id) is not None


# 解析单条逻辑模型配置
def resolve_logical_model_config(
    logical_models: list[LogicalModel],
    channels: list[SystemModelChannel],
    capability: LogicalModelCapability,
    model_id: str,
):
    requested = (model_id or "").strip()
    if not requested:
        return None
    logical = next(
        (
            model
            for model in logical_models
            if model.enabled
            and model.capability == capability
            and model.id.lower() == requested.lower()
        ),
        None,
    )
    if not logical:
        return None
    bindings = sorted(
        [binding for binding in logical.bindings if binding.enabled],
        key=lambda binding: (binding.priority, binding.id),
    )
    for binding in bindings:
        channel = next((item for item in channels if item.id == binding.channel_id), None)
        if not channel or not channel_connection_ready(channel):
            continue
        if not channel_supports_model(channel, binding.upstream_model):
            continue
        return {"logical_model": logical, "binding": binding, "channel": channel}
    return None


# 校验路由配置
def model_routing_validation_errors(
    logical_models: list[LogicalModel],
    channels: list[SystemModelChannel],
    defaults: DefaultModels,
) -> list[str]:
    errors: list[str] = []
    seen_ids: set[str] = set()
    channel_ids = {channel.id for channel in channels}
    for model in logical_models:
        key = (model.id or "").strip().lower()
        if not key:
            errors.append("逻辑模型 ID 不能为空")
        elif key in seen_ids:
            errors.append(f"逻辑模型 ID 重复：{model.id}")
        seen_ids.add(key)
        if not model.bindings:
            errors.append(f"逻辑模型 {model.name or model.id} 至少需要一个渠道绑定")
        binding_keys: set[str] = set()
        for binding in model.bindings:
            if model.capability in {"image", "video"}:
                from app.services.media_models import get_strategy
                try:
                    strategy = get_strategy(model.strategy_id or model.id)
                    if strategy.capability != model.capability or get_strategy(binding.upstream_model).model_id != strategy.model_id:
                        errors.append(f"逻辑模型 {model.id} 的渠道绑定必须匹配同款模型策略")
                except ValueError:
                    if model.strategy_id:
                        errors.append(f"逻辑模型 {model.id} 的策略或上游模型未注册")
            binding_key = f"{binding.channel_id}:{normalize_model_name(binding.upstream_model)}"
            if binding.channel_id not in channel_ids:
                errors.append(f"逻辑模型 {model.id} 引用了不存在的渠道 {binding.channel_id}")
            else:
                channel = next(item for item in channels if item.id == binding.channel_id)
                if not channel_supports_model(channel, binding.upstream_model):
                    errors.append(
                        f"渠道 {channel.name} 未启用上游模型 {binding.upstream_model}"
                    )
            if binding_key in binding_keys:
                errors.append(f"逻辑模型 {model.id} 存在重复绑定")
            binding_keys.add(binding_key)
    labels = {"text": "文本", "image": "图片", "video": "视频", "audio": "音频"}
    for capability, attr in CAPABILITY_DEFAULT_KEYS.items():
        model_id = getattr(defaults, attr, "") or ""
        if model_id and not is_logical_model_resolvable(logical_models, channels, capability, model_id):
            errors.append(f"默认{labels[capability]}模型不可解析：{model_id}")
    return list(dict.fromkeys(errors))


def _find_stored_binding(
    models: list[LogicalModel],
    channel_id: str,
    upstream_model: str,
) -> LogicalModelBinding | None:
    key = normalize_model_name(upstream_model)
    for model in models:
        for binding in model.bindings:
            if binding.channel_id == channel_id and normalize_model_name(binding.upstream_model) == key:
                return binding
    return None


def _unique_logical_model_id(value: str, used_ids: set[str]) -> str:
    base = (value or "model").strip() or "model"
    candidate = base
    suffix = 2
    while candidate.lower() in used_ids:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used_ids.add(candidate.lower())
    return candidate
