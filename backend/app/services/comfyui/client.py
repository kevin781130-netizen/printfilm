"""ComfyUI HTTP 用戶端（已核對 ComfyUI 0.45.0 的實際路由）。

只連 loopback；不帶任何憑證。所有方法都是單次請求，不自行重試，避免重複提交 GPU 任務：
- `/system_stats`、`/object_info`：健康與節點／模型清單
- `/prompt`（POST，可帶 client 端產生的 UUID `prompt_id`）、`/api/jobs/{id}`、`/history/{id}`、`/queue`
- `/upload/image`、`/view`
- `/api/jobs/{id}/cancel`：依 prompt_id 取消（執行中為原子性 interrupt_if_running，佇列中為移除），不做全域 interrupt
- `/free`：要求 ComfyUI 卸載模型並釋放記憶體（程序本身不結束）
"""
from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx


class ComfyUIError(RuntimeError):
    """ComfyUI 回應錯誤；code 為穩定錯誤碼，message 為可顯示的中文短句。"""

    def __init__(self, code: str, message: str, *, status_code: int | None = None, detail: Any = None):
        self.code = code
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"{code}: {message}")


def ensure_loopback_origin(base_url: str) -> str:
    """只接受 http(s)://127.0.0.1|localhost|::1:port；回傳去掉結尾斜線的 origin。"""
    raw = str(base_url or "").strip().rstrip("/")
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").casefold()
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if parsed.scheme not in {"http", "https"} or not loopback or parsed.username or parsed.password or parsed.query:
        raise ComfyUIError("COMFYUI_ENDPOINT_NOT_LOCAL", "ComfyUI 位址必須是本機 loopback")
    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3]
    return f"{parsed.scheme}://{parsed.netloc}{path}"


class ComfyUIClient:
    """對單一 ComfyUI 實例的薄封裝；呼叫端負責逾時策略與狀態判斷。"""

    def __init__(self, base_url: str, *, timeout: float = 15.0, transport: httpx.AsyncBaseTransport | None = None):
        self.origin = ensure_loopback_origin(base_url)
        self._timeout = timeout
        self._transport = transport

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout or self._timeout, trust_env=False, transport=self._transport)

    async def _json(self, method: str, path: str, *, timeout: float | None = None, **kwargs: Any) -> Any:
        async with self._client(timeout) as client:
            resp = await client.request(method, self.origin + path, **kwargs)
        if resp.status_code >= 400:
            try:
                body = resp.json()
            except ValueError:
                body = resp.text[:500]
            raise ComfyUIError("COMFYUI_HTTP_ERROR", f"ComfyUI {path} 回應 HTTP {resp.status_code}",
                               status_code=resp.status_code, detail=body)
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            raise ComfyUIError("COMFYUI_INVALID_JSON", f"ComfyUI {path} 回傳非 JSON 內容") from None

    async def system_stats(self) -> dict[str, Any]:
        data = await self._json("GET", "/system_stats", timeout=5.0)
        if not isinstance(data, dict) or "system" not in data:
            raise ComfyUIError("COMFYUI_INVALID_RESPONSE", "/system_stats 格式不符")
        return data

    async def object_info(self, node_class: str | None = None) -> dict[str, Any]:
        path = "/object_info" if not node_class else f"/object_info/{node_class}"
        data = await self._json("GET", path, timeout=60.0)
        if not isinstance(data, dict):
            raise ComfyUIError("COMFYUI_INVALID_RESPONSE", "/object_info 格式不符")
        return data

    async def queue(self) -> dict[str, Any]:
        data = await self._json("GET", "/queue", timeout=5.0)
        return data if isinstance(data, dict) else {}

    async def job(self, prompt_id: str) -> dict[str, Any] | None:
        """查詢單一工作；不存在回傳 None（ComfyUI 回 404）。"""
        try:
            data = await self._json("GET", f"/api/jobs/{prompt_id}", timeout=5.0)
        except ComfyUIError as exc:
            if exc.status_code == 404:
                return None
            raise
        return data if isinstance(data, dict) else None

    async def history(self, prompt_id: str) -> dict[str, Any] | None:
        data = await self._json("GET", f"/history/{prompt_id}", timeout=10.0)
        if isinstance(data, dict) and prompt_id in data and isinstance(data[prompt_id], dict):
            return data[prompt_id]
        return None

    async def submit_prompt(self, prompt: dict[str, Any], *, prompt_id: str, client_id: str,
                            extra_data: dict[str, Any] | None = None) -> dict[str, Any]:
        """提交一次 API Prompt；ComfyUI 驗證失敗時回傳 400 與 node_errors，轉成 COMFYUI_PROMPT_INVALID。"""
        body = {"prompt": prompt, "prompt_id": prompt_id, "client_id": client_id, "extra_data": extra_data or {}}
        try:
            data = await self._json("POST", "/prompt", json=body, timeout=30.0)
        except ComfyUIError as exc:
            if exc.status_code == 400:
                raise ComfyUIError("COMFYUI_PROMPT_INVALID", "ComfyUI 拒絕此 Workflow（節點或參數不符）",
                                   status_code=400, detail=exc.detail) from None
            raise
        if not isinstance(data, dict) or data.get("prompt_id") != prompt_id:
            raise ComfyUIError("COMFYUI_INVALID_RESPONSE", "/prompt 回傳的 prompt_id 不符")
        return data

    async def cancel_job(self, prompt_id: str) -> bool:
        """只取消指定 prompt_id（執行中→interrupt_if_running，佇列中→移除）；回傳是否真的取消。"""
        data = await self._json("POST", f"/api/jobs/{prompt_id}/cancel", json={}, timeout=10.0)
        return bool(isinstance(data, dict) and data.get("cancelled"))

    async def free(self, *, unload_models: bool = True, free_memory: bool = True) -> None:
        await self._json("POST", "/free", json={"unload_models": unload_models, "free_memory": free_memory}, timeout=10.0)

    async def upload_image(self, data: bytes, filename: str, *, subfolder: str = "filmprint",
                           overwrite: bool = False) -> str:
        """上傳參考圖到 ComfyUI input 目錄；回傳 LoadImage 可用的名稱（含子資料夾）。"""
        files = {"image": (filename, data, "application/octet-stream")}
        form = {"type": "input", "subfolder": subfolder, "overwrite": "true" if overwrite else "false"}
        async with self._client(60.0) as client:
            resp = await client.post(self.origin + "/upload/image", files=files, data=form)
        if resp.status_code >= 400:
            raise ComfyUIError("COMFYUI_UPLOAD_FAILED", f"參考圖上傳失敗（HTTP {resp.status_code}）", status_code=resp.status_code)
        try:
            info = resp.json()
        except ValueError:
            raise ComfyUIError("COMFYUI_UPLOAD_FAILED", "參考圖上傳回應格式錯誤") from None
        name = str(info.get("name") or "")
        sub = str(info.get("subfolder") or "")
        if not name:
            raise ComfyUIError("COMFYUI_UPLOAD_FAILED", "參考圖上傳沒有回傳檔名")
        return f"{sub}/{name}" if sub else name

    async def list_models(self, folder: str) -> list[dict[str, Any]] | None:
        """`/experiment/models/{folder}`：每個模型檔的 name／size／modified（不含路徑）；端點不存在時回傳 None。"""
        try:
            data = await self._json("GET", "/experiment/models/" + quote(folder, safe=""), timeout=15.0)
        except ComfyUIError as exc:
            if exc.status_code in {400, 404}:
                return None
            raise
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else None

    async def view_metadata(self, folder: str, filename: str) -> dict[str, Any] | None:
        """safetensors 檔頭（張量名稱、形狀、offset、__metadata__）；不存在或非 safetensors 回傳 None。

        用來建立「模型檔案版本」指紋：檔案被換成不同內容時檔頭必然改變（offset 與形狀不同）。
        """
        try:
            data = await self._json("GET", "/view_metadata/" + quote(folder, safe=""), params={"filename": filename}, timeout=15.0)
        except ComfyUIError as exc:
            if exc.status_code in {400, 404}:
                return None
            raise
        return data if isinstance(data, dict) else None

    def view_url(self, filename: str, subfolder: str = "", kind: str = "output") -> str:
        return self.origin + "/view?" + urlencode({"filename": filename, "subfolder": subfolder, "type": kind})
