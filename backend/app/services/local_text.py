"""Trusted operator configuration for the first local text channel.

No database mutations, cross-channel credential reuse, or model guessing.
Media routing is deliberately unchanged in UNI-01B.
"""
from __future__ import annotations

import json
import logging
from urllib.parse import urlsplit

from app.schemas_routing import LogicalModel, LogicalModelBinding, SystemModelChannel

LOCAL_TEXT_CHANNEL_ID = "universal-local-text"
CLOUD_TEXT_CHANNEL_ID = "universal-cloud-text"
logger = logging.getLogger(__name__)


def _catalog_models(path) -> list[str]:
    if path is None:
        return []
    try:
        with path.open("rb") as stream:
            raw = stream.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ValueError("local model catalog is too large")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            raise ValueError("unsupported local model catalog schema")
        models = payload.get("text_models")
        if not isinstance(models, list) or len(models) > 1000:
            raise ValueError("invalid local text model list")
        if any(not isinstance(mid, str) or not mid.strip() or len(mid) > 122 or mid != mid.strip() or any(ord(c) < 32 for c in mid) for mid in models):
            raise ValueError("invalid local text model ID")
        if len({mid.casefold() for mid in models}) != len(models):
            raise ValueError("duplicate local text model IDs")
        return models
    except (OSError, UnicodeDecodeError, ValueError):
        logger.warning("Local model catalog unavailable or invalid; using explicitly configured model only")
        return []


def local_text_channel() -> SystemModelChannel | None:
    from app.config import get_settings

    settings = get_settings()
    if not settings.local_text_enabled:
        return None
    base = settings.local_text_base_url.strip().rstrip("/")
    try:
        url = urlsplit(base)
        port = url.port
        valid = (
            url.scheme in {"http", "https"}
            and url.hostname in {"127.0.0.1", "::1", "localhost"}
            and url.username is None and url.password is None
            and url.path == "/v1"
            and not url.query and not url.fragment
            and (port is None or 0 < port <= 65535)
            and not any(c.isspace() or ord(c) < 32 for c in base)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("LOCAL_TEXT_BASE_URL must be a loopback HTTP(S) /v1 endpoint")
    model = settings.local_text_model.strip()
    if not model or len(model) > 128 or any(ord(c) < 32 for c in model):
        raise ValueError("LOCAL_TEXT_MODEL must be the exact configured model ID (1–128 characters)")
    key = settings.local_text_api_key.strip()
    return SystemModelChannel(
        id=LOCAL_TEXT_CHANNEL_ID, name="Local text (LM Studio)",
        base_url=base, api_key=key, has_api_key=bool(key),
        protocol="openai", models=[model] + [mid for mid in _catalog_models(settings.local_text_catalog_file) if mid.casefold() != model.casefold()], enabled=True,
    )


def local_text_model(channel: SystemModelChannel) -> LogicalModel:
    model = channel.models[0]
    logical_id = f"cloud:{model}" if channel.id == CLOUD_TEXT_CHANNEL_ID else f"local:{model}"
    return LogicalModel(
        id=logical_id, name=logical_id, capability="text",
        bindings=[LogicalModelBinding(
            id=channel.id + ":" + model, channel_id=channel.id,
            upstream_model=model, priority=1,
        )],
    )


def channel_text_models(channel: SystemModelChannel) -> list[LogicalModel]:
    return [local_text_model(channel.model_copy(update={"models": [mid]})) for mid in channel.models]


def cloud_text_channel() -> SystemModelChannel | None:
    """Operator-configured, separate OpenAI-compatible cloud credentials."""
    from app.config import get_settings

    settings = get_settings()
    if not settings.cloud_text_enabled:
        return None
    base = settings.cloud_text_base_url.strip().rstrip("/")
    try:
        url = urlsplit(base)
        port = url.port
        valid = (
            url.scheme == "https" and bool(url.hostname)
            and url.username is None and url.password is None
            and not url.query and not url.fragment
            and (port is None or 0 < port <= 65535)
            and not any(c.isspace() or ord(c) < 32 for c in base)
            and "\\" not in base
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("CLOUD_TEXT_BASE_URL must be an explicit HTTPS API endpoint")
    model = settings.cloud_text_model.strip()
    key = settings.cloud_text_api_key.strip()
    if not model or len(model) > 122 or any(ord(c) < 32 for c in model):
        raise ValueError("CLOUD_TEXT_MODEL must be the exact configured upstream model ID")
    if not key or any(ord(c) < 32 for c in key):
        raise ValueError("CLOUD_TEXT_API_KEY must be configured separately")
    return SystemModelChannel(
        id=CLOUD_TEXT_CHANNEL_ID, name="Custom cloud text",
        base_url=base, api_key=key, has_api_key=True,
        protocol="openai", models=[model], enabled=True,
    )


def universal_text_active() -> bool:
    from app.config import get_settings
    settings = get_settings()
    return settings.local_text_enabled or settings.cloud_text_enabled


def configured_text_channels() -> list[SystemModelChannel]:
    return [channel for channel in (local_text_channel(), cloud_text_channel()) if channel is not None]


def loopback_request(url: str) -> bool:
    return urlsplit(url).hostname in {"127.0.0.1", "::1", "localhost"}
