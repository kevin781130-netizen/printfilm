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

import hashlib
import hmac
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


def private_dir(project_id: int) -> Path:
    path = PRIVATE_ROOT / f"p{int(project_id)}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_private_url(url: str | None) -> bool:
    return bool(url) and _URL_RE.match(str(url).split("?", 1)[0]) is not None


def resolve_private(url: str | None) -> Path | None:
    """服务端内部读取（FFmpeg、参考图、导出）：把私有资产 URL 映射到磁盘文件；越界或符号连结一律 None。"""
    match = _URL_RE.match(str(url or "").split("?", 1)[0])
    if not match:
        return None
    path = PRIVATE_ROOT / f"p{int(match.group(1))}" / match.group(2)
    try:
        if path.is_symlink() or not path.is_file():
            return None
        path.resolve().relative_to(PRIVATE_ROOT.resolve())
    except (OSError, ValueError):
        return None
    return path


def migrate_legacy(static_generated: Path) -> int:
    """历史数据：把曾经落在公开 static 下的 studio_* 上传文件搬进私有目录（幂等，逐个原子替换）。"""
    moved = 0
    if not static_generated.is_dir():
        return 0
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
