"""ComfyUI ProviderAdapter：把 PRINTFILM 的 ProviderRequest 轉成 Workflow Template 的 API Prompt。

安全與一致性（Round 02 SEC-01～SEC-03）：
- prompt_id 由 operation／idempotency key 以 UUIDv5 決定；提交前先在 `/api/jobs`、`/queue`、`/history` 查找，
  已存在就只追蹤原工作，不再送出。同一進程內以 (origin, prompt_id) 鎖序列化「查詢→送出」，避免競態重複送出。
- 每個工作的 extra_data 帶有簽章契約（contract.py）：固定 workflow@version、Template 雜湊、輸出類型與合法輸出節點、
  請求指紋。同一 operation_id 但參數不同 → IDEMPOTENCY_CONFLICT；重試／Poll／Deliver 一律依契約，不重新挑 Template。
- 參考圖：平台本機 /static 檔案限制在 STATIC_ROOT 內讀取；遠端網址走 safe_fetch（SSRF／DNS Rebinding／Redirect／大小／內容）。
- 取消只針對契約驗證通過的自己的工作；不使用全域 interrupt。
- 送出之後任何「無法確認上游狀態」的錯誤（HTTP 5xx、回應格式錯誤、連線中斷）都以 ComfyUIUnconfirmedError
  （httpx.TransportError）拋出，讓呼叫端保留 GPU Lease；只有確認終態（失敗／取消／確認已不在佇列）才拋 RuntimeError。
"""
from __future__ import annotations

import asyncio
import hashlib
import time
import weakref
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from app.services.identity_reference_runtime import inspect_uploads, note_upload, record_submission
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
    register_provider_adapter,
)

from .client import ComfyUIClient, ComfyUIError
from .contract import (
    CLIENT_ID,
    PROMPT_ID_NAMESPACE,  # noqa: F401 - 相容舊匯入
    TaskContract,
    prompt_id_for,
    read_contract,
    request_fingerprint,
    resolve_prompt_id,
    template_digest,
)
from .graph import WorkflowError, apply_template, parse_lora_selections, parse_size, validate_prompt_against_object_info
from .options import current_generation_options
from .workflow_registry import WorkflowRegistryError, compatibility, get_workflow_registry

MAX_REFERENCE_BYTES = 32 * 1024 * 1024
MAX_ASSETS = 16
_VIDEO_EXT = {".webm": "video/webm", ".mp4": "video/mp4", ".mov": "video/quicktime", ".gif": "image/gif", ".webp": "image/webp"}
_IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_OBJECT_INFO_TTL = 60.0
_object_info_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_DEFINITIVE_CODES = frozenset({"COMFYUI_PROMPT_INVALID", "COMFYUI_UPLOAD_FAILED"})
_LOST_POLLS = 6
_locks: "weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock]" = weakref.WeakValueDictionary()

__all__ = ["CLIENT_ID", "ComfyUIProviderAdapter", "ComfyUIUnconfirmedError", "prompt_id_for", "register_comfyui_adapter",
           "cached_object_info"]


class ComfyUIUnconfirmedError(httpx.TransportError):
    """送出後無法確認 ComfyUI 工作狀態；工作可能仍在 GPU 上執行，呼叫端必須保留 GPU Lease。"""


def _lock_for(origin: str, prompt_id: str) -> asyncio.Lock:
    key = (origin, prompt_id)
    lock = _locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _locks[key] = lock
    return lock


async def cached_object_info(client: ComfyUIClient, *, refresh: bool = False) -> dict[str, Any]:
    cached = _object_info_cache.get(client.origin)
    if cached and not refresh and time.monotonic() - cached[0] < _OBJECT_INFO_TTL:
        return cached[1]
    info = await client.object_info()
    _object_info_cache[client.origin] = (time.monotonic(), info)
    return info


def _history_status(history: dict[str, Any] | None) -> tuple[str, str]:
    """history 項目 → (provider 狀態, 錯誤訊息)。"""
    if not history:
        return "unknown", ""
    status = history.get("status") or {}
    messages = status.get("messages") or []
    for entry in messages:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2 and entry[0] == "execution_interrupted":
            return "cancelled", "已中斷"
    if status.get("status_str") == "error":
        for entry in messages:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2 and entry[0] == "execution_error":
                data = entry[1] if isinstance(entry[1], dict) else {}
                return "failed", f"{data.get('node_type') or ''}: {str(data.get('exception_message') or '')[:300]}".strip(": ")
        return "failed", "ComfyUI 執行失敗"
    if status.get("completed") or status.get("status_str") == "success":
        return "succeeded", ""
    return "running", ""


def _safe_output_name(filename: str, subfolder: str) -> bool:
    """輸出檔名與子資料夾不得含路徑分隔、上層目錄、絕對路徑或磁碟代號。"""
    if not filename or any(ch in filename for ch in ("/", "\\", "\x00", ":")) or filename in {".", ".."}:
        return False
    if subfolder:
        norm = subfolder.replace("\\", "/")
        if norm.startswith("/") or ":" in norm or "\x00" in norm or ".." in norm.split("/"):
            return False
    return True


def _assets(client: ComfyUIClient, history: dict[str, Any], contract: TaskContract) -> list[ProviderAsset]:
    """只取契約固定的輸出節點與輸出類型；沒有宣告輸出節點就沒有任何產物（不回退到「全部節點」）。"""
    wanted = set(contract.output_nodes)
    if not wanted:
        return []
    table = _VIDEO_EXT if contract.output_type == "video" else _IMAGE_EXT
    assets: list[ProviderAsset] = []
    for node_id, output in (history.get("outputs") or {}).items():
        if str(node_id) not in wanted or not isinstance(output, dict):
            continue
        for key in ("images", "videos", "gifs", "video", "animated"):
            for item in output.get(key) or []:
                if not isinstance(item, dict) or item.get("type") != "output":
                    continue
                filename = str(item.get("filename") or "")
                subfolder = str(item.get("subfolder") or "")
                media = table.get(Path(filename).suffix.casefold())
                if media is None or not _safe_output_name(filename, subfolder):
                    continue
                assets.append(ProviderAsset(uri=client.view_url(filename, subfolder, "output"), media_type=media,
                                            metadata={"node_id": str(node_id), "filename": filename}))
                if len(assets) >= MAX_ASSETS:
                    return assets
    return assets


def _platform_static_path(url: str) -> Path | None:
    """只有「平台自己的 /static 素材」才直接讀檔：相對路徑，或主機屬於平台（PUBLIC_BASE_URL／CORS／loopback）。"""
    from app.config import get_settings
    from app.services import storage

    text = str(url).strip()
    from app.services import private_media as _pm

    signed = _pm.resolve_ref_url(text)
    if signed is not None:
        return signed
    if text.startswith("/static/"):
        path = text.split("?", 1)[0].removeprefix("/static/")
    else:
        parsed = urlsplit(text)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password \
                or not parsed.path.startswith("/static/"):
            return None
        settings = get_settings()
        hosts = {"localhost", "127.0.0.1", "::1"}
        for origin in [settings.public_base_url, *(o.strip() for o in str(settings.cors_origins or "").split(","))]:
            host = urlsplit(str(origin)).hostname
            if host:
                hosts.add(host.casefold())
        if parsed.hostname.casefold() not in hosts:
            return None
        path = parsed.path.removeprefix("/static/")
    from app.services import private_media

    private = private_media.resolve_private("/static/" + unquote(path))
    if private is not None:
        return private
    return storage.confine_to_static(storage.STATIC_ROOT / unquote(path))


async def _reference_bytes(url: str) -> tuple[bytes, str]:
    """讀取並驗證參考圖：平台本機素材（限制在 STATIC_ROOT）直接讀檔，其餘經 safe_fetch；兩者都驗證實際內容。"""
    from app.services.safe_fetch import SafeFetchError, fetch_image, verify_image_bytes

    try:
        local = _platform_static_path(url)
        if local is not None:
            if not local.is_file():
                raise WorkflowError("REFERENCE_NOT_FOUND", "找不到參考圖檔案")
            if local.stat().st_size > MAX_REFERENCE_BYTES:
                raise WorkflowError("REFERENCE_TOO_LARGE", "參考圖超過 32 MiB")
            data = await asyncio.to_thread(local.read_bytes)
            suffix, _mime = verify_image_bytes(data, max_bytes=MAX_REFERENCE_BYTES)
            return data, suffix
        return await fetch_image(str(url), max_bytes=MAX_REFERENCE_BYTES)
    except SafeFetchError as exc:
        raise WorkflowError(exc.code, str(exc).split(": ", 1)[-1]) from None


_H3_FPS, _H3_FRAME_STEP, _H3_MIN_FRAMES, _H3_MAX_FRAMES, _H3_DEFAULT_FRAMES = 24, 17, 5, 362, 124


_REF2VA_DIMENSIONS = {
    "480p": {"9:16": (480, 864), "16:9": (864, 480), "1:1": (640, 640),
             "3:4": (480, 640), "4:3": (640, 480)},
    "720p": {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (960, 960),
             "3:4": (720, 960), "4:3": (960, 720)},
}


def _ref2va_dimensions(template: dict, params: dict, values: dict) -> dict:
    """Apply the Ref2VA canvas to native video and any separate latent node."""
    resolution = str(params.get("resolution") or "480p").strip().lower()
    ratio = str(params.get("aspect_ratio") or "16:9").strip()
    dims = _REF2VA_DIMENSIONS.get(resolution, {}).get(ratio)
    explicit_size = parse_size(values.get("size"))
    for index, name in enumerate(("width", "height")):
        if name not in values:
            if params.get(name) not in (None, ""):
                values[name] = params[name]
            elif dims is not None and not explicit_size:
                values[name] = dims[index]

    parameters = dict(template["parameters"])
    for name in ("width", "height"):
        spec = parameters[name]
        targets = [list(target) for target in spec.get("targets", [])]
        for node_id, node in template["prompt"].items():
            if node["class_type"] in {"MiniMaxH3ReferenceToVideo", "EmptyMiniMaxH3LatentAV"}:
                target = [node_id, name]
                if target not in targets:
                    targets.append(target)
        parameters[name] = {**spec, "multiple_of": 16, "targets": targets}
    return {**template, "parameters": parameters}


def length_from_duration(seconds: Any) -> int:
    """秒數 → MiniMax H3 影格數：24 fps，落在官方範本 (n % 17 == 5) 的格點上，上限 362（訓練範圍）；無法解析則用預設 124（約 5 秒）。"""
    try:
        frames = max(_H3_MIN_FRAMES, round(float(seconds) * _H3_FPS))
    except (TypeError, ValueError, OverflowError):
        return _H3_DEFAULT_FRAMES
    frames += (_H3_MIN_FRAMES - frames % _H3_FRAME_STEP) % _H3_FRAME_STEP
    return min(frames, _H3_MAX_FRAMES)


class ComfyUIProviderAdapter(ProviderAdapter):
    """ComfyUI 圖片／影片 Workflow；Template 由 Workflow Registry 依模型與輸入選擇，並在提交時固定。"""

    adapter_id = "comfyui.workflow.v1"
    protocols = ("comfyui",)
    api_formats = ("comfyui",)
    supported_capabilities = ("image", "video")

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None, poll_interval: float = 1.0):
        self._transport = transport
        self._poll_interval = poll_interval

    def _client(self, connection: ProviderConnection) -> ComfyUIClient:
        return ComfyUIClient(connection.base_url, transport=self._transport)

    async def probe(self, connection: ProviderConnection) -> ProviderProbeResult:
        client = self._client(connection)
        started = time.monotonic()
        try:
            await client.system_stats()
            info = await cached_object_info(client)
        except (ComfyUIError, httpx.HTTPError) as exc:
            return ProviderProbeResult(reachable=False, message=str(exc)[:200], error_code=getattr(exc, "code", type(exc).__name__),
                                       readiness_state="UNAVAILABLE")
        latency = (time.monotonic() - started) * 1000
        registry = get_workflow_registry()
        usable = [t for t in registry.active_templates() if connection.upstream_model in t.served_model_ids
                  and compatibility(t, info)["status"] == "COMPATIBLE"]
        if not usable:
            return ProviderProbeResult(reachable=True, latency_ms=latency, model_found=False, readiness_state="UNAVAILABLE",
                                       error_code="WORKFLOW_REQUIRED", message="沒有可在此 ComfyUI 執行的 Workflow Template")
        return ProviderProbeResult(reachable=True, latency_ms=latency, model_found=True, readiness_state="READY",
                                   available_models=(connection.upstream_model,))

    def capabilities(self, connection: ProviderConnection, model_id: str) -> ProviderCapabilities:
        kinds = {t.output_type for t in get_workflow_registry().active_templates() if model_id in t.served_model_ids}
        return ProviderCapabilities(supported_capabilities=frozenset(kinds), supports_polling=True, supports_cancel=True)

    def effective_capabilities(self, connection: ProviderConnection, model_id: str, probe: ProviderProbeResult) -> ProviderCapabilities:
        return self.capabilities(connection, model_id)

    async def _upload_references(self, client: ComfyUIClient, urls: list[str | None]) -> list[str | None]:
        names: list[str | None] = []
        for url in urls:
            if url is None:
                names.append(None)
                continue
            data, suffix = await _reference_bytes(str(url))
            note_upload(data)
            digest = hashlib.sha256(data).hexdigest()[:24]
            names.append(await client.upload_image(data, f"pf_{digest}{suffix}", subfolder="filmprint", overwrite=True))
        return names

    @staticmethod
    def _slot_references(template, params: dict[str, Any]) -> list[str | None]:
        """依 Template 的 reference_media 槽位（param）分派參考媒體；有提供卻沒有槽位可用就拒絕，不靜默忽略。"""
        pool: dict[str, list[str]] = {"first_frame": [], "last_frame": [], "reference_images": []}
        for name in ("first_frame", "last_frame"):
            if str(params.get(name) or "").strip():
                pool[name].append(str(params[name]).strip())
        pool["reference_images"] = [str(u).strip() for u in (params.get("reference_images") or []) if str(u).strip()]
        slots = template.data.get("reference_media") or []
        slot_params = {str(slot.get("param") or "reference_images") for slot in slots}
        # 沒有專屬 first/last_frame 槽位時（如 Ref2VA），首／尾幀併入一般參考圖槽位：首幀在前、尾幀在後
        if "first_frame" not in slot_params and "reference_images" in slot_params:
            pool["reference_images"] = pool.pop("first_frame") + pool["reference_images"]
            pool["first_frame"] = []
        if "last_frame" not in slot_params and "reference_images" in slot_params:
            pool["reference_images"] = pool["reference_images"] + pool.pop("last_frame")
            pool["last_frame"] = []
        assigned: list[str | None] = []
        for slot in slots:
            queue = pool.get(str(slot.get("param") or "reference_images"))
            assigned.append(queue.pop(0) if queue else None)
        leftover = [name for name, queue in pool.items() if queue]
        if leftover:
            raise WorkflowError("REFERENCE_UNSUPPORTED", f"Workflow {template.key} 沒有可接收 {'、'.join(leftover)} 的槽位")
        while assigned and assigned[-1] is None:
            assigned.pop()
        return assigned

    async def _find_job(self, client: ComfyUIClient, prompt_id: str) -> tuple[str, dict[str, Any] | None] | None:
        """在 /api/jobs、/queue、/history 找這個 prompt_id；回傳 (位置, extra_data)，都找不到回傳 None。"""
        queue = await client.queue()
        for where, items in (("running", queue.get("queue_running") or []), ("pending", queue.get("queue_pending") or [])):
            for item in items:
                if isinstance(item, (list, tuple)) and len(item) >= 4 and item[1] == prompt_id:
                    return where, item[3] if isinstance(item[3], dict) else {}
        history = await client.history(prompt_id)
        if history is not None:
            prompt_tuple = history.get("prompt") or []
            return "history", prompt_tuple[3] if len(prompt_tuple) >= 4 and isinstance(prompt_tuple[3], dict) else {}
        if await client.job(prompt_id) is not None:
            return "transition", None  # 在 jobs 中但剛好不在 queue／history（狀態轉換瞬間）
        return None

    async def _existing_contract(self, client: ComfyUIClient, prompt_id: str):
        """回傳 (location, contract)；轉換瞬間重試幾次，仍無法驗證契約就以 Unconfirmed 失敗（保留 Lease）。"""
        for attempt in range(6):
            found = await self._find_job(client, prompt_id)
            if found is None:
                return None
            where, extra = found
            if where != "transition":
                contract = read_contract(extra, prompt_id=prompt_id)
                if contract is None:
                    raise WorkflowError("IDEMPOTENCY_FOREIGN_JOB", "ComfyUI 已有相同 ID 的工作，但不是此平台提交的（契約缺失或簽章不符）")
                return where, contract
            await asyncio.sleep(min(self._poll_interval, 0.3) if self._poll_interval else 0)
        raise ComfyUIUnconfirmedError("COMFYUI_UNCONFIRMED: 無法確認既有工作的契約")

    async def submit(self, connection: ProviderConnection, request: ProviderRequest) -> ProviderSubmission:
        client = self._client(connection)
        params = dict(request.parameters)
        options = current_generation_options()
        output_type = request.capability
        registry = get_workflow_registry()
        has_reference = bool([u for u in (params.get("reference_images") or []) if str(u).strip()]
                             or str(params.get("first_frame") or "").strip() or str(params.get("last_frame") or "").strip())
        try:
            selected = registry.select(connection.upstream_model, output_type=output_type, has_reference=has_reference,
                                       workflow_id=options.get("workflow_id"))
        except WorkflowRegistryError as exc:
            raise WorkflowError(exc.code, str(exc)) from None
        key = request.idempotency_key or request.operation_id
        prompt_id = prompt_id_for(key)
        fingerprint = request_fingerprint(model_id=connection.upstream_model, capability=output_type, parameters=params, options=options)
        posted = False
        try:
            async with _lock_for(client.origin, prompt_id):
                existing = await self._existing_contract(client, prompt_id)
                if existing is not None:
                    contract = existing[1]
                    try:
                        if contract.fingerprint != fingerprint or contract.output_type != output_type:
                            raise WorkflowError("IDEMPOTENCY_CONFLICT", "同一個 operation_id 已用不同的參數提交過，拒絕沿用其結果")
                        template = self._pinned_template(contract)
                    except WorkflowError as exc:
                        if existing[0] in {"running", "pending"}:
                            # 原工作仍在 GPU 上：拒絕新請求，但不得讓呼叫端釋放租約
                            raise ComfyUIUnconfirmedError(f"COMFYUI_UNCONFIRMED: 原工作仍在執行；{exc}") from exc
                        raise
                    applied_meta: dict[str, Any] = {"workflow": contract.workflow, "prompt_id": prompt_id, "resubmitted": True}
                else:
                    template = selected
                    contract = TaskContract(prompt_id=prompt_id, operation_id=request.operation_id, workflow=template.key,
                                            template_sha256=template_digest(template.data), output_type=output_type,
                                            output_nodes=tuple(sorted({str(o.get("node")) for o in template.data.get("outputs") or []})),
                                            fingerprint=fingerprint)
                    if not contract.output_nodes:
                        raise WorkflowError("WORKFLOW_OUTPUT_UNDECLARED", f"Workflow {template.key} 沒有宣告輸出節點")
                    applied_meta = {"workflow": template.key, "prompt_id": prompt_id, "resubmitted": False}
                    loras = parse_lora_selections(options.get("lora_selections"))
                    info = await cached_object_info(client, refresh=True)
                    values = {"prompt": params.get("prompt") or "", "size": params.get("size")}
                    if params.get("duration") not in (None, ""):
                        values["length"] = length_from_duration(params["duration"])
                    for name in ("seed", "steps", "cfg", "width", "height", "megapixels"):
                        if options.get(name) not in (None, ""):
                            values[name] = options[name]
                    render_template = template.data
                    if template.data.get("model_family") == "minimax-h3-ref2va":
                        render_template = _ref2va_dimensions(render_template, params, values)
                    slot_urls = self._slot_references(template, params)
                    # 先以佔位名稱套用並驗證，確定可執行後才上傳參考圖，失敗時不留下多餘檔案
                    placeholder = [None if u is None else f"filmprint/pending_{i}.png" for i, u in enumerate(slot_urls)]
                    applied = apply_template(render_template, values, reference_names=placeholder, loras=loras)
                    problems = list(validate_prompt_against_object_info(applied.prompt, info))
                    if problems:
                        first = problems[0]
                        raise WorkflowError("WORKFLOW_INCOMPATIBLE" if first["code"] != "VALUE_NOT_AVAILABLE" else "MISSING_DEPENDENCY",
                                            "；".join(p["message"] for p in problems[:5]), detail=problems)
                    names = await self._upload_references(client, slot_urls)
                    applied = apply_template(render_template, {**values, "seed": applied.seed}, reference_names=names, loras=loras)
                    identity = inspect_uploads()  # 角色母版沒有上傳就不送出 Workflow
                    posted = True  # 從這裡開始，回應遺失也可能已經入列
                    try:
                        await client.submit_prompt(applied.prompt, prompt_id=prompt_id, client_id=CLIENT_ID,
                                                   extra_data={"filmprint": contract.to_extra()})
                    except ComfyUIError as exc:
                        await record_submission(identity, provider="comfyui", endpoint=client.origin + "/prompt",
                                                status_code=exc.status_code, accepted=False, error=exc.code)
                        raise
                    await record_submission(identity, provider="comfyui", endpoint=client.origin + "/prompt", status_code=200, accepted=True)
                    applied_meta.update(seed=applied.seed, loras=applied.loras, parameters=applied.parameters,
                                        graph_nodes=sorted({n["class_type"] for n in applied.prompt.values()}))
                posted = True
            if output_type == "video" and not params.get("wait"):
                return ProviderSubmission(status="queued", provider_task_id=prompt_id, metadata=applied_meta)
            deadline = time.monotonic() + float(params.get("timeout") or 900)
            lost = 0
            while True:
                result = await self._result(client, prompt_id, template, contract, applied_meta)
                if result.status in {"succeeded", "failed", "cancelled"}:
                    if result.status != "succeeded":
                        raise RuntimeError(f"COMFYUI_{result.status.upper()}: {result.error_message or result.status}")
                    return ProviderSubmission(status="succeeded", provider_task_id=prompt_id, result=result, metadata=applied_meta)
                lost = lost + 1 if result.error_code == "COMFYUI_JOB_NOT_FOUND" else 0
                if lost >= _LOST_POLLS:
                    # /api/jobs、/queue、/history 連續都找不到：不在執行中（ComfyUI 重啟或紀錄清除），可確認終止
                    raise RuntimeError("COMFYUI_JOB_LOST: ComfyUI 已找不到此工作（可能已重啟），確認未在執行")
                if time.monotonic() >= deadline:
                    cancelled = await self.cancel(connection, prompt_id)
                    if cancelled.status == "cancelled":
                        raise RuntimeError("COMFYUI_TIMEOUT_CANCELLED: 生成逾時，已取消此工作")
                    raise httpx.ReadTimeout("COMFYUI_WAIT_TIMEOUT: 生成逾時且無法確認取消")
                await asyncio.sleep(self._poll_interval)
        except ComfyUIError as exc:
            if exc.code in _DEFINITIVE_CODES:
                raise
            raise ComfyUIUnconfirmedError(f"COMFYUI_UNCONFIRMED: {exc}" + ("（送出後失去回應）" if posted else "")) from exc

    @staticmethod
    def _pinned_template(contract: TaskContract):
        """依契約取回「提交當時」的 Template；版本不存在或內容被改動就拒絕，不切換到其他版本。"""
        workflow_id, _, version = contract.workflow.partition("@")
        try:
            template = get_workflow_registry().get(workflow_id, version)
        except WorkflowRegistryError:
            raise WorkflowError("WORKFLOW_VERSION_MISSING", f"提交時使用的 Workflow {contract.workflow} 已不存在") from None
        if template_digest(template.data) != contract.template_sha256:
            raise WorkflowError("WORKFLOW_VERSION_CHANGED", f"Workflow {contract.workflow} 的內容在提交後被改動，拒絕沿用")
        return template

    async def _result(self, client: ComfyUIClient, prompt_id: str, template, contract: TaskContract,
                      meta: dict[str, Any]) -> ProviderResult:
        history = await client.history(prompt_id)
        if history is None:
            if await self._find_job(client, prompt_id) is None:
                return ProviderResult(status="unknown", provider_task_id=prompt_id, error_code="COMFYUI_JOB_NOT_FOUND",
                                      error_message="ComfyUI 找不到此工作（可能已重啟）")
            job = await client.job(prompt_id)
            return ProviderResult(status="queued" if (job or {}).get("status") == "pending" else "running", provider_task_id=prompt_id)
        status, message = _history_status(history)
        if status != "succeeded":
            return ProviderResult(status=status, provider_task_id=prompt_id, error_code=f"COMFYUI_{status.upper()}", error_message=message)
        assets = _assets(client, history, contract)
        if not assets:
            return ProviderResult(status="failed", provider_task_id=prompt_id, error_code="COMFYUI_NO_OUTPUT",
                                  error_message="ComfyUI 完成但沒有 Template 宣告的輸出")
        times = [e[1].get("timestamp") for e in (history.get("status") or {}).get("messages") or []
                 if isinstance(e, (list, tuple)) and len(e) >= 2 and isinstance(e[1], dict) and e[0] in {"execution_start", "execution_success"}]
        usage = {"engine": "comfyui", "workflow": contract.workflow, "prompt_id": prompt_id, "output_type": contract.output_type,
                 **({"execution_ms": times[-1] - times[0]} if len(times) >= 2 else {}),
                 **{k: meta[k] for k in ("seed", "loras", "parameters", "graph_nodes") if k in meta}}
        return ProviderResult(status="succeeded", provider_task_id=prompt_id, assets=tuple(assets), usage=usage)

    async def poll(self, connection: ProviderConnection, provider_task_id: str) -> ProviderResult:
        """依「提交時寫入工作的契約」判斷輸出；不是 PRINTFILM 契約的工作一律不交付。"""
        client = self._client(connection)
        prompt_id = resolve_prompt_id(provider_task_id)
        found = await self._find_job(client, prompt_id)
        if found is None:
            return ProviderResult(status="unknown", provider_task_id=prompt_id, error_code="COMFYUI_JOB_NOT_FOUND")
        where, extra = found
        contract = read_contract(extra, prompt_id=prompt_id) if extra is not None else None
        if where != "transition" and contract is None:
            return ProviderResult(status="unknown", provider_task_id=prompt_id, error_code="COMFYUI_JOB_NOT_OWNED",
                                  error_message="此 ComfyUI 工作沒有有效的 PRINTFILM 契約，拒絕交付")
        if where in {"running", "pending", "transition"}:
            return ProviderResult(status="queued" if where == "pending" else "running", provider_task_id=prompt_id)
        history = await client.history(prompt_id)
        status, message = _history_status(history)
        if status != "succeeded":
            return ProviderResult(status=status, provider_task_id=prompt_id, error_message=message,
                                  error_code=f"COMFYUI_{status.upper()}" if status in {"failed", "cancelled"} else "")
        assets = _assets(client, history or {}, contract)  # type: ignore[arg-type]
        if not assets:
            return ProviderResult(status="failed", provider_task_id=prompt_id, error_code="COMFYUI_NO_OUTPUT",
                                  error_message="ComfyUI 完成但沒有契約宣告的輸出")
        usage = {"engine": "comfyui", "workflow": contract.workflow, "prompt_id": prompt_id,  # type: ignore[union-attr]
                 "output_type": contract.output_type}  # type: ignore[union-attr]
        return ProviderResult(status="succeeded", provider_task_id=prompt_id, assets=tuple(assets), usage=usage)

    async def _owned(self, client: ComfyUIClient, prompt_id: str) -> bool | None:
        """工作是否是 PRINTFILM 提交的（契約簽章驗證）；None 代表找不到。"""
        found = await self._find_job(client, prompt_id)
        if found is None:
            return None
        where, extra = found
        if where == "transition":
            return None
        return read_contract(extra, prompt_id=prompt_id) is not None

    async def cancel(self, connection: ProviderConnection, provider_task_id: str) -> ProviderResult:
        client = self._client(connection)
        provider_task_id = resolve_prompt_id(provider_task_id)  # 取消流程可能只持有 operation_id
        owned = await self._owned(client, provider_task_id)
        if owned is False:
            return ProviderResult(status="unknown", provider_task_id=provider_task_id, error_code="COMFYUI_JOB_NOT_OWNED",
                                  error_message="此 ComfyUI 工作不屬於 PRINTFILM，拒絕取消")
        if owned is None:
            return ProviderResult(status="unknown", provider_task_id=provider_task_id, error_code="COMFYUI_JOB_NOT_FOUND")
        await client.cancel_job(provider_task_id)
        for _ in range(30):
            history = await client.history(provider_task_id)
            job = await client.job(provider_task_id)
            if history is not None:
                status, message = _history_status(history)
                if status in {"succeeded", "failed", "cancelled"}:
                    return ProviderResult(status=status, provider_task_id=provider_task_id, error_message=message)
            elif job is None:
                return ProviderResult(status="cancelled", provider_task_id=provider_task_id)  # 已自佇列移除
            await asyncio.sleep(0.5 if self._poll_interval else 0)
        return ProviderResult(status="cancel_pending", provider_task_id=provider_task_id)

    async def deliver(self, connection: ProviderConnection, result: ProviderResult) -> ProviderDelivery:
        """交付前再次驗證：產物網址必須是此 ComfyUI 的 /view?type=output，媒體類型符合契約的輸出類型。"""
        if result.status != "succeeded" or not result.assets:
            raise RuntimeError("ComfyUI 工作尚未成功完成")
        client = self._client(connection)
        output_type = str((result.usage or {}).get("output_type") or "")
        if output_type not in {"image", "video"}:
            raise RuntimeError("COMFYUI_DELIVERY_REJECTED: 缺少輸出類型契約")
        table = _VIDEO_EXT if output_type == "video" else _IMAGE_EXT
        for asset in result.assets:
            parsed = urlsplit(asset.uri)
            query = parse_qs(parsed.query)
            filename = (query.get("filename") or [""])[0]
            subfolder = (query.get("subfolder") or [""])[0]
            if (f"{parsed.scheme}://{parsed.netloc}" != client.origin or parsed.path != "/view"
                    or (query.get("type") or [""])[0] != "output" or not _safe_output_name(filename, subfolder)
                    or table.get(Path(filename).suffix.casefold()) != asset.media_type):
                raise RuntimeError("COMFYUI_DELIVERY_REJECTED: 產物不在契約允許的輸出範圍內")
        return ProviderDelivery(assets=result.assets, metadata=dict(result.usage or {}))


_REGISTERED = False


def register_comfyui_adapter() -> None:
    """註冊一次（重複呼叫無害）。"""
    global _REGISTERED
    if _REGISTERED:
        return
    try:
        register_provider_adapter(ComfyUIProviderAdapter())
    except ValueError:
        pass  # 已由其他匯入路徑註冊
    _REGISTERED = True
