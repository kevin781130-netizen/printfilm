"""Studio 私有素材：存放在 static 之外，只能经授权访问。

设计要点
- 私有文件放在 ``backend/private_media/p{project_id}/``，不在任何公开静态目录之下，
  因此无论怎样改写 URL（大小写、百分号编码、8.3 短名、NTFS 备用数据流）都读不到它。
- 资产 URL 仍保持 ``/static/generated/p{id}/studio_<uuid>.<ext>``（画布引用、历史数据、服务端读取全部兼容）；
  ``GuardedStaticFiles`` 拦截所有 ``studio_`` 路径，校验后才从私有目录出文件（GET/HEAD/Range 同一套检查）。
- 浏览器的 <img>/<video>/<audio> 无法带 Authorization 头：登录后由 ``POST /api/auth/media-session`` 下发
  短时（15 分钟）HttpOnly 媒体 Cookie，只对本接口有效，不是登录令牌，也不会出现在 URL 里。
- 每次请求都重新核对：资产记录存在、属于该项目、用户仍有该项目访问权（成员被移除立即失效）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import logging
import os
import re
import time
from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.staticfiles import StaticFiles

from app.config import get_settings

logger = logging.getLogger(__name__)

PRIVATE_ROOT = Path(__file__).resolve().parents[2] / "private_media"
COOKIE_NAME = "pf_media"
COOKIE_TTL_SEC = 900
_NAME = r"studio_[0-9a-f]{32}\.[a-z0-9]{2,5}"
_URL_RE = re.compile(rf"^/static/generated/p(\d+)/({_NAME})$")
_REL_RE = re.compile(rf"^generated/p(\d+)/({_NAME})$")

# 生成参考图的暂存输入（原先落在公开的 generated/p0/tools/u{id}/，文件名为 12 位 hex）。
_TOOLS_NAME = r"[0-9a-f]{12}\.[a-z0-9]{2,5}"
_TOOLS_URL_RE = re.compile(rf"^/static/generated/p0/tools/u(\d+)/({_TOOLS_NAME})$")
_TOOLS_REL_RE = re.compile(rf"^generated/p0/tools/u\d+/{_TOOLS_NAME}$")
REF_TTL_SEC = 900
REF_MAX_USES = 5
REF_INPUT_MAX_AGE_SEC = 24 * 3600


def private_dir(project_id: int) -> Path:
    path = PRIVATE_ROOT / f"p{int(project_id)}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_private_url(url: str | None) -> bool:
    return bool(url) and _URL_RE.match(str(url).split("?", 1)[0]) is not None


def _confirm(path: Path) -> Path | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        path.resolve().relative_to(PRIVATE_ROOT.resolve())
    except (OSError, ValueError):
        return None
    return path


def resolve_private(url: str | None) -> Path | None:
    """服务端内部读取（FFmpeg、参考图、导出）：把私有资产 URL 映射到磁盘文件；越界或符号连结一律 None。"""
    text = str(url or "").split("?", 1)[0]
    match = _URL_RE.match(text)
    if match:
        return _confirm(PRIVATE_ROOT / f"p{int(match.group(1))}" / match.group(2))
    match = _TOOLS_URL_RE.match(text)
    if match:
        return _confirm(PRIVATE_ROOT / "tools" / f"u{int(match.group(1))}" / match.group(2))
    return None


def tools_input_dir(user_id: int) -> Path:
    """生成参考图暂存目录（私有，不在 static 之下）。"""
    path = PRIVATE_ROOT / "tools" / f"u{int(user_id)}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_private_input(path: Path) -> bool:
    try:
        return Path(path).resolve().is_relative_to((PRIVATE_ROOT / "tools").resolve())
    except OSError:
        return False


def sweep_tools_inputs(max_age: float = REF_INPUT_MAX_AGE_SEC, now: float | None = None) -> int:
    """回收过期的参考图暂存（任务完成、取消、失败后都不会长期留存；24 小时内仍可供重试）。"""
    removed, cutoff = 0, (now if now is not None else time.time()) - max_age
    root = PRIVATE_ROOT / "tools"
    if not root.is_dir():
        return 0
    for item in root.glob("u*/*"):
        try:
            if item.is_file() and not item.is_symlink() and item.stat().st_mtime < cutoff:
                item.unlink()
                removed += 1
        except OSError:
            continue
    return removed


# --------------------------------------------------------------------------- 外部 Provider 用的短效签名网址
_uses: dict[str, int] = {}
_uses_lock = threading.Lock()


def _ref_key() -> bytes:
    return hashlib.sha256(("printfilm-ref-url:" + get_settings().secret_key).encode()).digest()


def sign_ref(path: Path, now: float | None = None) -> str:
    """用途限定（只读取这一个参考图）、15 分钟有效、最多 5 次取用的令牌；不含登录凭据。"""
    rel = Path(path).resolve().relative_to(PRIVATE_ROOT.resolve()).as_posix()
    body = base64.urlsafe_b64encode(json.dumps({"p": rel, "e": int((now if now is not None else time.time()) + REF_TTL_SEC), "n": secrets.token_hex(8), "u": "ref"}, separators=(",", ":")).encode()).decode().rstrip("=")
    return f"{body}.{hmac.new(_ref_key(), body.encode(), hashlib.sha256).hexdigest()}"


def ref_url(path: Path) -> str:
    from app.services.storage import to_public_url

    return to_public_url(f"/api/ref/{sign_ref(path)}")


def verify_ref(token: str, now: float | None = None, *, consume: bool = False) -> Path | None:
    try:
        body, signature = str(token or "").rsplit(".", 1)
        if not hmac.compare_digest(signature, hmac.new(_ref_key(), body.encode(), hashlib.sha256).hexdigest()):
            return None
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if data.get("u") != "ref" or int(data["e"]) < (now if now is not None else time.time()):
            return None
        rel = str(data["p"])
        if ".." in rel.split("/") or not rel.startswith("tools/"):
            return None
        path = _confirm(PRIVATE_ROOT / rel)
        if path is None:
            return None
        if consume:
            with _uses_lock:
                if len(_uses) > 5000:
                    _uses.clear()
                _uses[body] = _uses.get(body, 0) + 1
                if _uses[body] > REF_MAX_USES:
                    return None
        return path
    except (ValueError, KeyError, TypeError):
        return None


def resolve_ref_url(url: str | None) -> Path | None:
    """服务端内部：若 url 是本站签名参考图网址则直接映射为本机文件（不发 HTTP、不消耗次数）。"""
    match = re.search(r"/api/ref/([A-Za-z0-9_\-]+\.[0-9a-f]{64})$", str(url or "").split("?", 1)[0])
    return verify_ref(match.group(1)) if match else None


def migrate_legacy(static_generated: Path) -> int:
    """历史数据：把曾经落在公开 static 下的 studio_* 上传文件与参考图暂存搬进私有目录（幂等，逐个原子替换）。"""
    moved = 0
    if not static_generated.is_dir():
        return 0
    for folder in static_generated.glob("p0/tools/u*"):
        match = re.fullmatch(r"u(\d+)", folder.name)
        if not match or not folder.is_dir() or folder.is_symlink():
            continue
        for item in folder.iterdir():
            if item.is_symlink() or not item.is_file() or not re.fullmatch(_TOOLS_NAME, item.name):
                continue
            try:
                os.replace(item, tools_input_dir(int(match.group(1))) / item.name)
                moved += 1
            except OSError:
                logger.exception("迁移参考图暂存失败：%s", item)
    for folder in static_generated.glob("p*"):
        match = re.fullmatch(r"p(\d+)", folder.name)
        if not match or not folder.is_dir() or folder.is_symlink():
            continue
        for item in folder.glob("studio_*"):
            if item.is_symlink() or not item.is_file() or not re.fullmatch(_NAME, item.name):
                continue
            target = private_dir(int(match.group(1))) / item.name
            try:
                os.replace(item, target)
                moved += 1
            except OSError:
                logger.exception("迁移私有素材失败：%s", item)
    return moved


# --------------------------------------------------------------------------- 媒体 Cookie
def _key() -> bytes:
    return hashlib.sha256(("printfilm-media-cookie:" + get_settings().secret_key).encode()).digest()


def issue_cookie_value(user_id: int, now: float | None = None) -> str:
    expires = int((now if now is not None else time.time()) + COOKIE_TTL_SEC)
    body = f"{int(user_id)}.{expires}"
    return f"{body}.{hmac.new(_key(), body.encode(), hashlib.sha256).hexdigest()}"


def verify_cookie_value(value: str | None, now: float | None = None) -> int | None:
    try:
        user_id, expires, signature = str(value or "").split(".")
        expected = hmac.new(_key(), f"{user_id}.{expires}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected) or int(expires) < (now if now is not None else time.time()):
            return None
        return int(user_id)
    except (ValueError, TypeError):
        return None


async def _requesting_user(request: Request, db):
    """Bearer（脚本/客户端）或媒体 Cookie（浏览器标签）；两者都不是登录令牌的替代品，仅限本接口。"""
    from app.services.auth import decode_token, get_user_by_id

    user_id = None
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        subject = decode_token(auth[7:].strip())
        user_id = int(subject) if subject and subject.isdigit() else None
    if user_id is None:
        user_id = verify_cookie_value(request.cookies.get(COOKIE_NAME))
    return await get_user_by_id(db, user_id) if user_id else None


async def authorize(request: Request, project_id: int, name: str) -> tuple[int, Path | None]:
    """返回 (状态码, 文件)；状态 200 才有文件。其余情况不区分“不存在”与“无权限”，避免探测。"""
    from sqlalchemy import select

    from app.database import AsyncSessionLocal
    from app.models_drama import DramaAsset
    from app.printfilm_studio.canvas.service import get_project

    async with AsyncSessionLocal() as db:
        user = await _requesting_user(request, db)
        if user is None:
            return 401, None
        url = f"/static/generated/p{project_id}/{name}"
        # 素材库导入副本沿用原文件 URL：任一引用该 URL 的资产所在项目可访问即可。
        owners = list(await db.scalars(select(DramaAsset.project_id).where(DramaAsset.url == url).distinct()))
        if not owners:
            return 404, None
        allowed = False
        for owner_project in owners:
            try:
                await get_project(db, owner_project, user)
                allowed = True
                break
            except Exception:  # 任何拒绝（404/403/业务异常）都视为该项目无权限
                continue
        if not allowed:
            return 404, None
    path = resolve_private(url)
    return (200, path) if path else (404, None)


class GuardedStaticFiles(StaticFiles):
    """公开静态目录 + 私有素材拦截：任何包含 ``studio_`` 的 generated 路径都走授权，其余行为不变。"""

    async def get_response(self, path: str, scope):
        normalized = path.replace("\\", "/")
        if normalized.casefold().split("/", 1)[0].rstrip(" .") == "actor_library":
            raise HTTPException(status_code=404)
        if _TOOLS_REL_RE.match(normalized.casefold()):
            raise HTTPException(status_code=404)  # 参考图暂存不对外提供；外部 Provider 只能用短效签名网址
        if normalized.casefold().startswith("generated/") and "studio_" in normalized.casefold():
            if scope["method"] not in ("GET", "HEAD"):
                raise HTTPException(status_code=405)
            match = _REL_RE.match(normalized)
            if not match:
                raise HTTPException(status_code=404)
            status, file = await authorize(Request(scope), int(match.group(1)), match.group(2))
            if status != 200 or file is None:
                raise HTTPException(status_code=status)
            response = self.file_response(file, os.stat(file), scope)
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response
        return await super().get_response(path, scope)
