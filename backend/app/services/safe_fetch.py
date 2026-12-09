"""受限的遠端媒體下載（SSRF 防護）。

用途：把使用者提供的參考圖網址下載成位元組，再交給本機推論引擎。威脅模型與對策：

- 內網／本機服務探測（SSRF）：只允許 http/https，網址不得含帳密；主機名解析出的**每一個**位址都必須是
  公網全域位址，loopback、private、link-local（含 169.254.169.254）、multicast、reserved、unspecified、
  CGNAT 與 IPv4-mapped IPv6 全部拒絕。
- DNS Rebinding：不只在送出前檢查，連線時由自訂 network backend 再解析一次並**直接連到已驗證的 IP**
  （TLS 仍以原主機名驗證憑證），因此檢查與連線之間無法被換成內網位址。
- Redirect：手動追蹤，最多 3 次，每一跳都重新做完整檢查；不接受 scheme 降到非 http(s)。
- Proxy 環境變數：`trust_env=False`，不使用任何 HTTP(S)_PROXY，避免檢查通過後實際經由代理連到內網。
- 大小：先看 Content-Length，再以串流計數，超過上限就中止，不先完整下載。
- 內容：只看檔案魔術位元組決定格式（PNG／JPEG／WebP），不信任 Content-Type 與副檔名；
  並以 Pillow 驗證可解碼與像素上限，避免解壓縮炸彈。

此模組不依賴資料庫或其他服務，測試可注入 resolver 與 transport。
"""
from __future__ import annotations

import asyncio
import io
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

MAX_REDIRECTS = 3
MAX_IMAGE_PIXELS = 64_000_000
_ALLOWED_PORTS = None  # 不限制連接埠；位址才是風險來源
Resolver = Callable[[str, int], Awaitable[list[str]]]


class SafeFetchError(ValueError):
    """下載被安全規則拒絕；code 為穩定錯誤碼。"""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


def is_public_address(value: str) -> bool:
    """只有公網全域單播位址才回傳 True。"""
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if isinstance(address, ipaddress.IPv6Address) and address.sixtofour is not None:
        if not is_public_address(str(address.sixtofour)):
            return False
    return bool(address.is_global and not address.is_multicast and not address.is_loopback and not address.is_link_local
                and not address.is_private and not address.is_reserved and not address.is_unspecified)


async def system_resolver(host: str, port: int) -> list[str]:
    """以系統解析器取得所有 A/AAAA；解析失敗視為拒絕。"""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise SafeFetchError("REFERENCE_DNS_FAILED", "參考圖主機無法解析") from None
    return list(dict.fromkeys(item[4][0] for item in infos))


async def resolve_public(host: str, port: int, resolver: Resolver | None = None) -> list[str]:
    """解析並驗證主機：任何一個位址不是公網就整個拒絕（避免混合 A 記錄的攻擊）。"""
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    addresses = [str(literal)] if literal is not None else await (resolver or system_resolver)(host, port)
    if not addresses:
        raise SafeFetchError("REFERENCE_DNS_FAILED", "參考圖主機無法解析")
    if not all(is_public_address(item) for item in addresses):
        raise SafeFetchError("REFERENCE_HOST_FORBIDDEN", "參考圖網址指向內網或保留位址，已拒絕")
    return addresses


class GuardedNetworkBackend(httpcore.AsyncNetworkBackend):
    """連線當下再解析並釘住已驗證的 IP（對抗 DNS Rebinding）。"""

    def __init__(self, resolver: Resolver | None = None) -> None:
        self._resolver = resolver
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None,
                          socket_options: Any = None):
        addresses = await resolve_public(host, port, self._resolver)
        last: Exception | None = None
        for ip in addresses:
            try:
                return await self._inner.connect_tcp(ip, port, timeout=timeout, local_address=local_address,
                                                     socket_options=socket_options)
            except httpcore.ConnectError as exc:
                last = exc
        raise last or httpcore.ConnectError("無可用位址")

    async def connect_unix_socket(self, *args: Any, **kwargs: Any):  # pragma: no cover - 不允許 UNIX socket
        raise SafeFetchError("REFERENCE_HOST_FORBIDDEN", "不支援 UNIX socket")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def guarded_transport(resolver: Resolver | None = None) -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport(trust_env=False, retries=0)
    transport._pool._network_backend = GuardedNetworkBackend(resolver)  # noqa: SLF001 - httpx 未公開此參數
    return transport


def check_url_shape(url: str) -> Any:
    """基本網址檢查（不做網路）；回傳 urlsplit 結果。"""
    parsed = urlsplit(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise SafeFetchError("REFERENCE_URL_UNSUPPORTED", "參考圖網址不受支援（只接受不含帳密的 http/https）")
    try:
        _ = parsed.port
    except ValueError:
        raise SafeFetchError("REFERENCE_URL_UNSUPPORTED", "參考圖網址的連接埠不合法") from None
    return parsed


def sniff_image(data: bytes) -> tuple[str, str]:
    """依魔術位元組回傳 (副檔名, MIME)；不是 PNG／JPEG／WebP 就拒絕。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    raise SafeFetchError("REFERENCE_NOT_IMAGE", "參考圖內容不是 PNG／JPEG／WebP")


def verify_image_bytes(data: bytes, *, max_bytes: int) -> tuple[str, str]:
    """驗證大小、格式與可解碼；回傳 (副檔名, MIME)。同樣用於本機檔案。"""
    if not data or len(data) > max_bytes:
        raise SafeFetchError("REFERENCE_TOO_LARGE", f"參考圖為空或超過 {max_bytes // (1024 * 1024)} MiB")
    suffix, mime = sniff_image(data)
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            if width * height > MAX_IMAGE_PIXELS:
                raise SafeFetchError("REFERENCE_TOO_LARGE", "參考圖像素數超過上限")
            image.verify()
    except SafeFetchError:
        raise
    except Exception:  # noqa: BLE001 - Pillow 對損毀檔案的例外型別很多
        raise SafeFetchError("REFERENCE_NOT_IMAGE", "參考圖無法解碼，檔案可能已損毀") from None
    return suffix, mime


async def fetch_image(url: str, *, max_bytes: int, timeout: float = 30.0, resolver: Resolver | None = None,
                      transport: httpx.AsyncBaseTransport | None = None) -> tuple[bytes, str]:
    """下載並驗證遠端圖片；回傳 (位元組, 副檔名)。

    transport 只給測試注入；正式路徑使用 guarded_transport（連線時再驗證一次 IP）。
    """
    current = str(url).strip()
    own_transport = transport is None
    transport = transport or guarded_transport(resolver)
    try:
        async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(timeout, connect=10.0)) as client:
            for _hop in range(MAX_REDIRECTS + 1):
                parsed = check_url_shape(current)
                await resolve_public(parsed.hostname or "", parsed.port or (443 if parsed.scheme == "https" else 80), resolver)
                async with client.stream("GET", current, headers={"Accept": "image/*", "Accept-Encoding": "identity"}) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise SafeFetchError("REFERENCE_FETCH_FAILED", "重新導向缺少目標")
                        current = urljoin(current, location)
                        continue
                    if response.status_code != 200:
                        raise SafeFetchError("REFERENCE_FETCH_FAILED", f"參考圖下載失敗（HTTP {response.status_code}）")
                    declared = response.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > max_bytes:
                        raise SafeFetchError("REFERENCE_TOO_LARGE", f"參考圖超過 {max_bytes // (1024 * 1024)} MiB")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes(64 * 1024):
                        total += len(chunk)
                        if total > max_bytes:
                            raise SafeFetchError("REFERENCE_TOO_LARGE", f"參考圖超過 {max_bytes // (1024 * 1024)} MiB")
                        chunks.append(chunk)
                data = b"".join(chunks)
                suffix, _mime = verify_image_bytes(data, max_bytes=max_bytes)
                return data, suffix
            raise SafeFetchError("REFERENCE_REDIRECT_LIMIT", "參考圖重新導向次數過多")
    finally:
        if own_transport:
            await transport.aclose()
