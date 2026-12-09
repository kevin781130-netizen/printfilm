"""Download / persist generated assets under backend/static/generated.

When OSS is enabled:
- Default (async): return /static URL immediately and enqueue upload+DB backfill.
- sync=True: upload inline (template seed, celery unavailable, etc.).
- skip_oss_intermediates(): 科普流水线只上传 final.mp4，分镜图/配音/镜头视频留本地。
FFmpeg always reads local files.
"""

from __future__ import annotations

import base64
import logging
import mimetypes
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

import httpx

from app.config import get_settings

# 科普成片文件名：仅此文件在 skip_oss_intermediates 下仍入 OSS
_KEPU_FINAL_NAMES = frozenset({"final.mp4"})
# True 时 publish_local 跳过中间文件的异步 OSS 入队
_skip_oss_intermediates: ContextVar[bool] = ContextVar("skip_oss_intermediates", default=False)

logger = logging.getLogger(__name__)

STATIC_ROOT = Path(__file__).resolve().parents[2] / "static"
GENERATED_ROOT = STATIC_ROOT / "generated"


def project_dir(project_id: int) -> Path:
    path = GENERATED_ROOT / f"p{project_id}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def user_dir(user_id: int) -> Path:
    path = GENERATED_ROOT / "users" / f"u{user_id}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def to_public_url(rel_or_abs: str) -> str:
    """Convert /static/... path to absolute URL for frontend."""
    if rel_or_abs.startswith("http://") or rel_or_abs.startswith("https://"):
        return rel_or_abs
    settings = get_settings()
    if not rel_or_abs.startswith("/"):
        rel_or_abs = "/" + rel_or_abs
    return f"{settings.public_base_url.rstrip('/')}{rel_or_abs}"


def _confined(path: Path) -> Path | None:
    """候選路徑解析（含 .. 與符號連結）後必須仍在 STATIC_ROOT 內，否則視為不是本機素材。"""
    try:
        resolved = path.resolve(strict=False)
        resolved.relative_to(STATIC_ROOT.resolve())
    except (ValueError, OSError):
        return None
    return path


confine_to_static = _confined


def local_path_from_url(url: str) -> Path | None:
    """Resolve DB/media URL to a local filesystem path when possible.

    安全：結果一律限制在 STATIC_ROOT 之內（URL 含 ``..``、百分比編碼或符號連結逃逸時回傳 None）。
    """
    if not url:
        return None
    from urllib.parse import unquote, urlsplit

    # Studio 私有上传不在 static 目录下：先按私有映射解析（仅服务端内部读取使用）。
    from app.services import private_media

    private = private_media.resolve_ref_url(url) or private_media.resolve_private(urlsplit(url).path if url.startswith(("http://", "https://")) else url)
    if private is not None:
        return private

    if url.startswith("/static/"):
        return _confined(STATIC_ROOT / unquote(url.removeprefix("/static/").split("?", 1)[0]))
    settings = get_settings()
    prefix = settings.public_base_url.rstrip("/") + "/static/"
    if url.startswith(prefix):
        return _confined(STATIC_ROOT / unquote(url.removeprefix(prefix).split("?", 1)[0]))

    # OSS public URL → kepu/generated/... → static/generated/...
    if url.startswith("http://") or url.startswith("https://"):
        from app.services import oss as oss_svc

        if oss_svc.oss_enabled():
            folder = oss_svc.folder_prefix()
            marker = f"/{folder}/"
            idx = url.find(marker)
            if idx >= 0:
                rest = url[idx + len(marker) :].split("?", 1)[0]
                return _confined(STATIC_ROOT / unquote(rest))
        # Generic: .../generated/pN/...
        marker2 = "/generated/"
        idx2 = url.find(marker2)
        if idx2 >= 0:
            rest = url[idx2 + 1 :].split("?", 1)[0]  # generated/pN/...
            return _confined(STATIC_ROOT / unquote(rest))
    return None


def _download_timeout(timeout: float | httpx.Timeout) -> httpx.Timeout:
    """把秒数收成 httpx.Timeout：连接短、读体长，避免整包 120s 把大视频掐断。"""
    if isinstance(timeout, httpx.Timeout):
        return timeout
    seconds = max(30.0, float(timeout))
    return httpx.Timeout(connect=min(30.0, seconds), read=seconds, write=60.0, pool=30.0)


class RetryableMediaDownloadError(RuntimeError):
    """上游成片已成功，下载被中断。调用方应沿原任务重试下载，不要重新生成。"""

    def __init__(
        self,
        message: str,
        *,
        provider_task_id: str = "",
        counts_attempt: bool = True,
    ) -> None:
        super().__init__(message)
        self.provider_task_id = (provider_task_id or "").strip()
        # 正文下载失败才计入次数；查询抖动或「尚未就绪」不消耗下载额度
        self.counts_attempt = bool(counts_attempt)


def _walk_download_errors(exc: BaseException):
    """沿着 cause/context 看一小段，避免只看最外层包装。"""
    current: BaseException | None = exc
    seen: list[int] = []
    while current is not None and id(current) not in seen and len(seen) < 6:
        seen.append(id(current))
        yield current
        current = current.__cause__ or current.__context__


def is_retryable_download_error(exc: BaseException) -> bool:
    """连接被对端掐断、读超时或不完整体，适合沿原任务重试下载。"""
    retryable_types = (
        httpx.RemoteProtocolError,
        httpx.ReadTimeout,
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.ReadError,
        httpx.WriteError,
        httpx.NetworkError,
        httpx.PoolTimeout,
    )
    markers = (
        "peer closed",
        "incomplete download",
        "complete message body",
        "connection reset",
        "connection aborted",
        "broken pipe",
        "10054",
    )
    for current in _walk_download_errors(exc):
        if isinstance(current, RetryableMediaDownloadError):
            return True
        if isinstance(current, retryable_types):
            return True
        text = str(current or "").lower()
        if any(marker in text for marker in markers):
            return True
    return False


_is_retryable_download_error = is_retryable_download_error


# 下载远程文件到 dest；TokenFree 成片 URL 可传 Bearer headers
async def download_to(
    url: str,
    dest: Path,
    *,
    timeout: float | httpx.Timeout = 300.0,
    headers: dict[str, str] | None = None,
    retries: int = 3,
) -> Path:
    import asyncio

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    attempts = max(1, int(retries))
    last_exc: BaseException | None = None
    for attempt in range(attempts):
        try:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            async with httpx.AsyncClient(timeout=_download_timeout(timeout), follow_redirects=True) as client:
                async with client.stream("GET", url, headers=headers) as resp:
                    resp.raise_for_status()
                    expected = resp.headers.get("Content-Length")
                    written = 0
                    with tmp.open("wb") as handle:
                        async for chunk in resp.aiter_bytes(64 * 1024):
                            if chunk:
                                handle.write(chunk)
                                written += len(chunk)
            if written <= 0:
                raise RuntimeError(f"empty download: {url}")
            if expected and expected.isdigit() and written != int(expected):
                raise RuntimeError(
                    f"incomplete download: {url} got {written} bytes, expected {expected}"
                )
            tmp.replace(dest)
            return dest
        except BaseException as exc:
            last_exc = exc
            try:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
            except OSError:
                logger.warning("failed to remove partial download %s", tmp)
            if attempt + 1 < attempts and _is_retryable_download_error(exc):
                logger.warning(
                    "download retry %s/%s url=%s err=%s",
                    attempt + 1,
                    attempts,
                    (url or "")[:120],
                    exc,
                )
                await asyncio.sleep(1.5 + attempt * 2.0)
                continue
            raise
    assert last_exc is not None
    raise last_exc


# WebM 允许的 Matroska 轨道编码（视频 VP8/VP9/AV1，音频 Opus/Vorbis）
_WEBM_VIDEO_CODEC_IDS = frozenset({"V_VP8", "V_VP9", "V_AV1"})
_WEBM_CODEC_IDS = _WEBM_VIDEO_CODEC_IDS | {"A_OPUS", "A_VORBIS"}
# 可无损保留视频、仅把音频转为 Opus 即成为合规 WebM 的音轨（sd-server MiniMax-H3 输出 PCM）
_REMUXABLE_AUDIO_CODEC_IDS = frozenset({"A_PCM/INT/LIT", "A_PCM/INT/BIG", "A_PCM/FLOAT/IEEE"})
_VIDEO_SNIFF_BYTES = 1024 * 1024


# 读取 EBML(Matroska/WebM) 文件头中的轨道 CodecID；非 EBML 或 DocType 不符时返回 None
def _ebml_codec_ids(head: bytes) -> set[str] | None:
    import re

    if head[:4] != b"\x1a\x45\xdf\xa3":
        return None
    doc_at = head.find(b"\x42\x82", 4, 64)
    if doc_at < 0 or not head[doc_at + 2] & 0x80:
        return None
    doc_len = head[doc_at + 2] & 0x7F
    if head[doc_at + 3 : doc_at + 3 + doc_len] not in {b"webm", b"matroska"}:
        return None
    codec_ids: set[str] = set()
    for match in re.finditer(rb"\x86([\x81-\xbf])", head):
        size = match.group(1)[0] & 0x7F
        value = head[match.end() : match.end() + size]
        if re.fullmatch(rb"[VAS]_[A-Z0-9/_.\-]+", value):
            codec_ids.add(value.decode("ascii"))
    return codec_ids


def _read_video_head(path: Path) -> bytes:
    with Path(path).open("rb") as handle:
        return handle.read(_VIDEO_SNIFF_BYTES)


# 由文件实际字节判定视频容器，不信任文件名或上游声明。
# 返回 (mime, 扩展名)：ISO-BMFF(ftyp，非 QuickTime) → video/mp4 .mp4；
# EBML 且所有轨道 CodecID 均属 WebM 允许编码（且至少一条视频轨）→ video/webm .webm。其余返回 None。
def detect_video_container(path: Path) -> tuple[str, str] | None:
    head = _read_video_head(path)
    if len(head) >= 12 and head[4:8] == b"ftyp":
        if head[8:12] == b"qt  ":
            return None
        return "video/mp4", ".mp4"
    codec_ids = _ebml_codec_ids(head)
    if not codec_ids or not any(item.startswith("V_") for item in codec_ids):
        return None
    if not codec_ids <= _WEBM_CODEC_IDS:
        return None
    return "video/webm", ".webm"


# 规范化视频容器：合规 MP4/WebM 原样返回；VP8/VP9/AV1 + PCM 音轨的 Matroska
# 以 ffmpeg 复制视频流、仅音频转 Opus，原地替换为合规 WebM（并再次校验）。
# 返回 (路径, mime, 扩展名)；不支持的容器返回 None；需转封装但失败时抛 RuntimeError。
def normalize_video_container(path: Path) -> tuple[Path, str, str] | None:
    import os
    import shutil
    import subprocess

    path = Path(path)
    detected = detect_video_container(path)
    if detected is not None:
        return path, detected[0], detected[1]
    codec_ids = _ebml_codec_ids(_read_video_head(path))
    if not codec_ids:
        return None
    video = {item for item in codec_ids if item.startswith("V_")}
    others = codec_ids - video
    if (
        not video
        or not video <= _WEBM_VIDEO_CODEC_IDS
        or not others & _REMUXABLE_AUDIO_CODEC_IDS
        or not others <= (_REMUXABLE_AUDIO_CODEC_IDS | {"A_OPUS", "A_VORBIS"})
    ):
        return None
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFMPEG_REQUIRED: 需要 ffmpeg 将 PCM 音轨转为 WebM 合规的 Opus")
    tmp = path.with_name(path.name + ".remux.webm")
    proc = subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-i", str(path), "-map", "0",
         "-c:v", "copy", "-c:a", "libopus", "-b:a", "128k", "-f", "webm", str(tmp)],
        capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0 or detect_video_container(tmp) != ("video/webm", ".webm"):
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"VIDEO_REMUX_FAILED: {(proc.stderr or '').strip()[:300]}")
    os.replace(tmp, path)
    logger.info("remuxed %s (%s) to WebM with Opus audio", path.name, ",".join(sorted(codec_ids)))
    return path, "video/webm", ".webm"


def file_to_data_uri(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


async def ensure_local_media(url: str, dest: Path) -> Path:
    """If url is remote, download; if already local, copy/resolve."""
    local = local_path_from_url(url)
    if local and local.exists():
        if local.resolve() != dest.resolve():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(local.read_bytes())
        return dest
    if url.startswith("http://") or url.startswith("https://"):
        return await download_to(url, dest)
    raise FileNotFoundError(f"cannot resolve media: {url}")


def rel_static_url(path: Path) -> str:
    rel = path.resolve().relative_to(STATIC_ROOT.resolve())
    return f"/static/{rel.as_posix()}"


def is_local_static_url(url: str | None) -> bool:
    """True when url points at media under backend/static (relative or site /static/).

    HTTPS OSS/CDN 地址即使本地仍保留 FFmpeg 副本，也不算本地 URL。
    """
    if not url:
        return False
    if url.startswith("/static/"):
        return True
    settings = get_settings()
    base = settings.public_base_url.rstrip("/")
    if url.startswith(f"{base}/static/"):
        return True
    # 主站 / 旧站 / 历史拼写错误域名、本地调试地址
    for host in (
        "www.printfilm.com",
        "printfilm.com",
        "kepu.printfilm.com",
        "kepu.printtfilm.com",
        "127.0.0.1:8000",
        "localhost:8000",
    ):
        for scheme in ("https://", "http://"):
            if url.startswith(f"{scheme}{host}/static/"):
                return True
    # 远程 http(s)（含 OSS public_base）一律非本地；勿因磁盘副本误判
    if url.startswith("http://") or url.startswith("https://"):
        return False
    return False


@contextmanager
def skip_oss_intermediates() -> Iterator[None]:
    """科普流水线：中间分镜不入 OSS 队列，成片 final.mp4 仍上传。"""
    token = _skip_oss_intermediates.set(True)
    try:
        yield
    finally:
        _skip_oss_intermediates.reset(token)


F = TypeVar("F", bound=Callable[..., Any])


def without_intermediate_oss(fn: F) -> F:
    """装饰科普入口：调用期间跳过中间文件异步 OSS 上传。"""

    @wraps(fn)
    async def _wrapped(*args: Any, **kwargs: Any):
        with skip_oss_intermediates():
            return await fn(*args, **kwargs)

    return _wrapped  # type: ignore[return-value]


def is_kepu_final_media(path: Path) -> bool:
    """是否为科普最终成片文件（当前仅 final.mp4）。"""
    return Path(path).name.lower() in _KEPU_FINAL_NAMES


def upload_local_sync(path: Path, *, retries: int = 2) -> str:
    """Upload file to OSS synchronously; raises if OSS disabled or all retries fail."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    from app.services import oss as oss_svc

    if not oss_svc.oss_enabled():
        return rel_static_url(path)
    last_err: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            return oss_svc.upload_file(path)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            logger.warning(
                "OSS upload attempt %s/%s failed for %s: %s",
                attempt + 1,
                retries,
                path,
                exc,
            )
    raise RuntimeError(f"OSS upload failed for {path}: {last_err}")


def publish_local(path: Path, *, sync: bool = False, retries: int = 2) -> str:
    """Publish media for the frontend.

    Default: return /static URL immediately; when OSS async is on, enqueue
    upload and DB backfill. Use sync=True for startup seeds or when immediate OSS
    URL is required.

    科普 skip_oss_intermediates 下：非 final.mp4 的异步上传会被跳过；sync=True
    仍上传（Seedance 参考图需要公网 https）。
    """
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(str(path))

    local_url = rel_static_url(path)
    from app.services import oss as oss_svc

    if not oss_svc.oss_enabled():
        return local_url

    # 科普中间文件：异步不入队；显式 sync 仍走公网（方舟拉参考图）
    skip_mid = _skip_oss_intermediates.get() and not is_kepu_final_media(path)
    if skip_mid and not sync:
        return local_url

    settings = get_settings()
    want_async = (
        not sync
        and bool(settings.oss_upload_async)
    )
    if want_async:
        try:
            from app.services.oss_queue import enqueue_oss_upload

            enqueue_oss_upload(local_url)
            return local_url
        except Exception:  # noqa: BLE001
            logger.exception("OSS enqueue failed for %s, falling back to sync upload", path)

    try:
        return upload_local_sync(path, retries=retries)
    except Exception as exc:  # noqa: BLE001
        logger.error("OSS sync upload failed for %s, keeping local URL: %s", path, exc)
        return local_url


def republish_url(url: str | None, *, sync: bool = True) -> str | None:
    """If url is a local /static path and file exists, upload to OSS and return new URL."""
    if not url:
        return url
    if not is_local_static_url(url):
        return url
    from app.services import oss as oss_svc

    if not oss_svc.oss_enabled():
        return url
    local = local_path_from_url(url)
    if not local or not local.is_file():
        logger.warning("cannot republish missing local media: %s", url)
        return url
    return publish_local(local, sync=sync)
