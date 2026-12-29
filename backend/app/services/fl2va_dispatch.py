"""FL2VA dispatch caller (launch cut 2): the first consumer of preflight and auto routing.

Chain, strictly in this order and fail-closed at every step (no default route, no downgrade):

    dispatch_fl2va(job, *, shot, registry, authorization)   (public: no injectable dependencies)
      -> shot check; job may not self-report gpu_authorized (only a caller GpuAuthorization grants GPU)
      -> fl2va_generator.preflight      (manifest registration, policy, sha, grant; gpu_enabled must be True)
      (lora_refs are validated by preflight: manifest, policy, sha, restricted = allow_restricted + ack + user decision)
      -> fl2va_auto_route.select_route  (route decision over rows serving *this* job's manifest only)
      -> engine -> local video channel  (minimax-h3-fl2va -> local-video, minimax-h3-ref2va-comfyui -> local-comfyui-video)
      -> LoRA injection                 (W3894: only the local ComfyUI video workflow; S2 gate lora_dispatch_blocker;
                                         approved refs -> workflow lora_selections, passed to submit)
      -> mock guard                     (a MOCK route decision never drives the real gateway)
      -> preflight re-check             (TOCTOU: gpu_enabled must still hold immediately before submit)
      -> submit                         (default: ArkLocalVideoAdapter over the existing ArkGateway local-video path)

A returned dict means a provider task id was obtained -- not that a clip was rendered (READY is not delivery).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping, Protocol, runtime_checkable

from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID, LOCAL_VIDEO_CHANNEL_ID, LOCAL_VIDEO_CHANNEL_IDS
from app.services.fl2va_auto_route import Fl2vaRouteError, manifest_route_rows, select_route
from app.services.fl2va_generator import Fl2vaPreflightError, preflight

ENGINE_CHANNELS: Mapping[str, str] = {
    "minimax-h3-fl2va": LOCAL_VIDEO_CHANNEL_ID,
    "minimax-h3-ref2va-comfyui": LOCAL_COMFYUI_VIDEO_CHANNEL_ID,
    "minimax-h3-fl2va-comfyui": LOCAL_COMFYUI_VIDEO_CHANNEL_ID,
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


@dataclass(frozen=True)
class GpuAuthorization:
    """Caller-owned GPU grant. Only an instance of this exact type enables GPU; a job dict never can."""
    granted_by: str


def _authorized(authorization: Any) -> bool:
    return type(authorization) is GpuAuthorization and _nonempty(authorization.granted_by)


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


@runtime_checkable
class LocalVideoAdapter(Protocol):
    """Stable internal submit interface; only ArkLocalVideoAdapter knows ArkGateway internals."""

    def resolve_channel(self, model_id: str) -> str | None: ...

    async def submit_video(self, *, channel_id: str, prompt: str, duration: int, resolution: str, aspect_ratio: str) -> Any: ...


class ArkLocalVideoAdapter:
    """Thin wrapper: the single place that touches ArkGateway private methods."""

    def __init__(self, gateway: Any) -> None:
        self._gateway, self._routes = gateway, {}

    def resolve_channel(self, model_id: str) -> str | None:
        route = self._gateway._resolve_ark_route("video", model_id)
        channel_id = getattr(route, "channel_id", None) if route is not None else None
        if channel_id is not None:
            self._routes[channel_id] = route
        return channel_id

    async def submit_video(self, *, channel_id: str, prompt: str, duration: int, resolution: str, aspect_ratio: str) -> Any:
        return await self._gateway._local_video_submit(self._routes[channel_id], prompt=prompt, duration=duration,
                                                       resolution=resolution, aspect_ratio=aspect_ratio)


def adapter_submit(adapter: Any) -> Submit:
    async def submit(*, channel_id: str, decision: Mapping[str, Any], shot: Mapping[str, Any],
                     lora_selections: list[dict[str, Any]] | None = None) -> Any:
        if adapter.resolve_channel(shot["model_id"]) != channel_id:
            raise Fl2vaDispatchError("submit", "CHANNEL_MISMATCH", "model does not resolve to the decided local video channel")
        # W3894: LoRA reaches the ComfyUI workflow through the existing task-scoped generation options
        # (provider -> apply_template -> inject_loras at the template's declared LoRA anchor).
        from app.services.comfyui.options import generation_options
        with generation_options({"lora_selections": list(lora_selections or [])}):
            return await adapter.submit_video(channel_id=channel_id, prompt=shot["prompt"], duration=shot["duration"],
                                              resolution=shot["resolution"], aspect_ratio=shot["aspect_ratio"])
    return submit


def _default_lora_gate() -> Callable[..., str | None]:
    from app.services.comfyui.dispatch import lora_dispatch_blocker
    return lora_dispatch_blocker


def _lora_selections(approved: list[Mapping[str, Any]], policy: Any, inventory_path: Any) -> list[dict[str, Any]]:
    """Preflight-approved refs -> ComfyUI LoRA selections (inventory file name, default strength), in job order."""
    from app.services import h3_lora_adapter as lora_adapter
    selections = []
    for ref in approved:
        try:
            # restricted handling was already enforced by preflight (allow flag + ack + user decision record)
            info = lora_adapter.resolve_h3_lora({"id": ref["id"], "sha256": ref["sha256"]}, allow_restricted=True,
                                                policy=policy, inventory_path=inventory_path)
        except lora_adapter.LoraAdapterError as exc:
            raise Fl2vaDispatchError("lora_gate", exc.code, str(exc)) from None
        selections.append({"lora": info["name"], "strength_model": 1.0})
    return selections


def _default_submit() -> Submit:
    from app.services import ark
    return adapter_submit(ArkLocalVideoAdapter(ark.get_ark()))


async def dispatch_fl2va(job: Any, *, shot: Any, registry: Any, authorization: Any) -> dict[str, Any]:
    """Public entry: production table + real gateway only; nothing injectable from the request layer."""
    return await _dispatch_internal(job, shot=shot, registry=registry, authorization=authorization)


def _preflight_job(job: Any, authorization: Any) -> Any:
    if isinstance(job, dict):
        if "gpu_authorized" in job:
            raise Fl2vaDispatchError("request", "JOB_SELF_AUTHORIZATION", "job may not carry gpu_authorized; pass a GpuAuthorization")
        return {**job, "gpu_authorized": _authorized(authorization)}
    return job


async def _dispatch_internal(job: Any, *, shot: Any, registry: Any, authorization: Any, submit: Submit | None = None,
                             table: Any = _DEFAULT, policy: Mapping[str, Mapping[str, Any]] | None = None,
                             decisions_path: Any = None, inventory_path: Any = None,
                             lora_gate: Callable[..., str | None] | None = None) -> dict[str, Any]:
    """Internal/test path: dependency injection lives here only."""
    clean_shot = _check_shot(shot)
    pf_job = _preflight_job(job, authorization)

    def _gpu_enabled(stage: str, cause: str) -> dict[str, Any]:
        try:
            checked = preflight(pf_job, registry=registry, policy=policy, decisions_path=decisions_path,
                                inventory_path=inventory_path)
        except Fl2vaPreflightError as exc:
            raise Fl2vaDispatchError(stage, exc.code, str(exc)) from None
        if checked.get("ok") is not True or checked.get("gpu_enabled") is not True:
            raise Fl2vaDispatchError(stage, cause, "dispatch needs gpu_enabled=True (registered manifest, existing route log, "
                                                   "caller GpuAuthorization)")
        return checked

    approved = list(_gpu_enabled("preflight", "GPU_NOT_ENABLED").get("lora_refs") or [])

    manifest_id = job["manifest_id"]
    adapter = None
    from app.services import fl2va_real_route
    real = fl2va_real_route.registered() if table is _DEFAULT else ()
    if real:
        decision, adapter = _select_real(real, manifest_id)
    else:
        decision = _select_table(job, table, manifest_id, registry, policy, decisions_path, inventory_path)

    channel_id = ENGINE_CHANNELS.get(decision["engine"])
    if channel_id not in LOCAL_VIDEO_CHANNEL_IDS:
        raise Fl2vaDispatchError("route", "CHANNEL_UNSUPPORTED", f"engine {decision['engine']!r} has no local video channel")
    selections: list[dict[str, Any]] = []
    if approved:
        if channel_id != LOCAL_COMFYUI_VIDEO_CHANNEL_ID:
            raise Fl2vaDispatchError("lora_gate", "LORA_CHANNEL_UNSUPPORTED",
                                     f"engine {decision['engine']!r} has no workflow LoRA anchor; only the local ComfyUI video "
                                     "workflow accepts LoRA")
        selections = _lora_selections(approved, policy, inventory_path)
        blocker = (lora_gate or _default_lora_gate())(
            "video", clean_shot["model_id"], selections, allow_restricted=job.get("allow_restricted") is True,
            restricted_ack_ids=job.get("restricted_ack_ids"))
        if blocker:
            cause = blocker.split(":", 1)[0].strip() or "LORA_GATE_REFUSED"
            raise Fl2vaDispatchError("lora_gate", cause, blocker)
    if submit is None and decision.get("data_source") != "REAL":
        raise Fl2vaDispatchError("route", "MOCK_ROUTE_REAL_SUBMIT", "a MOCK route decision may not drive the real gateway")
    if submit is None and adapter is not None:
        submit = adapter_submit(adapter)

    _gpu_enabled("submit", "GPU_DISABLED_BEFORE_SUBMIT")
    result = await _submit(submit, channel_id, decision, clean_shot, manifest_id, selections)
    return {**result, "lora_injected": [ref["id"] for ref in approved]}


def _select_real(real: Any, manifest_id: str) -> tuple[dict[str, Any], Any]:
    own = sorted((r for r in real if r.manifest_id == manifest_id and r.available is True), key=lambda r: (r.est_cost, r.route_id))
    if not own:
        raise Fl2vaDispatchError("route", "NO_ELIGIBLE_ROUTE", "no available REAL route serves this manifest")
    r = own[0]
    return ({"selected": r.route_id, "engine": r.engine, "manifest_id": manifest_id, "est_cost": r.est_cost,
             "basis": "OPERATOR_DECLARED", "data_source": "REAL", "preflight": {"ok": True}}, r.adapter)


def _select_table(job: Any, table: Any, manifest_id: str, registry: Any, policy: Any, decisions_path: Any,
                  inventory_path: Any) -> dict[str, Any]:
    # H3 S3b-2: production default is manifest-driven (empty registry fails closed; no mock fallback).
    rows = manifest_route_rows(registry) if table is _DEFAULT else table
    if isinstance(rows, (list, tuple)):
        if not all(isinstance(r, Mapping) for r in rows):
            raise Fl2vaDispatchError("route", "ROUTE_TABLE_INVALID", "route table contains a malformed row")
        own = [r for r in rows if r.get("manifest_id") == manifest_id]
    else:
        own = rows
    request = {k: job[k] for k in _ROUTE_REQUEST_KEYS if k in job}
    try:
        decision = select_route(request, registry=registry, table=own, policy=policy, decisions_path=decisions_path,
                                inventory_path=inventory_path)
    except Fl2vaRouteError as exc:
        raise Fl2vaDispatchError("route", exc.code, str(exc)) from None
    if decision.get("manifest_id") != manifest_id or decision.get("preflight", {}).get("ok") is not True:
        raise Fl2vaDispatchError("route", "ROUTE_DECISION_INCONSISTENT", "route decision does not belong to this job")
    return decision


async def _submit(submit: Submit | None, channel_id: str, decision: Mapping[str, Any], clean_shot: dict[str, Any],
                  manifest_id: str, selections: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    extra = {"lora_selections": selections} if selections else {}   # baseline clips keep the original submit contract
    try:
        task_id = await (submit or _default_submit())(channel_id=channel_id, decision=decision, shot=clean_shot, **extra)
    except Fl2vaDispatchError:
        raise
    except Exception as exc:  # never a success; fixed text only, raw detail stays on __cause__
        if _definitely_not_sent(exc):
            raise Fl2vaDispatchError("submit", "SUBMIT_FAILED", f"submit rejected ({type(exc).__name__})") from exc
        raise Fl2vaDispatchError("submit", "SUBMIT_UNCONFIRMED",
                                 f"submit outcome unknown ({type(exc).__name__}); engine may hold the job, reconcile before retry",
                                 retry_safe=False) from exc
    if not _nonempty(task_id):
        raise Fl2vaDispatchError("submit", "SUBMIT_NO_TASK_ID", "submit returned no task id", retry_safe=False)

    return {"task_id": task_id, "channel_id": channel_id, "route_id": decision["selected"], "engine": decision["engine"],
            "manifest_id": manifest_id, "est_cost": decision["est_cost"], "estimated": True, "basis": decision["basis"],
            "data_source": decision["data_source"], "delivered": False}
