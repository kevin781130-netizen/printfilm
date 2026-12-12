"""OpenAI-compatible local image generation adapter for LocalAI.

The adapter owns only HTTP protocol translation. PrintFilm retains routing,
task admission, billing, storage, and asset identity.
"""
from __future__ import annotations

import base64
import binascii
import ipaddress
import re
from collections.abc import Mapping
from time import monotonic
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.services.provider_adapters import (
    ProviderAdapter,
    ProviderCapabilities,
    ProviderConnection,
    ProviderDelivery,
    ProviderProbeResult,
    ProviderRequest,
    ProviderResult,
    ProviderSubmission,
)

from app.services.engine_channels import LOCALAI_IMAGE_CHANNEL_ID

MAX_IMAGE_BYTES = 32 * 1024 * 1024
_SIZE_RE = re.compile(r"^([0-9]{2,5})x([0-9]{2,5})$")


def _url(connection: ProviderConnection, suffix: str) -> str:
    return f"{connection.base_url.rstrip('/')}/{suffix.lstrip('/')}"


def _headers(connection: ProviderConnection) -> dict[str, str]:
    result = {"Content-Type": "application/json"}
    if connection.api_key:
        result["Authorization"] = f"Bearer {connection.api_key}"
    return result


def _client_options(connection: ProviderConnection) -> dict[str, Any]:
    host = urlsplit(connection.base_url).hostname or ""
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host.casefold() == "localhost"
    return {"trust_env": False} if local else {}


def _image_url(connection: ProviderConnection, value: str) -> str:
    raw = value.strip()
    if not raw:
        raise RuntimeError("Local image provider returned an empty image URL")
    if not urlsplit(raw).scheme:
        raw = urljoin(connection.base_url.rstrip("/") + "/", raw)
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise RuntimeError("Local image provider returned an unsafe image URL")
    return raw


def _image_asset(connection: ProviderConnection, item: Mapping[str, Any]):
    from app.services.provider_adapters import ProviderAsset

    raw_url = item.get("url")
    if isinstance(raw_url, str) and raw_url.strip():
        mime = str(item.get("mime_type") or "image/png").split(";", 1)[0].lower()
        if not mime.startswith("image/"):
            raise RuntimeError("Local image provider returned a non-image media type")
        return ProviderAsset(uri=_image_url(connection, raw_url), media_type=mime)

    encoded = item.get("b64_json")
    if isinstance(encoded, str) and encoded:
        if len(encoded) > (MAX_IMAGE_BYTES * 4 // 3) + 16:
            raise RuntimeError("Local image provider output exceeds the 32 MiB limit")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise RuntimeError("Local image provider returned invalid base64 image data") from None
        if not raw or len(raw) > MAX_IMAGE_BYTES:
            raise RuntimeError("Local image provider output is empty or exceeds the 32 MiB limit")
        return ProviderAsset(uri=f"data:image/png;base64,{encoded}", media_type="image/png")

    raise RuntimeError("Local image provider response contains neither url nor b64_json")


def _extract_model_ids(response: httpx.Response) -> tuple[tuple[str, ...], bool]:
    """Parse OpenAI-compatible /models payload into concrete model IDs; returns (ids, parse_ok)."""
    try:
        payload = response.json()
    except ValueError:
        return (), False
    if not isinstance(payload, Mapping):
        return (), False
    raw_items = payload.get("data")
    if raw_items is None and isinstance(payload.get("models"), list):
        raw_items = payload.get("models")
    if not isinstance(raw_items, list):
        return (), False
    ids: list[str] = []
    for item in raw_items:
        if isinstance(item, str) and item.strip():
            ids.append(item.strip())
        elif isinstance(item, Mapping):
            mid = item.get("id") or item.get("model") or item.get("name")
            if isinstance(mid, str) and mid.strip():
                ids.append(mid.strip())
    return tuple(dict.fromkeys(ids)), True


class OpenAICompatibleImageAdapter(ProviderAdapter):
    """Synchronous OpenAI Images API adapter; LocalAI is the first supported engine."""

    adapter_id = "openai-compatible.image.v1"
    protocols = ("openai",)
    api_formats = ("openai",)
    supported_capabilities = ("image",)

    async def probe(self, connection: ProviderConnection) -> ProviderProbeResult:
        started = monotonic()
        try:
            async with httpx.AsyncClient(timeout=15.0, **_client_options(connection)) as client:
                response = await client.get(_url(connection, "models"), headers=_headers(connection))
            code = response.status_code
            latency = round((monotonic() - started) * 1000, 1)
            if code in {401, 403}:
                return ProviderProbeResult(
                    reachable=True,
                    authenticated=False,
                    latency_ms=latency,
                    message=f"HTTP {code}",
                    error_code=f"HTTP_{code}",
                    readiness_state="UNAVAILABLE",
                    model_found=False,
                )
            if code >= 500:
                return ProviderProbeResult(
                    reachable=False,
                    authenticated=None,
                    latency_ms=latency,
                    message=f"HTTP {code}",
                    error_code=f"HTTP_{code}",
                    readiness_state="EXTERNAL_BLOCKED",
                    model_found=False,
                )
            if code >= 400:
                return ProviderProbeResult(
                    reachable=True,
                    authenticated=None,
                    latency_ms=latency,
                    message=f"HTTP {code}",
                    error_code=f"HTTP_{code}",
                    readiness_state="UNAVAILABLE",
                    model_found=False,
                )
            model_ids, parse_ok = _extract_model_ids(response)
            if not parse_ok:
                return ProviderProbeResult(
                    reachable=True,
                    authenticated=True,
                    latency_ms=latency,
                    message="Provider /models response is not valid OpenAI model list JSON",
                    error_code="INVALID_MODELS_PAYLOAD",
                    readiness_state="UNAVAILABLE",
                    model_found=False,
                )
            target = connection.upstream_model.casefold()
            found = any(mid.casefold() == target for mid in model_ids)
            if not found:
                return ProviderProbeResult(
                    reachable=True,
                    authenticated=True,
                    latency_ms=latency,
                    message=f"Model {connection.upstream_model!r} not found in provider /models",
                    error_code="MODEL_NOT_FOUND",
                    readiness_state="UNAVAILABLE",
                    model_found=False,
                    available_models=model_ids,
                )
            return ProviderProbeResult(
                reachable=True,
                authenticated=True,
                latency_ms=latency,
                message="model available (smoke test required for READY)",
                error_code="",
                readiness_state="AVAILABLE",
                model_found=True,
                available_models=model_ids,
            )
        except Exception as exc:  # noqa: BLE001
            return ProviderProbeResult(
                reachable=False,
                latency_ms=round((monotonic() - started) * 1000, 1),
                message=type(exc).__name__,
                error_code=type(exc).__name__,
                readiness_state="EXTERNAL_BLOCKED",
                model_found=False,
            )

    def capabilities(self, connection: ProviderConnection, model_id: str) -> ProviderCapabilities:
        if model_id.casefold() != connection.upstream_model.casefold():
            return ProviderCapabilities(supported_capabilities=frozenset())
        return ProviderCapabilities(supported_capabilities=frozenset({"image"}))

    def effective_capabilities(
        self,
        connection: ProviderConnection,
        model_id: str,
        probe_result: ProviderProbeResult | None = None,
    ) -> ProviderCapabilities:
        """Never claim image capability when probe proved endpoint unreachable or target model missing."""
        if probe_result is not None:
            if not probe_result.reachable or probe_result.model_found is False:
                return ProviderCapabilities(supported_capabilities=frozenset())
            if probe_result.readiness_state not in {"AVAILABLE", "READY"}:
                return ProviderCapabilities(supported_capabilities=frozenset())
        return self.capabilities(connection, model_id)

    async def submit(
        self, connection: ProviderConnection, request: ProviderRequest
    ) -> ProviderSubmission:
        if request.capability != "image" or request.model_id.casefold() != connection.upstream_model.casefold():
            raise ValueError("image request does not match the pinned LocalAI model route")
        params = request.parameters
        prompt = params.get("prompt")
        size = params.get("size")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("local image request requires a non-empty prompt")
        if not isinstance(size, str) or not _SIZE_RE.fullmatch(size.strip()):
            raise ValueError("local image size must be a pixel dimension such as 1024x1024")
        width, height = (int(value) for value in _SIZE_RE.fullmatch(size.strip()).groups())
        if not 64 <= width <= 8192 or not 64 <= height <= 8192:
            raise ValueError("local image dimensions must be between 64 and 8192 pixels")

        payload: dict[str, Any] = {
            "model": connection.upstream_model,
            "prompt": prompt.strip(),
            "size": size.strip(),
            "n": 1,
        }
        negative = params.get("negative_prompt")
        if negative is not None:
            if not isinstance(negative, str):
                raise ValueError("negative_prompt must be a string")
            if negative.strip():
                payload["negative_prompt"] = negative.strip()[:4000]

        references: list[str] = []
        for field in ("reference_images", "style_ref_urls"):
            values = params.get(field) or []
            if not isinstance(values, list) or any(not isinstance(item, str) or not item.strip() for item in values):
                raise ValueError(f"{field} must be an array of non-empty URLs")
            references.extend(item.strip() for item in values)
        if len(references) > 9:
            raise ValueError("local image generation supports at most 9 reference images")
        if references:
            # LocalAI exposes ref_images for compatible editing models such as Flux Kontext.
            # Unsupported model modes fail at the provider; no fallback is attempted.
            payload["ref_images"] = references

        try:
            timeout = float(params.get("timeout", 1200.0))
        except (TypeError, ValueError, OverflowError):
            raise ValueError("local image timeout must be numeric") from None
        if timeout <= 0:
            raise ValueError("local image timeout must be positive")

        from app.services.tasks.upstream import observed_request

        async with httpx.AsyncClient(timeout=timeout, **_client_options(connection)) as client:
            response = await observed_request(
                client,
                "POST",
                _url(connection, "images/generations"),
                provider=connection.provider_id,
                headers=_headers(connection),
                json=payload,
            )
        if response.status_code >= 400:
            detail = (response.text or "")[:500]
            raise RuntimeError(f"Local image provider HTTP {response.status_code}: {detail}")
        try:
            data = response.json()
        except ValueError:
            raise RuntimeError("Local image provider returned invalid JSON") from None
        if not isinstance(data, Mapping):
            raise RuntimeError("Local image provider returned an invalid response")
        error = data.get("error")
        if error:
            message = error.get("message") if isinstance(error, Mapping) else str(error)
            raise RuntimeError(f"Local image provider failed: {str(message or error)[:400]}")
        items = data.get("data")
        if not isinstance(items, list) or not items or not isinstance(items[0], Mapping):
            raise RuntimeError("Local image provider returned no image")
        asset = _image_asset(connection, items[0])
        usage = data.get("usage") if isinstance(data.get("usage"), Mapping) else {}
        result = ProviderResult(
            status="succeeded",
            assets=(asset,),
            usage=dict(usage),
            metadata={"created": data.get("created"), "provider_id": connection.provider_id},
        )
        return ProviderSubmission(
            status="succeeded",
            result=result,
            metadata={"provider_id": connection.provider_id},
        )

    async def cancel(
        self, connection: ProviderConnection, provider_task_id: str
    ) -> ProviderResult:
        """Forward image cancellation when supported by upstream; fail closed as unknown otherwise."""
        task_id = (provider_task_id or "").strip()
        if not task_id:
            raise ValueError("provider_task_id must be non-empty")
        from app.services.tasks.upstream import observed_request

        try:
            async with httpx.AsyncClient(timeout=15.0, **_client_options(connection)) as client:
                response = await observed_request(
                    client,
                    "POST",
                    _url(connection, f"images/generations/{task_id}/cancel"),
                    provider=connection.provider_id,
                    headers=_headers(connection),
                    json={},
                )
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(
                status="unknown",
                provider_task_id=task_id,
                error_code=type(exc).__name__,
                error_message=f"Image cancel forwarding failed: {type(exc).__name__}",
                metadata={"provider_id": connection.provider_id},
            )
        if response.is_success:
            try:
                data = response.json()
            except ValueError:
                data = None
            if isinstance(data, Mapping):
                raw_status = str(data.get("status") or "").strip().casefold()
                if raw_status in {"cancelled", "canceled"}:
                    return ProviderResult(
                        status="cancelled",
                        provider_task_id=task_id,
                        metadata={"provider_id": connection.provider_id, "raw_status": raw_status},
                    )
                if raw_status in {"failed", "succeeded"}:
                    return ProviderResult(
                        status=raw_status,  # type: ignore[arg-type]
                        provider_task_id=task_id,
                        metadata={"provider_id": connection.provider_id, "raw_status": raw_status},
                    )
        return ProviderResult(
            status="unknown",
            provider_task_id=task_id,
            error_code=f"HTTP_{response.status_code}",
            error_message=f"Unconfirmed image cancellation status (HTTP {response.status_code})",
            metadata={"provider_id": connection.provider_id, "http_status": response.status_code},
        )

    async def deliver(
        self, connection: ProviderConnection, result: ProviderResult
    ) -> ProviderDelivery:
        if result.status != "succeeded" or not result.assets:
            raise RuntimeError("Local image provider did not return a successful image")
        if any(not item.media_type.startswith("image/") for item in result.assets):
            raise RuntimeError("Local image provider returned an unsupported media type")
        return ProviderDelivery(assets=result.assets, metadata=dict(result.metadata))


def register_openai_image_adapter() -> OpenAICompatibleImageAdapter:
    from app.services.provider_adapters import provider_adapters, register_provider_adapter

    existing = next(
        (item for item in provider_adapters() if item.adapter_id == OpenAICompatibleImageAdapter.adapter_id),
        None,
    )
    if existing is not None:
        if not isinstance(existing, OpenAICompatibleImageAdapter):
            raise RuntimeError("OpenAI-compatible image adapter ID is owned by another implementation")
        return existing
    return register_provider_adapter(OpenAICompatibleImageAdapter())
