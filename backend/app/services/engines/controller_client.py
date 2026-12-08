"""Backend → Local Engine Controller 的管理用 HTTP 客戶端。

與 engine_hooks（GPU Lease 的 load/unload 掛點）共用同一組設定：
FILMPRINT_ENGINE_HOOK_URL 與 FILMPRINT_ENGINE_HOOK_TOKEN。Token 只放在 Authorization 標頭。
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from app.services.engine_hooks import _build_headers, _client_options, _validate_controller_url


class ControllerError(RuntimeError):
    """Controller 無法連線或拒絕請求；message 為可顯示的中文短句。"""

    def __init__(self, code: str, message: str, *, http_status: int | None = None):
        self.code = code
        self.http_status = http_status
        super().__init__(message)


class ControllerClient:
    def __init__(self, base_url: str, token: str = "", *, timeout_sec: float = 15.0):
        self.base_url = _validate_controller_url(base_url)
        self._token = token
        self._timeout = timeout_sec

    @classmethod
    def from_env(cls) -> "ControllerClient | None":
        raw = os.environ.get("FILMPRINT_ENGINE_HOOK_URL", "").strip()
        if not raw:
            return None
        return cls(raw, os.environ.get("FILMPRINT_ENGINE_HOOK_TOKEN", "").strip())

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    async def _request(self, method: str, path: str, *, timeout: float | None = None, **kwargs: Any) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=timeout or self._timeout, **_client_options(self.base_url)) as client:
                resp = await client.request(method, f"{self.base_url}{path}", headers=_build_headers(self._token), **kwargs)
        except httpx.TimeoutException:
            raise ControllerError("CONTROLLER_TIMEOUT", "Engine Controller 回應逾時") from None
        except httpx.RequestError:
            raise ControllerError("CONTROLLER_UNREACHABLE", "無法連線 Engine Controller") from None
        try:
            body = resp.json() if resp.content else {}
        except ValueError:
            body = {}
        if resp.status_code == 401:
            raise ControllerError("CONTROLLER_UNAUTHORIZED", "Engine Controller 拒絕驗證（Token 不一致）", http_status=401)
        if resp.status_code >= 400:
            detail = body.get("detail") if isinstance(body, dict) else None
            message = body.get("message") or body.get("error") if isinstance(body, dict) else None
            if isinstance(detail, dict):
                message = detail.get("message") or detail.get("error") or message
            elif isinstance(detail, str):
                message = message or detail
            code = (detail.get("code") if isinstance(detail, dict) else None) or (body.get("code") if isinstance(body, dict) else None)
            raise ControllerError(str(code or f"HTTP_{resp.status_code}"), str(message or f"Engine Controller 回應 HTTP {resp.status_code}")[:300],
                                  http_status=resp.status_code)
        if not isinstance(body, dict):
            raise ControllerError("CONTROLLER_INVALID_RESPONSE", "Engine Controller 回應格式無效")
        return body

    async def health(self) -> dict[str, Any]:
        return await self._request("GET", "/health", timeout=10.0)

    async def status(self, device_id: str = "gpu:0") -> dict[str, Any]:
        return await self._request("GET", "/status", params={"device_id": device_id}, timeout=10.0)

    async def engines(self) -> dict[str, Any]:
        return await self._request("GET", "/engines")

    async def put_engine(self, slot: str, manifest: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
        return await self._request("PUT", f"/engines/{slot}", json={"manifest": manifest, "profile": profile})

    async def fs_list(self, path: str = "", extensions: list[str] | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"path": path}
        if extensions:
            params["extensions"] = ",".join(extensions)
        return await self._request("GET", "/fs/list", params=params)

    async def fs_validate(self, manifest: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/fs/validate", json={"manifest": manifest, "profile": profile}, timeout=60.0)
