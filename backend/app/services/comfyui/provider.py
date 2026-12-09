"""ComfyUI ProviderAdapter：把 PRINTFILM 的 ProviderRequest 轉成 Workflow Template 的 API Prompt。

安全與一致性：
- prompt_id 由 operation／idempotency key 以 UUIDv5 決定；提交前先查 `/api/jobs/{id}`，已存在就不再送出，
  傳輸逾時也不盲目重送，避免重複佔用 GPU。
- 取消只針對自己的 prompt_id，並先確認佇列項目的 client_id 屬於 PRINTFILM；不使用全域 interrupt。
- 等待逾時：先嘗試取消自己的工作；確認取消才回報失敗並釋放 Lease，否則以逾時例外讓呼叫端保留 Lease。
"""
from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
    register_provider_adapter,
)

from .client import ComfyUIClient, ComfyUIError
from .graph import WorkflowError, apply_template, parse_lora_selections, validate_prompt_against_object_info
from .options import current_generation_options
from .workflow_registry import WorkflowRegistryError, compatibility, get_workflow_registry

PROMPT_ID_NAMESPACE = uuid.UUID("0f6b2a52-6c1d-5f6e-9a51-3f5c1f0e7a11")
CLIENT_ID = "filmprint-printfilm"
MAX_REFERENCE_BYTES = 32 * 1024 * 1024
_VIDEO_EXT = {".webm": "video/webm", ".mp4": "video/mp4", ".mov": "video/quicktime", ".gif": "image/gif", ".webp": "image/webp"}
_IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
_OBJECT_INFO_TTL = 60.0
_object_info_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def prompt_id_for(key: str) -> str:
    """同一個 PRINTFILM 操作永遠對應同一個 ComfyUI prompt_id（小寫連字號 UUID）。"""
    return str(uuid.uuid5(PROMPT_ID_NAMESPACE, key))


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


def _assets(client: ComfyUIClient, history: dict[str, Any], template_outputs: list[dict[str, Any]], output_type: str) -> list[ProviderAsset]:
    """只取 Template 宣告的輸出節點；依副檔名判斷媒體類型，不接受其他節點的暫存預覽。"""
    wanted = {str(item.get("node")) for item in template_outputs} or set((history.get("outputs") or {}).keys())
    table = _VIDEO_EXT if output_type == "video" else _IMAGE_EXT
    assets: list[ProviderAsset] = []
    for node_id, output in (history.get("outputs") or {}).items():
        if str(node_id) not in wanted or not isinstance(output, dict):
            continue
        for key in ("images", "videos", "gifs", "video", "animated"):
            for item in output.get(key) or []:
                if not isinstance(item, dict) or item.get("type") != "output":
                    continue
                filename = str(item.get("filename") or "")
                media = table.get(Path(filename).suffix.casefold())
                if not filename or media is None or "/" in filename or "\\" in filename:
                    continue
                assets.append(ProviderAsset(uri=client.view_url(filename, str(item.get("subfolder") or ""), "output"),
                                            media_type=media, metadata={"node_id": str(node_id), "filename": filename}))
    return assets


async def _reference_bytes(url: str) -> tuple[bytes, str]:
    """讀取參考圖：平台本機 /static 檔案直接讀檔；其餘只接受 http(s) 並限制大小。"""
    from app.services import storage

    local = storage.local_path_from_url(url)
    if local is not None and local.is_file():
        data = await asyncio.to_thread(local.read_bytes)
        suffix = local.suffix.casefold() or ".png"
    else:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise WorkflowError("REFERENCE_URL_UNSUPPORTED", "參考圖網址不受支援")
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=False) as client:
            resp = await client.get(url)
        if resp.status_code != 200 or not resp.headers.get("content-type", "").startswith("image/"):
            raise RuntimeError(f"REFERENCE_FETCH_FAILED: HTTP {resp.status_code}")
        data = resp.content
        suffix = {"image/jpeg": ".jpg", "image/webp": ".webp"}.get(resp.headers.get("content-type", "").split(";")[0], ".png")
    if not data or len(data) > MAX_REFERENCE_BYTES:
        raise WorkflowError("REFERENCE_TOO_LARGE", "參考圖為空或超過 32 MiB")
    return data, suffix


class ComfyUIProviderAdapter(ProviderAdapter):
    """ComfyUI 圖片／影片 Workflow；Template 由 Workflow Registry 依模型與輸入選擇。"""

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
        usable = [t for t in registry.templates() if connection.upstream_model in t.served_model_ids
                  and compatibility(t, info)["status"] == "COMPATIBLE"]
        if not usable:
            return ProviderProbeResult(reachable=True, latency_ms=latency, model_found=False, readiness_state="UNAVAILABLE",
                                       error_code="WORKFLOW_REQUIRED", message="沒有可在此 ComfyUI 執行的 Workflow Template")
        return ProviderProbeResult(reachable=True, latency_ms=latency, model_found=True, readiness_state="READY",
                                   available_models=(connection.upstream_model,))

    def capabilities(self, connection: ProviderConnection, model_id: str) -> ProviderCapabilities:
        kinds = {t.output_type for t in get_workflow_registry().templates() if model_id in t.served_model_ids}
        return ProviderCapabilities(supported_capabilities=frozenset(kinds), supports_polling=True, supports_cancel=True)

    def effective_capabilities(self, connection: ProviderConnection, model_id: str, probe: ProviderProbeResult) -> ProviderCapabilities:
        return self.capabilities(connection, model_id)

    async def _upload_references(self, client: ComfyUIClient, urls: list[str]) -> list[str]:
        names: list[str] = []
        for url in urls:
            data, suffix = await _reference_bytes(str(url))
            digest = hashlib.sha256(data).hexdigest()[:24]
            names.append(await client.upload_image(data, f"pf_{digest}{suffix}", subfolder="filmprint", overwrite=True))
        return names

    async def submit(self, connection: ProviderConnection, request: ProviderRequest) -> ProviderSubmission:
        client = self._client(connection)
        params = dict(request.parameters)
        options = current_generation_options()
        refs = [str(u) for u in (params.get("reference_images") or []) if str(u).strip()]
        output_type = request.capability
        try:
            template = get_workflow_registry().select(connection.upstream_model, output_type=output_type,
                                                      has_reference=bool(refs), workflow_id=options.get("workflow_id"))
        except WorkflowRegistryError as exc:
            raise WorkflowError(exc.code, str(exc)) from None
        loras = parse_lora_selections(options.get("lora_selections"))
        key = request.idempotency_key or request.operation_id
        prompt_id = prompt_id_for(key)
        existing = await client.job(prompt_id)
        applied_meta: dict[str, Any] = {"workflow": template.key, "prompt_id": prompt_id, "resubmitted": False}
        if existing is None:
            info = await cached_object_info(client, refresh=True)
            values = {"prompt": params.get("prompt") or "", "size": params.get("size")}
            for name in ("seed", "steps", "cfg", "width", "height", "megapixels"):
                if options.get(name) not in (None, ""):
                    values[name] = options[name]
            # 先以佔位名稱套用並驗證，確定可執行後才上傳參考圖，失敗時不留下多餘檔案
            placeholder = [f"filmprint/pending_{i}.png" for i in range(len(refs))]
            applied = apply_template(template.data, values, reference_names=placeholder, loras=loras)
            problems = [p for p in validate_prompt_against_object_info(applied.prompt, info)]
            if problems:
                first = problems[0]
                raise WorkflowError("WORKFLOW_INCOMPATIBLE" if first["code"] != "VALUE_NOT_AVAILABLE" else "MISSING_DEPENDENCY",
                                    "；".join(p["message"] for p in problems[:5]), detail=problems)
            names = await self._upload_references(client, refs)
            applied = apply_template(template.data, {**values, "seed": applied.seed}, reference_names=names, loras=loras)
            await client.submit_prompt(applied.prompt, prompt_id=prompt_id, client_id=CLIENT_ID,
                                       extra_data={"filmprint": {"operation_id": request.operation_id, "workflow": template.key}})
            applied_meta.update(seed=applied.seed, loras=applied.loras, parameters=applied.parameters,
                                graph_nodes=sorted({n["class_type"] for n in applied.prompt.values()}))
        else:
            applied_meta["resubmitted"] = True  # 同一操作已提交過：只追蹤原工作，不重送
        if output_type == "video" and not params.get("wait"):
            return ProviderSubmission(status="queued", provider_task_id=prompt_id, metadata=applied_meta)
        deadline = time.monotonic() + float(params.get("timeout") or 900)
        while True:
            result = await self._result(client, prompt_id, template, output_type, applied_meta)
            if result.status in {"succeeded", "failed", "cancelled"}:
                if result.status != "succeeded":
                    raise RuntimeError(f"COMFYUI_{result.status.upper()}: {result.error_message or result.status}")
                return ProviderSubmission(status="succeeded", provider_task_id=prompt_id, result=result, metadata=applied_meta)
            if time.monotonic() >= deadline:
                cancelled = await self.cancel(connection, prompt_id)
                if cancelled.status == "cancelled":
                    raise RuntimeError("COMFYUI_TIMEOUT_CANCELLED: 生成逾時，已取消此工作")
                raise httpx.ReadTimeout("COMFYUI_WAIT_TIMEOUT: 生成逾時且無法確認取消")
            await asyncio.sleep(self._poll_interval)

    async def _result(self, client: ComfyUIClient, prompt_id: str, template, output_type: str,
                      meta: dict[str, Any]) -> ProviderResult:
        history = await client.history(prompt_id)
        if history is None:
            job = await client.job(prompt_id)
            if job is None:
                return ProviderResult(status="unknown", provider_task_id=prompt_id, error_code="COMFYUI_JOB_NOT_FOUND",
                                      error_message="ComfyUI 找不到此工作（可能已重啟）")
            return ProviderResult(status="queued" if job.get("status") == "pending" else "running", provider_task_id=prompt_id)
        status, message = _history_status(history)
        if status != "succeeded":
            return ProviderResult(status=status, provider_task_id=prompt_id, error_code=f"COMFYUI_{status.upper()}", error_message=message)
        assets = _assets(client, history, template.data.get("outputs") or [], output_type)
        if not assets:
            return ProviderResult(status="failed", provider_task_id=prompt_id, error_code="COMFYUI_NO_OUTPUT",
                                  error_message="ComfyUI 完成但沒有 Template 宣告的輸出")
        times = [e[1].get("timestamp") for e in (history.get("status") or {}).get("messages") or []
                 if isinstance(e, (list, tuple)) and len(e) >= 2 and isinstance(e[1], dict) and e[0] in {"execution_start", "execution_success"}]
        usage = {"engine": "comfyui", "workflow": template.key, "prompt_id": prompt_id,
                 **({"execution_ms": times[-1] - times[0]} if len(times) >= 2 else {}),
                 **{k: meta[k] for k in ("seed", "loras", "parameters", "graph_nodes") if k in meta}}
        return ProviderResult(status="succeeded", provider_task_id=prompt_id, assets=tuple(assets), usage=usage)

    async def poll(self, connection: ProviderConnection, provider_task_id: str) -> ProviderResult:
        client = self._client(connection)
        history = await client.history(provider_task_id)
        if history is None:
            job = await client.job(provider_task_id)
            if job is None:
                return ProviderResult(status="unknown", provider_task_id=provider_task_id, error_code="COMFYUI_JOB_NOT_FOUND")
            return ProviderResult(status="queued" if job.get("status") == "pending" else "running", provider_task_id=provider_task_id)
        status, message = _history_status(history)
        if status != "succeeded":
            return ProviderResult(status=status, provider_task_id=provider_task_id, error_message=message)
        assets: list[ProviderAsset] = []
        for kind in ("image", "video"):
            assets += _assets(client, history, [], kind)
        return ProviderResult(status="succeeded" if assets else "failed", provider_task_id=provider_task_id, assets=tuple(assets))

    async def _owned(self, client: ComfyUIClient, prompt_id: str) -> bool | None:
        """工作是否屬於 PRINTFILM；None 代表找不到（已結束或不存在）。"""
        queue = await client.queue()
        for item in (queue.get("queue_running") or []) + (queue.get("queue_pending") or []):
            if isinstance(item, (list, tuple)) and len(item) >= 4 and item[1] == prompt_id:
                extra = item[3] if isinstance(item[3], dict) else {}
                return extra.get("client_id") == CLIENT_ID
        history = await client.history(prompt_id)
        if history is None:
            return None
        prompt_tuple = history.get("prompt") or []
        extra = prompt_tuple[3] if len(prompt_tuple) >= 4 and isinstance(prompt_tuple[3], dict) else {}
        return extra.get("client_id") == CLIENT_ID

    async def cancel(self, connection: ProviderConnection, provider_task_id: str) -> ProviderResult:
        client = self._client(connection)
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
            await asyncio.sleep(0.5)
        return ProviderResult(status="cancel_pending", provider_task_id=provider_task_id)

    async def deliver(self, connection: ProviderConnection, result: ProviderResult) -> ProviderDelivery:
        if result.status != "succeeded" or not result.assets:
            raise RuntimeError("ComfyUI 工作尚未成功完成")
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
