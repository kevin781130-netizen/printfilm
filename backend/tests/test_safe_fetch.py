"""safe_fetch（SEC-01）：SSRF、DNS Rebinding、Redirect、Proxy、大小與內容驗證。

全部使用注入的 resolver 與 httpx.MockTransport／假 network backend，不連線任何真實內部服務。
"""
from __future__ import annotations

import io

import httpcore
import httpx
import pytest

from app.services import safe_fetch
from app.services.safe_fetch import GuardedNetworkBackend, SafeFetchError, fetch_image, is_public_address, verify_image_bytes

PUBLIC = "93.184.216.34"


def _png(size: int = 8) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (size, size), (10, 120, 200)).save(buffer, "PNG")
    return buffer.getvalue()


def _resolver(table: dict[str, list[str]]):
    async def resolve(host: str, port: int) -> list[str]:
        return table[host]
    return resolve


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.9", "169.254.169.254", "0.0.0.0", "100.64.0.1", "224.0.0.1",
    "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:10.1.2.3", "::", "2002:7f00:0001::1", "not-an-ip",
])
def test_non_public_addresses_are_rejected(address):
    assert is_public_address(address) is False


def test_public_addresses_are_accepted():
    assert is_public_address(PUBLIC) and is_public_address("2606:2800:220:1:248:1893:25c8:1946")


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/a.png", "gopher://example.com/", "http://user:pw@example.com/a.png",
    "http:///a.png", "javascript:alert(1)", "data:image/png;base64,AAAA", "http://example.com:notaport/a.png",
])
async def test_unsupported_urls_are_rejected_without_network(url):
    def boom(request):  # pragma: no cover - 不應被呼叫
        raise AssertionError("不應送出任何請求")
    with pytest.raises(SafeFetchError) as exc:
        await fetch_image(url, max_bytes=1024, resolver=_resolver({}), transport=httpx.MockTransport(boom))
    assert exc.value.code == "REFERENCE_URL_UNSUPPORTED"


@pytest.mark.parametrize("url,table", [
    ("http://127.0.0.1:8188/view?filename=x.png", {}),
    ("http://169.254.169.254/latest/meta-data/", {}),
    ("http://[::1]:8000/static/a.png", {}),
    ("http://internal.example/a.png", {"internal.example": ["10.0.0.7"]}),
    ("http://mixed.example/a.png", {"mixed.example": [PUBLIC, "192.168.0.10"]}),  # 混合 A 記錄也拒絕
    ("http://localhost/a.png", {"localhost": ["127.0.0.1"]}),
])
async def test_private_loopback_and_link_local_targets_are_rejected(url, table):
    def boom(request):  # pragma: no cover
        raise AssertionError("不應送出任何請求")
    with pytest.raises(SafeFetchError) as exc:
        await fetch_image(url, max_bytes=1024, resolver=_resolver(table), transport=httpx.MockTransport(boom))
    assert exc.value.code == "REFERENCE_HOST_FORBIDDEN"


async def test_public_image_is_downloaded_and_verified():
    data = _png()
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=data, headers={"content-type": "application/octet-stream"})  # Content-Type 不被信任
    body, suffix = await fetch_image("https://cdn.example/a.bin", max_bytes=1 << 20, resolver=_resolver({"cdn.example": [PUBLIC]}),
                                     transport=httpx.MockTransport(handler))
    assert body == data and suffix == ".png" and len(seen) == 1


async def test_redirect_to_private_address_is_blocked_on_the_hop():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cdn.example":
            return httpx.Response(302, headers={"location": "http://metadata.internal/latest"})
        raise AssertionError("內網主機不應被請求")
    with pytest.raises(SafeFetchError) as exc:
        await fetch_image("https://cdn.example/a.png", max_bytes=1 << 20,
                          resolver=_resolver({"cdn.example": [PUBLIC], "metadata.internal": ["169.254.169.254"]}),
                          transport=httpx.MockTransport(handler))
    assert exc.value.code == "REFERENCE_HOST_FORBIDDEN"


async def test_redirect_to_non_http_scheme_is_blocked_and_redirect_loops_are_limited():
    def to_file(request):
        return httpx.Response(302, headers={"location": "file:///etc/passwd"})
    with pytest.raises(SafeFetchError) as exc:
        await fetch_image("https://cdn.example/a.png", max_bytes=1024, resolver=_resolver({"cdn.example": [PUBLIC]}),
                          transport=httpx.MockTransport(to_file))
    assert exc.value.code == "REFERENCE_URL_UNSUPPORTED"

    def loop(request):
        return httpx.Response(302, headers={"location": "/again"})
    with pytest.raises(SafeFetchError) as exc2:
        await fetch_image("https://cdn.example/a.png", max_bytes=1024, resolver=_resolver({"cdn.example": [PUBLIC]}),
                          transport=httpx.MockTransport(loop))
    assert exc2.value.code == "REFERENCE_REDIRECT_LIMIT"


async def test_legitimate_redirect_between_public_hosts_is_followed():
    data = _png()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "a.example":
            return httpx.Response(301, headers={"location": "https://b.example/real.png"})
        return httpx.Response(200, content=data)
    body, _ = await fetch_image("https://a.example/x", max_bytes=1 << 20,
                                resolver=_resolver({"a.example": [PUBLIC], "b.example": ["93.184.216.35"]}),
                                transport=httpx.MockTransport(handler))
    assert body == data


async def test_oversize_is_rejected_by_header_and_by_stream_count_without_full_download():
    def declared(request):
        return httpx.Response(200, headers={"content-length": str(10 << 20)}, content=b"x")
    with pytest.raises(SafeFetchError) as exc:
        await fetch_image("https://cdn.example/a.png", max_bytes=1 << 20, resolver=_resolver({"cdn.example": [PUBLIC]}),
                          transport=httpx.MockTransport(declared))
    assert exc.value.code == "REFERENCE_TOO_LARGE"

    pulled = []

    async def endless():
        for _ in range(1000):
            pulled.append(1)
            yield b"y" * 65536

    def streaming(request):
        return httpx.Response(200, content=endless())  # 沒有 Content-Length
    with pytest.raises(SafeFetchError) as exc2:
        await fetch_image("https://cdn.example/a.png", max_bytes=1 << 20, resolver=_resolver({"cdn.example": [PUBLIC]}),
                          transport=httpx.MockTransport(streaming))
    assert exc2.value.code == "REFERENCE_TOO_LARGE" and len(pulled) < 100  # 超過上限即中止，不讀完整串流


@pytest.mark.parametrize("payload", [b"<html>not an image</html>", b"GIF89a" + b"\x00" * 64, b"\x89PNG\r\n\x1a\n" + b"junk", b""])
async def test_content_must_really_be_a_decodable_image(payload):
    def handler(request):
        return httpx.Response(200, content=payload, headers={"content-type": "image/png"})  # 謊報 Content-Type
    with pytest.raises(SafeFetchError) as exc:
        await fetch_image("https://cdn.example/a.png", max_bytes=1 << 20, resolver=_resolver({"cdn.example": [PUBLIC]}),
                          transport=httpx.MockTransport(handler))
    assert exc.value.code in {"REFERENCE_NOT_IMAGE", "REFERENCE_TOO_LARGE"}


def test_decompression_bomb_pixels_are_rejected(monkeypatch):
    monkeypatch.setattr(safe_fetch, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(SafeFetchError) as exc:
        verify_image_bytes(_png(32), max_bytes=1 << 20)
    assert exc.value.code == "REFERENCE_TOO_LARGE"


def test_proxy_environment_variables_are_ignored(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://10.9.9.9:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://10.9.9.9:3128")
    monkeypatch.setenv("ALL_PROXY", "http://10.9.9.9:3128")
    transport = safe_fetch.guarded_transport(_resolver({}))
    assert isinstance(transport._pool, httpcore.AsyncConnectionPool)  # 直連池，而不是 AsyncHTTPProxy
    assert not isinstance(transport._pool, httpcore.AsyncHTTPProxy)


async def test_guarded_backend_pins_the_validated_ip_and_blocks_dns_rebinding():
    """第一次解析是公網（通過預檢），連線當下變成內網：連線必須被擋下；公網時只會連到「已驗證的 IP」。"""
    answers = iter([[PUBLIC], ["127.0.0.1"]])
    connected = []

    class FakeInner:
        async def connect_tcp(self, host, port, **kwargs):
            connected.append((host, port))
            return object()

        async def sleep(self, seconds):  # pragma: no cover
            return None

    async def resolver(host, port):
        return next(answers)

    backend = GuardedNetworkBackend(resolver)
    backend._inner = FakeInner()
    await backend.connect_tcp("rebind.example", 443)
    assert connected == [(PUBLIC, 443)]  # 以 IP 連線，不是再讓 OS 解析主機名
    with pytest.raises(SafeFetchError) as exc:
        await backend.connect_tcp("rebind.example", 443)
    assert exc.value.code == "REFERENCE_HOST_FORBIDDEN" and len(connected) == 1


async def test_guarded_backend_tries_next_validated_address_on_connect_error():
    tried = []

    class FakeInner:
        async def connect_tcp(self, host, port, **kwargs):
            tried.append(host)
            if host == PUBLIC:
                raise httpcore.ConnectError("refused")
            return object()

    backend = GuardedNetworkBackend(_resolver({"two.example": [PUBLIC, "93.184.216.35"]}))
    backend._inner = FakeInner()
    await backend.connect_tcp("two.example", 80)
    assert tried == [PUBLIC, "93.184.216.35"]
