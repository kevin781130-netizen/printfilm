"""Optional TokenFree compatibility gateway; other providers keep independent credentials."""

from __future__ import annotations

from typing import Any

from app.schemas_routing import SystemModelChannel

TOKENFREE_CHANNEL_ID = "tokenfree"
TOKENFREE_CHANNEL_NAME = "TokenFree New API"
# New API OpenAI 兼容根路径（/channels 是控制台，不是接口）
TOKENFREE_BASE_URL = "https://www.tokenfree.com/v1"
TOKENFREE_CONSOLE_URL = "https://www.tokenfree.com/channels"
DEFAULT_ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
# New API 内部额度：500000 quota = 1 USD
TOKENFREE_QUOTA_PER_USD = 500_000


def tokenfree_site_origin(base_url: str | None = None) -> str:
    """把 /v1 兼容根路径收成站点 origin，供 /api/* 与 dashboard 计费用。"""
    raw = (base_url or TOKENFREE_BASE_URL).strip().rstrip("/")
    if raw.endswith("/v1"):
        return raw[: -len("/v1")].rstrip("/")
    return raw


def resolve_tokenfree_api_key() -> str:
    """优先渠道 Key，其次运行时 overlay / 环境变量。"""
    try:
        from app.services.model_settings import get_routing_snapshot

        channels = get_routing_snapshot().channels
    except Exception:  # noqa: BLE001
        channels = []
    for channel in channels:
        if channel.id == TOKENFREE_CHANNEL_ID and (channel.api_key or "").strip():
            return (channel.api_key or "").strip()
    from app.config import get_settings

    s = get_settings()
    key = (s.tokenfree_api_key or "").strip()
    if key:
        return key
    if "tokenfree.com" in (s.openai_base_url or "").lower():
        return (s.openai_api_key or "").strip()
    if "tokenfree.com" in (s.ark_base_url or "").lower():
        return (s.ark_api_key or "").strip()
    return ""


def locked_tokenfree_channel(
    *,
    api_key: str = "",
    has_api_key: bool | None = None,
    models: list[str] | None = None,
    enabled: bool = True,
) -> SystemModelChannel:
    """构造不可改 Base URL / 协议的唯一渠道。"""
    key = (api_key or "").strip()
    return SystemModelChannel(
        id=TOKENFREE_CHANNEL_ID,
        name=TOKENFREE_CHANNEL_NAME,
        base_url=TOKENFREE_BASE_URL,
        api_key=key,
        has_api_key=bool(key) if has_api_key is None else bool(has_api_key),
        api_format="openai",
        protocol="auto",
        models=list(dict.fromkeys(m.strip() for m in (models or []) if m and m.strip())),
        enabled=enabled,
        sort_order=0,
    )


def pick_migratable_api_key(channels: list[SystemModelChannel]) -> str:
    """只迁 TokenFree 渠道或 base_url 含 tokenfree.com 的 Key，避免把 Moonshot/方舟 Key 写进去。"""
    for channel in channels:
        if channel.id == TOKENFREE_CHANNEL_ID and (channel.api_key or "").strip():
            return (channel.api_key or "").strip()
    for channel in channels:
        key = (channel.api_key or "").strip()
        base = (channel.base_url or "").strip().lower()
        if key and "tokenfree.com" in base:
            return key
    return ""


def apply_tokenfree_flat_overlay(flat: dict[str, Any], channels: list[SystemModelChannel]) -> dict[str, Any]:
    """Expose TokenFree to legacy media calls only when no independent Ark key is configured."""
    channel = next((item for item in channels if item.id == TOKENFREE_CHANNEL_ID), None)
    if channel is None:
        return flat
    key = (channel.api_key or "").strip()
    if not key:
        return flat
    out = dict(flat)
    ark_key = (out.get("ark_api_key") or "").strip()
    ark_base = (out.get("ark_base_url") or "").strip().rstrip("/")
    if not ark_key and ark_base in {"", DEFAULT_ARK_BASE_URL, TOKENFREE_BASE_URL}:
        out["ark_base_url"] = TOKENFREE_BASE_URL
        out["ark_api_key"] = key
    # Never rewrite OpenAI-compatible text credentials or endpoint.
    return out
