"""OpenAI-compatible local video generation adapter (UNI-03B).

The adapter owns only HTTP protocol translation for local video engines
(such as LocalAI / Diffusers / SGLang video endpoints exposing an
OpenAI-compatible /v1/videos/generations contract). PrintFilm retains routing,
task persistence, GPU leasing, billing, storage, and asset identity.
"""
from __future__ import annotations

import base64
import binascii
import ipaddress
from collections.abc import Mapping
from enum import StrEnum
from time import monotonic
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.services.provider_adapters import (
    ProviderAdapter,
    ProviderAsset,
    ProviderCapabilities,
    ProviderConnection,
    ProviderDelivery,
    ProviderProbeResult,
    ProviderRequest,
    ProviderResult,
    ProviderSubmission,
)

from app.services.engine_channels import LOCAL_VIDEO_CHANNEL_ID

LOCAL_VIDEO_TASK_PREFIX = "local-video:"
MAX_VIDEO_BYTES = 256 * 1024 * 1024


class VideoTaskState(StrEnum):
    """Explicit lifecycle states for local/upstream video generation tasks."""

    SUBMITTED = "submitted"
    RUNNING = "running"
    CANCEL_REQUESTED = "cancel_requested"
    CANCEL_PENDING = "cancel_pending"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"
    LOCAL_TIMEOUT = "local_timeout"


TERMINAL_VIDEO_TASK_STATES = frozenset(
    {VideoTaskState.COMPLETED, VideoTaskState.FAILED, VideoTaskState.CANCELLED}
)
TERMINAL_TASK_RESULT_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
NON_TERMINAL_TASK_RESULT_STATUSES = frozenset(
    {
        "pending",
        "queued",
        VideoTaskState.SUBMITTED.value,
        VideoTaskState.RUNNING.value,
        VideoTaskState.CANCEL_REQUESTED.value,
        VideoTaskState.CANCEL_PENDING.value,
        VideoTaskState.UNKNOWN.value,
        VideoTaskState.LOCAL_TIMEOUT.value,
    }
)

_STATUS_MAP = {
    "queued": "queued",
    "pending": "queued",
    "submitted": "queued",
    "running": "running",
    "processing": "running",
    "in_progress": "running",
    "cancel_requested": "cancel_pending",
    "cancel_pending": "cancel_pending",
    "cancelling": "cancel_pending",
    "canceling": "cancel_pending",
    "succeeded": "succeeded",
    "completed": "succeeded",
    "done": "succeeded",
    # Fail-closed: only explicit job-level terminal states release GPU leases.
    # Ambiguous gateway/proxy statuses such as "error", "timeout", or "timed_out"
    # intentionally map to "unknown" so active GPU work is never preempted.
    "failed": "failed",
    "cancelled": "cancelled",
    "canceled": "cancelled",
}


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


def _safe_media_url(connection: ProviderConnection, value: str, *, kind: str) -> str:
    raw = value.strip()
    if not raw:
        raise RuntimeError(f"Local video provider returned an empty {kind} URL")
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
        raise RuntimeError(f"Local video provider returned an unsafe {kind} URL")
    return raw


def _normalize_status(raw: Any, aliases: Mapping[str, str] | None = None) -> str:
    text = str(raw or "").strip().casefold()
    if aliases and text in aliases:
        return aliases[text]
    return _STATUS_MAP.get(text, "unknown")


def _extract_video_assets(connection: ProviderConnection, data: Mapping[str, Any]) -> tuple[ProviderAsset, ...]:
    assets: list[ProviderAsset] = []
    video_url = (
        data.get("video_url")
        or data.get("url")
        or (data.get("content") or {}).get("video_url")
        if isinstance(data.get("content"), Mapping)
        else data.get("video_url") or data.get("url")
    )
    if not video_url and isinstance(data.get("data"), list) and data["data"]:
        first = data["data"][0]
        if isinstance(first, Mapping):
            video_url = first.get("url") or first.get("video_url")
            if not video_url and isinstance(first.get("b64_json"), str) and first["b64_json"]:
                encoded = first["b64_json"]
                if len(encoded) > (MAX_VIDEO_BYTES * 4 // 3) + 16:
                    raise RuntimeError("Local video provider output exceeds the 256 MiB limit")
                try:
                    raw_bytes = base64.b64decode(encoded, validate=True)
                except (binascii.Error, ValueError):
                    raise RuntimeError("Local video provider returned invalid base64 video data") from None
                if not raw_bytes or len(raw_bytes) > MAX_VIDEO_BYTES:
                    raise RuntimeError("Local video provider output is empty or exceeds the 256 MiB limit")
                mime = str(first.get("mime_type") or "video/mp4").split(";", 1)[0].lower()
                if not mime.startswith("video/"):
                    raise RuntimeError("Local video provider returned a non-video media type")
                assets.append(ProviderAsset(uri=f"data:{mime};base64,{encoded}", media_type=mime, role="primary"))

    if isinstance(video_url, str) and video_url.strip():
        mime = str(data.get("mime_type") or "video/mp4").split(";", 1)[0].lower()
        if not mime.startswith("video/"):
            raise RuntimeError("Local video provider returned a non-video media type")
        assets.append(ProviderAsset(uri=_safe_media_url(connection, video_url, kind="video"), media_type=mime, role="primary"))

    last_frame = data.get("last_frame_url") or (
        (data.get("content") or {}).get("last_frame_url")
        if isinstance(data.get("content"), Mapping)
        else None
    )
    if isinstance(last_frame, str) and last_frame.strip():
        assets.append(
            ProviderAsset(
                uri=_safe_media_url(connection, last_frame, kind="last_frame"),
                media_type="image/jpeg",
                role="last_frame",
            )
        )
    return tuple(assets)


def _parse_task_result(
    connection: ProviderConnection,
    data: Mapping[str, Any],
    *,
    fallback_task_id: str = "",
    status_aliases: Mapping[str, str] | None = None,
) -> ProviderResult:
    task_id = str(data.get("id") or data.get("task_id") or fallback_task_id or "").strip()
    status = _normalize_status(data.get("status"), status_aliases)
    usage = data.get("usage") if isinstance(data.get("usage"), Mapping) else {}
    error = data.get("error") or data.get("fail_reason")
    error_message = ""
    error_code = ""
    if error:
        if isinstance(error, Mapping):
            error_code = str(error.get("code") or "")
            error_message = str(error.get("message") or error)[:400]
        else:
            error_message = str(error)[:400]
    assets: tuple[ProviderAsset, ...] = ()
    if status == "succeeded":
        assets = _extract_video_assets(connection, data)
        if not assets or not any(item.role == "primary" for item in assets):
            raise RuntimeError("Local video provider reported succeeded without a deliverable video")
    return ProviderResult(
        status=status,  # type: ignore[arg-type]
        provider_task_id=task_id,
        assets=assets,
        usage=dict(usage),
        error_code=error_code,
        error_message=error_message,
        metadata={"provider_id": connection.provider_id, "raw_status": data.get("status")},
    )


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


async def _probe_models_endpoint(connection: ProviderConnection, models_url: str) -> ProviderProbeResult:
    started = monotonic()
    try:
        async with httpx.AsyncClient(timeout=15.0, **_client_options(connection)) as client:
            response = await client.get(models_url, headers=_headers(connection))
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
                message="Provider /models response is not valid JSON model list",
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


class OpenAICompatibleVideoAdapter(ProviderAdapter):
    """Asynchronous/synchronous OpenAI-compatible local video generation adapter."""

    adapter_id = "openai-compatible.video.v1"
    protocols = ("openai",)
    api_formats = ("openai",)
    supported_capabilities = ("video",)

    async def probe(self, connection: ProviderConnection) -> ProviderProbeResult:
        return await _probe_models_endpoint(connection, _url(connection, "models"))

    def capabilities(self, connection: ProviderConnection, model_id: str) -> ProviderCapabilities:
        if model_id.casefold() != connection.upstream_model.casefold():
            return ProviderCapabilities(supported_capabilities=frozenset())
        return ProviderCapabilities(
            supported_capabilities=frozenset({"video"}),
            supports_polling=True,
            supports_cancel=True,
            supports_streaming=False,
        )

    def effective_capabilities(
        self,
        connection: ProviderConnection,
        model_id: str,
        probe_result: ProviderProbeResult | None = None,
    ) -> ProviderCapabilities:
        """Never claim video capability when probe proved endpoint unreachable or target model missing."""
        if probe_result is not None:
            if not probe_result.reachable or probe_result.model_found is False:
                return ProviderCapabilities(supported_capabilities=frozenset())
            if probe_result.readiness_state not in {"AVAILABLE", "READY"}:
                return ProviderCapabilities(supported_capabilities=frozenset())
        return self.capabilities(connection, model_id)

    async def submit(
        self, connection: ProviderConnection, request: ProviderRequest
    ) -> ProviderSubmission:
        if request.capability != "video" or request.model_id.casefold() != connection.upstream_model.casefold():
            raise ValueError("video request does not match the pinned local video route")
        params = request.parameters
        prompt = params.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("local video request requires a non-empty prompt")
        duration = int(params.get("duration") or 5)
        if not 1 <= duration <= 30:
            raise ValueError("local video duration must be between 1 and 30 seconds")
        resolution = str(params.get("resolution") or "480p").strip().lower()
        aspect_ratio = str(params.get("aspect_ratio") or "16:9").strip()

        payload: dict[str, Any] = {
            "model": connection.upstream_model,
            "prompt": prompt.strip(),
            "duration": duration,
            "resolution": resolution,
            "aspect_ratio": aspect_ratio,
        }
        if request.idempotency_key:
            payload["idempotency_key"] = request.idempotency_key
        for frame_key in ("first_frame", "last_frame"):
            frame_val = params.get(frame_key)
            if isinstance(frame_val, str) and frame_val.strip():
                payload[frame_key] = frame_val.strip()
        ref_images = params.get("reference_images") or []
        if ref_images:
            if not isinstance(ref_images, list) or any(not isinstance(item, str) or not item.strip() for item in ref_images):
                raise ValueError("reference_images must be an array of non-empty URLs")
            payload["reference_images"] = [item.strip() for item in ref_images]

        timeout = float(params.get("timeout", 180.0))
        if timeout <= 0:
            raise ValueError("local video timeout must be positive")

        from app.services.tasks.upstream import observed_request

        async with httpx.AsyncClient(timeout=timeout, **_client_options(connection)) as client:
            response = await observed_request(
                client,
                "POST",
                _url(connection, "videos/generations"),
                provider=connection.provider_id,
                headers=_headers(connection),
                json=payload,
            )
        if response.status_code >= 400:
            detail = (response.text or "")[:500]
            raise RuntimeError(f"Local video provider HTTP {response.status_code}: {detail}")
        try:
            data = response.json()
        except ValueError:
            raise RuntimeError("Local video provider returned invalid JSON") from None
        if not isinstance(data, Mapping):
            raise RuntimeError("Local video provider returned an invalid response")
        if data.get("error"):
            err = data["error"]
            msg = err.get("message") if isinstance(err, Mapping) else str(err)
            raise RuntimeError(f"Local video provider failed: {str(msg or err)[:400]}")

        # Asynchronous submission returns id/task_id + queued/running status.
        raw_status = str(data.get("status") or "").strip()
        if raw_status:
            result = _parse_task_result(connection, data)
            if result.status in {"queued", "running"}:
                if not result.provider_task_id:
                    raise RuntimeError("Local video provider returned async status without task id")
                return ProviderSubmission(
                    status=result.status,
                    provider_task_id=result.provider_task_id,
                    metadata={"provider_id": connection.provider_id},
                )
            return ProviderSubmission(
                status=result.status,
                provider_task_id=result.provider_task_id,
                result=result,
                metadata={"provider_id": connection.provider_id},
            )

        # Synchronous response without explicit status field: must carry video data.
        assets = _extract_video_assets(connection, data)
        if not assets:
            raise RuntimeError("Local video provider returned neither task_id nor video output")
        result = ProviderResult(
            status="succeeded",
            provider_task_id=str(data.get("id") or ""),
            assets=assets,
            usage=dict(data.get("usage")) if isinstance(data.get("usage"), Mapping) else {},
            metadata={"provider_id": connection.provider_id},
        )
        return ProviderSubmission(
            status="succeeded",
            provider_task_id=result.provider_task_id,
            result=result,
            metadata={"provider_id": connection.provider_id},
        )

    async def poll(
        self, connection: ProviderConnection, provider_task_id: str
    ) -> ProviderResult:
        task_id = (provider_task_id or "").strip()
        if not task_id:
            raise ValueError("provider_task_id must be non-empty")
        from app.services.tasks.upstream import observed_request

        async with httpx.AsyncClient(timeout=60.0, **_client_options(connection)) as client:
            response = await observed_request(
                client,
                "GET",
                _url(connection, f"videos/generations/{task_id}"),
                provider=connection.provider_id,
                headers=_headers(connection),
            )
        return self._task_observation(connection, task_id, response)

    @staticmethod
    def _task_observation(connection, task_id: str, response: httpx.Response) -> ProviderResult:
        # Transport/HTTP status describes this request, not the generation job.
        if response.is_success:
            try:
                data = response.json()
            except ValueError:
                data = None
            if (
                isinstance(data, Mapping)
                and str(data.get("status") or "").strip()
                and all(
                    str(data[key]) == task_id for key in ("id", "task_id") if key in data
                )
            ):
                return _parse_task_result(connection, data, fallback_task_id=task_id)
        return ProviderResult(
            status="unknown",
            provider_task_id=task_id,
            error_code=f"HTTP_{response.status_code}",
            error_message=f"Unconfirmed video task status (HTTP {response.status_code})",
            metadata={"provider_id": connection.provider_id, "http_status": response.status_code},
        )

    async def cancel(
        self, connection: ProviderConnection, provider_task_id: str
    ) -> ProviderResult:
        task_id = (provider_task_id or "").strip()
        if not task_id:
            raise ValueError("provider_task_id must be non-empty")
        from app.services.tasks.upstream import observed_request

        async with httpx.AsyncClient(timeout=30.0, **_client_options(connection)) as client:
            response = await observed_request(
                client,
                "POST",
                _url(connection, f"videos/generations/{task_id}/cancel"),
                provider=connection.provider_id,
                headers=_headers(connection),
                json={},
            )
        return self._task_observation(connection, task_id, response)

    async def deliver(
        self, connection: ProviderConnection, result: ProviderResult
    ) -> ProviderDelivery:
        if result.status != "succeeded" or not result.assets:
            raise RuntimeError("Local video provider did not return a successful video")
        primary = [item for item in result.assets if item.role == "primary"]
        if not primary or any(not item.media_type.startswith("video/") for item in primary):
            raise RuntimeError("Local video provider returned an unsupported media type")
        return ProviderDelivery(assets=result.assets, metadata=dict(result.metadata))


def register_openai_video_adapter() -> OpenAICompatibleVideoAdapter:
    from app.services.provider_adapters import provider_adapters, register_provider_adapter

    existing = next(
        (item for item in provider_adapters() if item.adapter_id == OpenAICompatibleVideoAdapter.adapter_id),
        None,
    )
    if existing is not None:
        if not isinstance(existing, OpenAICompatibleVideoAdapter):
            raise RuntimeError("OpenAI-compatible video adapter ID is owned by another implementation")
        return existing
    return register_provider_adapter(OpenAICompatibleVideoAdapter())


_SDCPP_RESOLUTION_MAP: dict[tuple[str, str], tuple[int, int]] = {
    ("480p", "16:9"): (832, 480),
    ("480p", "9:16"): (480, 832),
    ("480p", "1:1"): (512, 512),
    ("720p", "16:9"): (1280, 720),
    ("720p", "9:16"): (720, 1280),
    ("720p", "1:1"): (768, 768),
}


def _sdcpp_origin(connection: ProviderConnection) -> str:
    """Resolve origin/prefix for sd-server endpoints without modifying external engine binaries."""
    base = connection.base_url.rstrip("/")
    for suffix in ("/sdcpp/v1", "/v1"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


# sd-server job states (examples/server/api.md @ 32d516c): queued | generating | completed | failed | cancelled.
# Scoped to this adapter so other providers' status mapping is unchanged.
_SDCPP_STATUS_ALIASES = {"generating": "running"}
_SDCPP_OUTPUT_MIME = {"webm": "video/webm", "avi": "video/x-msvideo", "webp": "image/webp"}


def _normalize_sdcpp_job(data: Mapping[str, Any], job_id: str) -> dict[str, Any]:
    """Translate an sd-server job object into the shape `_parse_task_result` understands.

    Completed video jobs carry one encoded container in `result.b64_json` (with
    `result.mime_type` / `result.output_format`), not a list. It is routed through the
    existing `data[0].b64_json` validation (strict base64, size limit, video MIME only).
    """
    normalized = dict(data)
    if job_id and "id" not in normalized:
        normalized["id"] = job_id
    res_map = data.get("result")
    if isinstance(res_map, Mapping) and not normalized.get("video_url"):
        if res_map.get("video_url") or res_map.get("url"):
            normalized["video_url"] = res_map.get("video_url") or res_map.get("url")
        elif res_map.get("data"):
            normalized["data"] = res_map["data"]
        elif "b64_json" in res_map:
            encoded = res_map.get("b64_json")
            if not isinstance(encoded, str) or not encoded.strip():
                raise RuntimeError("sd-server video job returned empty result.b64_json")
            output_format = str(res_map.get("output_format") or "").strip().casefold()
            mime = str(res_map.get("mime_type") or _SDCPP_OUTPUT_MIME.get(output_format) or "video/webm")
            normalized["data"] = [{"b64_json": encoded.strip(), "mime_type": mime}]
    return normalized


class UpstreamRequestRejected(RuntimeError):
    """上游已回應並明確拒絕請求（HTTP 4xx，408 除外）：沒有任何工作被啟動，呼叫端可安全釋放 GPU 租約。"""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


_MAX_INLINE_FRAME_BYTES = 20 * 1024 * 1024


def _inline_local_frame(value: str) -> str:
    """首幀／尾幀若是本機 /static 檔案，改送原始 base64。

    sd-server 把 init_image／end_image 當成「記憶體中的 base64 影像」解碼，不會自己抓取 URL；
    直接傳 URL 會回 400 invalid init_image。路徑限制沿用 storage.local_path_from_url（只允許 STATIC_ROOT 內）。
    其他值（data 以外的遠端 URL、已是 base64）原樣傳遞。
    """
    from app.services import storage

    path = storage.local_path_from_url(value)
    if path is None or not path.is_file():
        return value
    if path.stat().st_size > _MAX_INLINE_FRAME_BYTES:
        raise ValueError("首幀／尾幀圖片超過 20 MB")
    return base64.b64encode(path.read_bytes()).decode("ascii")


class SdCppVideoAdapter(ProviderAdapter):
    """Compatibility adapter translating FILMPRINT video lifecycle to sd-server (/sdcpp/v1/vid_gen & /sdcpp/v1/jobs).

    Maintains strict fail-closed semantics:
    - Model identity is verified against /v1/models without fabricating matches.
    - Non-2xx / malformed poll or cancel responses always map to status='unknown' so
      GPU leases are NEVER released prematurely.
    """

    adapter_id = "sdcpp.video.v1"
    protocols = ("sdcpp",)
    api_formats = ("sdcpp",)
    supported_capabilities = ("video",)

    async def probe(self, connection: ProviderConnection) -> ProviderProbeResult:
        origin = _sdcpp_origin(connection)
        return await _probe_models_endpoint(connection, f"{origin}/v1/models")

    def capabilities(self, connection: ProviderConnection, model_id: str) -> ProviderCapabilities:
        if model_id.casefold() != connection.upstream_model.casefold():
            return ProviderCapabilities(supported_capabilities=frozenset())
        return ProviderCapabilities(
            supported_capabilities=frozenset({"video"}),
            supports_polling=True,
            supports_cancel=True,
            supports_streaming=False,
        )

    def effective_capabilities(
        self,
        connection: ProviderConnection,
        model_id: str,
        probe_result: ProviderProbeResult | None = None,
    ) -> ProviderCapabilities:
        if probe_result is not None:
            if not probe_result.reachable or probe_result.model_found is False:
                return ProviderCapabilities(supported_capabilities=frozenset())
            if probe_result.readiness_state not in {"AVAILABLE", "READY"}:
                return ProviderCapabilities(supported_capabilities=frozenset())
        return self.capabilities(connection, model_id)

    async def submit(
        self, connection: ProviderConnection, request: ProviderRequest
    ) -> ProviderSubmission:
        if request.capability != "video" or request.model_id.casefold() != connection.upstream_model.casefold():
            raise ValueError("video request does not match the pinned sd-server route")
        params = request.parameters
        # KNIFE-10 P1-2 fail-closed：sd.cpp 本地影片不支援角色參考圖（僅首尾幀）；
        # 收到非空 reference_images 時必須在發送前明確拒絕，禁止靜默丟棄後假裝已套用。
        reference_images = params.get("reference_images")
        if reference_images:
            raise ValueError(
                "SDCPP_REFERENCE_IMAGES_UNSUPPORTED: sd.cpp adapter does not accept "
                "reference_images (first/last-frame only); refusing to silently drop them"
            )
        prompt = params.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("sd-server video request requires a non-empty prompt")
        duration = int(params.get("duration") or 5)
        if not 1 <= duration <= 30:
            raise ValueError("sd-server video duration must be between 1 and 30 seconds")
        resolution = str(params.get("resolution") or "480p").strip().lower()
        aspect_ratio = str(params.get("aspect_ratio") or "16:9").strip()
        width, height = _SDCPP_RESOLUTION_MAP.get((resolution, aspect_ratio), (832, 480))
        fps = int(params.get("fps") or 16)
        if not 1 <= fps <= 60:
            raise ValueError("sd-server video fps must be between 1 and 60")
        video_frames = int(params.get("video_frames") or max(1, duration * fps))

        payload: dict[str, Any] = {
            "model": connection.upstream_model,
            "prompt": prompt.strip(),
            "width": width,
            "height": height,
            "video_frames": video_frames,
            "fps": fps,
        }
        negative = params.get("negative_prompt")
        if isinstance(negative, str) and negative.strip():
            payload["negative_prompt"] = negative.strip()[:4000]
        if isinstance(params.get("first_frame"), str) and params["first_frame"].strip():
            payload["init_image"] = _inline_local_frame(params["first_frame"].strip())
        if isinstance(params.get("last_frame"), str) and params["last_frame"].strip():
            payload["end_image"] = _inline_local_frame(params["last_frame"].strip())
        if request.idempotency_key:
            payload["idempotency_key"] = request.idempotency_key

        timeout = float(params.get("timeout", 180.0))
        if timeout <= 0:
            raise ValueError("sd-server video timeout must be positive")

        from app.services.tasks.upstream import observed_request

        origin = _sdcpp_origin(connection)
        async with httpx.AsyncClient(timeout=timeout, **_client_options(connection)) as client:
            response = await observed_request(
                client,
                "POST",
                f"{origin}/sdcpp/v1/vid_gen",
                provider=connection.provider_id,
                headers=_headers(connection),
                json=payload,
            )
        if response.status_code >= 400:
            detail = (response.text or "")[:500]
            message = f"sd-server video provider HTTP {response.status_code}: {detail}"
            if 400 <= response.status_code < 500 and response.status_code != 408:
                raise UpstreamRequestRejected(response.status_code, message)
            raise RuntimeError(message)
        try:
            data = response.json()
        except ValueError:
            raise RuntimeError("sd-server video provider returned invalid JSON") from None
        if not isinstance(data, Mapping):
            raise RuntimeError("sd-server video provider returned an invalid response")
        if data.get("error"):
            err = data["error"]
            msg = err.get("message") if isinstance(err, Mapping) else str(err)
            raise RuntimeError(f"sd-server video provider failed: {str(msg or err)[:400]}")

        job_id = str(data.get("id") or data.get("job_id") or data.get("task_id") or "").strip()
        raw_status = str(data.get("status") or "").strip()
        if raw_status:
            normalized_data = _normalize_sdcpp_job(data, job_id)
            result = _parse_task_result(
                connection,
                normalized_data,
                fallback_task_id=job_id,
                status_aliases=_SDCPP_STATUS_ALIASES,
            )
            if result.status in {"queued", "running"}:
                if not result.provider_task_id:
                    raise RuntimeError("sd-server returned async status without job id")
                return ProviderSubmission(
                    status=result.status,
                    provider_task_id=result.provider_task_id,
                    metadata={"provider_id": connection.provider_id, "engine": "sd-server"},
                )
            return ProviderSubmission(
                status=result.status,
                provider_task_id=result.provider_task_id,
                result=result,
                metadata={"provider_id": connection.provider_id, "engine": "sd-server"},
            )

        assets = _extract_video_assets(connection, data)
        if not assets:
            raise RuntimeError("sd-server video provider returned neither job id nor video output")
        result = ProviderResult(
            status="succeeded",
            provider_task_id=job_id,
            assets=assets,
            metadata={"provider_id": connection.provider_id, "engine": "sd-server"},
        )
        return ProviderSubmission(
            status="succeeded",
            provider_task_id=job_id,
            result=result,
            metadata={"provider_id": connection.provider_id, "engine": "sd-server"},
        )

    @staticmethod
    def _sdcpp_observation(connection: ProviderConnection, task_id: str, response: httpx.Response) -> ProviderResult:
        if response.is_success:
            try:
                data = response.json()
            except ValueError:
                data = None
            if isinstance(data, Mapping) and str(data.get("status") or "").strip():
                id_keys = [k for k in ("id", "job_id", "task_id") if k in data]
                if all(str(data[k]) == task_id for k in id_keys):
                    normalized = _normalize_sdcpp_job(data, task_id)
                    return _parse_task_result(
                        connection,
                        normalized,
                        fallback_task_id=task_id,
                        status_aliases=_SDCPP_STATUS_ALIASES,
                    )
        return ProviderResult(
            status="unknown",
            provider_task_id=task_id,
            error_code=f"HTTP_{response.status_code}",
            error_message=f"Unconfirmed sd-server video job status (HTTP {response.status_code})",
            metadata={"provider_id": connection.provider_id, "http_status": response.status_code},
        )

    async def poll(
        self, connection: ProviderConnection, provider_task_id: str
    ) -> ProviderResult:
        task_id = (provider_task_id or "").strip()
        if not task_id:
            raise ValueError("provider_task_id must be non-empty")
        from app.services.tasks.upstream import observed_request

        origin = _sdcpp_origin(connection)
        async with httpx.AsyncClient(timeout=60.0, **_client_options(connection)) as client:
            response = await observed_request(
                client,
                "GET",
                f"{origin}/sdcpp/v1/jobs/{task_id}",
                provider=connection.provider_id,
                headers=_headers(connection),
            )
        return self._sdcpp_observation(connection, task_id, response)

    async def cancel(
        self, connection: ProviderConnection, provider_task_id: str
    ) -> ProviderResult:
        task_id = (provider_task_id or "").strip()
        if not task_id:
            raise ValueError("provider_task_id must be non-empty")
        from app.services.tasks.upstream import observed_request

        origin = _sdcpp_origin(connection)
        async with httpx.AsyncClient(timeout=30.0, **_client_options(connection)) as client:
            response = await observed_request(
                client,
                "POST",
                f"{origin}/sdcpp/v1/jobs/{task_id}/cancel",
                provider=connection.provider_id,
                headers=_headers(connection),
                json={},
            )
        return self._sdcpp_observation(connection, task_id, response)

    async def deliver(
        self, connection: ProviderConnection, result: ProviderResult
    ) -> ProviderDelivery:
        if result.status != "succeeded" or not result.assets:
            raise RuntimeError("sd-server video provider did not return a successful video")
        primary = [item for item in result.assets if item.role == "primary"]
        if not primary or any(not item.media_type.startswith("video/") for item in primary):
            raise RuntimeError("sd-server video provider returned an unsupported media type")
        return ProviderDelivery(assets=result.assets, metadata=dict(result.metadata))


def register_sdcpp_video_adapter() -> SdCppVideoAdapter:
    from app.services.provider_adapters import provider_adapters, register_provider_adapter

    existing = next(
        (item for item in provider_adapters() if item.adapter_id == SdCppVideoAdapter.adapter_id),
        None,
    )
    if existing is not None:
        if not isinstance(existing, SdCppVideoAdapter):
            raise RuntimeError("sd-server video adapter ID is owned by another implementation")
        return existing
    return register_provider_adapter(SdCppVideoAdapter())
