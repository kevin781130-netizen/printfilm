"""FL2VA dispatch caller (launch cut 2): the first consumer of preflight and auto routing.

Chain, strictly in this order and fail-closed at every step (no default route, no downgrade):

    dispatch_fl2va(job, shot)
      -> shot check
      -> fl2va_generator.preflight      (manifest registration, policy, sha, grant; gpu_enabled must be True)
      -> scope check                    (LoRA injection and PointFlux are out of scope: any lora_refs -> refused)
      -> fl2va_auto_route.select_route  (route decision over rows serving *this* job's manifest only)
      -> engine -> local video channel  (minimax-h3-fl2va -> local-video, minimax-h3-ref2va-comfyui -> local-comfyui-video)
      -> submit                         (default: the existing ArkGateway local-video submit path)

A returned dict means a provider task id was obtained -- not that a clip was rendered (READY is not delivery).
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Mapping

from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID, LOCAL_VIDEO_CHANNEL_ID, LOCAL_VIDEO_CHANNEL_IDS
from app.services.fl2va_auto_route import MOCK_ROUTE_TABLE, Fl2vaRouteError, select_route
from app.services.fl2va_generator import Fl2vaPreflightError, preflight

ENGINE_CHANNELS: Mapping[str, str] = {
    "minimax-h3-fl2va": LOCAL_VIDEO_CHANNEL_ID,
    "minimax-h3-ref2va-comfyui": LOCAL_COMFYUI_VIDEO_CHANNEL_ID,
}
_SHOT_KEYS = {"prompt", "duration", "resolution", "aspect_ratio", "model_id"}
_ROUTE_REQUEST_KEYS = ("lora_refs", "allow_restricted", "restricted_ack_ids")
MAX_SHOT_SECONDS = 15
_DEFAULT = object()

Submit = Callable[..., Awaitable[Any]]


class Fl2vaDispatchError(ValueError):
    """retry_safe=False means the engine MAY already hold the job (lease kept as submit_unconfirmed):
    callers must reconcile the lease/upstream task, never blindly resubmit."""

    def __init__(self, stage: str, cause: str, message: str, *, retry_safe: bool = True) -> None:
        super().__init__(f"DISPATCH_REFUSED[{stage}/{cause}]: {message}")
        self.code, self.stage, self.cause = "DISPATCH_REFUSED", stage, cause
        self.retry_safe = retry_safe


def _definitely_not_sent(exc: BaseException) -> bool:
    """Mirror ArkGateway._local_video_submit: only ValueError / UpstreamRequestRejected release the lease
    (job never accepted); every other failure keeps it as submit_unconfirmed."""
    from app.services.local_video_provider import UpstreamRequestRejected
    return isinstance(exc, (ValueError, UpstreamRequestRejected))


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_shot(shot: Any) -> dict[str, Any]:
    if not (isinstance(shot, dict) and set(shot) == _SHOT_KEYS and _nonempty(shot["prompt"]) and _nonempty(shot["model_id"])
            and _nonempty(shot["resolution"]) and _nonempty(shot["aspect_ratio"])
            and type(shot["duration"]) is int and 0 < shot["duration"] <= MAX_SHOT_SECONDS):
        raise Fl2vaDispatchError("request", "SHOT_INVALID",
                                 "shot must be exactly {prompt, duration(1..15 int), resolution, aspect_ratio, model_id}")
    return dict(shot)


async def ark_local_video_submit(*, channel_id: str, decision: Mapping[str, Any], shot: Mapping[str, Any]) -> Any:
    """Existing path: ArkGateway resolves the model route; it must land on the decided local video channel."""
    from app.services import ark

    gateway = ark.get_ark()
    route = gateway._resolve_ark_route("video", shot["model_id"])
    if route is None or getattr(route, "channel_id", None) != channel_id:
        raise Fl2vaDispatchError("submit", "CHANNEL_MISMATCH",
                                 f"model {shot['model_id']!r} does not resolve to the decided channel {channel_id!r}")
    return await gateway._local_video_submit(route, prompt=shot["prompt"], duration=shot["duration"],
                                             resolution=shot["resolution"], aspect_ratio=shot["aspect_ratio"])


async def dispatch_fl2va(job: Any, *, shot: Any, registry: Any, submit: Submit | None = None, table: Any = _DEFAULT,
                         policy: Mapping[str, Mapping[str, Any]] | None = None, decisions_path: Any = None,
                         inventory_path: Any = None) -> dict[str, Any]:
    clean_shot = _check_shot(shot)

    try:
        checked = preflight(job, registry=registry, policy=policy, decisions_path=decisions_path, inventory_path=inventory_path)
    except Fl2vaPreflightError as exc:
        raise Fl2vaDispatchError("preflight", exc.code, str(exc)) from None
    if checked.get("ok") is not True or checked.get("gpu_enabled") is not True:
        raise Fl2vaDispatchError("preflight", "GPU_NOT_ENABLED",
                                 "dispatch needs gpu_enabled=True (registered manifest, existing route log, gpu_authorized=True)")
    if isinstance(job, dict) and job.get("lora_refs"):
        raise Fl2vaDispatchError("scope", "LORA_INJECTION_NOT_WIRED",
                                 "LoRA injection is not wired into dispatch yet; send lora_refs=[] for a baseline clip")

    manifest_id = job["manifest_id"]
    rows = MOCK_ROUTE_TABLE if table is _DEFAULT else table
    own = [r for r in rows if isinstance(r, Mapping) and r.get("manifest_id") == manifest_id] if isinstance(rows, (list, tuple)) else rows
    request = {k: job[k] for k in _ROUTE_REQUEST_KEYS if k in job}
    try:
        decision = select_route(request, registry=registry, table=own, policy=policy, decisions_path=decisions_path,
                                inventory_path=inventory_path)
    except Fl2vaRouteError as exc:
        raise Fl2vaDispatchError("route", exc.code, str(exc)) from None
    if decision.get("manifest_id") != manifest_id or decision.get("preflight", {}).get("ok") is not True:
        raise Fl2vaDispatchError("route", "ROUTE_DECISION_INCONSISTENT", "route decision does not belong to this job")

    channel_id = ENGINE_CHANNELS.get(decision["engine"])
    if channel_id not in LOCAL_VIDEO_CHANNEL_IDS:
        raise Fl2vaDispatchError("route", "CHANNEL_UNSUPPORTED", f"engine {decision['engine']!r} has no local video channel")

    try:
        task_id = await (submit or ark_local_video_submit)(channel_id=channel_id, decision=decision, shot=clean_shot)
    except Fl2vaDispatchError:
        raise
    except Exception as exc:  # never a success; split "definitely not sent" from "outcome unknown"
        if _definitely_not_sent(exc):
            raise Fl2vaDispatchError("submit", "SUBMIT_FAILED", f"{type(exc).__name__}: {exc}") from exc
        raise Fl2vaDispatchError("submit", "SUBMIT_UNCONFIRMED",
                                 f"{type(exc).__name__}: {exc}; engine may hold the job, reconcile before retry",
                                 retry_safe=False) from exc
    if not _nonempty(task_id):
        raise Fl2vaDispatchError("submit", "SUBMIT_NO_TASK_ID", "submit returned no task id", retry_safe=False)

    return {"task_id": task_id, "channel_id": channel_id, "route_id": decision["selected"], "engine": decision["engine"],
            "manifest_id": manifest_id, "est_cost": decision["est_cost"], "estimated": True, "basis": decision["basis"],
            "data_source": decision["data_source"], "delivered": False}
