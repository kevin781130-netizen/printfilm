"""FP180-S1 核准往返 API。

權限邊界（FIX1，對應 REQA-B B1）：
- 所有端點只限專案擁有者（get_current_user 登入 session）。
- solo mode（FILMPRINT_LOCAL_SOLO_MODE=1）下，deps.get_current_user 對無憑證／
  亂填 Bearer 的請求一律回本機預設擁有者，因此核准類寫入端點（request／
  approve／reject／withdraw）另加瀏覽器來源閘門：必須帶有本機前端來源的
  Origin 或 Referer（localhost／127.0.0.1 的前端埠），缺即 403 並寫入審計。
  GET（list／get）不加此閘門，只做擁有者檢查。
- 誠實聲明：這不是密碼學保證——同機同帳號的程式仍可偽造 Origin 標頭，
  閘門只是降低誤用的防線；真正保險是團隊規則「Bot 不得呼叫核准端點」。
  因此不宣稱「無 Bot 自動核准路徑」。
"""

from __future__ import annotations

import logging
import os
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.models_approval import ApprovalAuditEvent, ApprovalRecord
from app.services.drama import approval_service as svc

logger = logging.getLogger(__name__)

router = APIRouter()

_DEFAULT_FRONTEND_PORTS = (5173, 5174)


def _solo_mode_enabled() -> bool:
    return os.environ.get("FILMPRINT_LOCAL_SOLO_MODE") == "1"


def _frontend_ports() -> tuple[int, ...]:
    """前端埠白名單：取自 settings.cors_origins（預設 localhost/127.0.0.1:5173,5174）。"""
    try:
        from app.config import get_settings

        ports: set[int] = set()
        for origin in get_settings().cors_origins.split(","):
            parsed = urlsplit(origin.strip())
            if parsed.hostname in ("localhost", "127.0.0.1", "::1") and parsed.port:
                ports.add(parsed.port)
        if ports:
            return tuple(sorted(ports))
    except Exception:
        pass
    return _DEFAULT_FRONTEND_PORTS


def _audit_header(value: str | None) -> str | None:
    """審計表 origin/referer 欄為 String(512)，寫入前截斷至 512。"""
    if value is None:
        return None
    return value[:512]


def _is_browser_origin(value: str | None) -> bool:
    if not value:
        return False
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme in ("http", "https")
            and parsed.hostname in ("localhost", "127.0.0.1", "::1")
            and parsed.port in _frontend_ports()
        )
    except ValueError:
        # urlsplit／parsed.port 對畸形來源（如 http://localhost:abc）拋 ValueError：
        # 視為非瀏覽器來源，走「審計後 403」，不讓例外外洩成 500。
        return False


def _browser_origin_present(request: Request) -> bool:
    # Origin 存在時以 Origin 為準，無 Origin 才看 Referer。
    if request.headers.get("origin") is not None:
        return _is_browser_origin(request.headers.get("origin"))
    return _is_browser_origin(request.headers.get("referer"))


def _channel_and_actor(request: Request) -> tuple[str, str]:
    if _browser_origin_present(request):
        return "ui", "browser"
    if request.headers.get("authorization"):
        return "api", "bearer"
    return "api", "none"


async def _require_browser_origin_in_solo(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> None:
    """solo mode 下核准寫入端點必須來自瀏覽器前端；缺即 403 並寫入審計。"""
    if not _solo_mode_enabled():
        return
    if _browser_origin_present(request):
        return
    event = ApprovalAuditEvent(
        action="solo_gate_denied",
        path=str(request.url.path),
        origin=_audit_header(request.headers.get("origin")),
        referer=_audit_header(request.headers.get("referer")),
        has_authorization=bool(request.headers.get("authorization")),
        result="denied",
    )
    db.add(event)
    await db.commit()
    logger.warning(
        "approval write denied in solo mode without browser origin: path=%s origin=%s referer=%s has_auth=%s",
        request.url.path,
        request.headers.get("origin"),
        request.headers.get("referer"),
        bool(request.headers.get("authorization")),
    )
    raise HTTPException(
        403,
        {
            "code": "SOLO_BROWSER_ORIGIN_REQUIRED",
            "message": "approval writes in solo mode require a browser request "
            "from the local frontend (Origin/Referer)",
        },
    )


class ApprovalRequestBody(BaseModel):
    artifact_kind: str = Field(min_length=1, max_length=32)
    artifact_id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)


class ApproveBody(BaseModel):
    current_version: int = Field(ge=1)


def _out(record: ApprovalRecord) -> dict:
    return {
        "id": record.id,
        "project_id": record.project_id,
        "artifact_kind": record.artifact_kind,
        "artifact_id": record.artifact_id,
        "version": record.version,
        "status": record.status,
        "requested_by": record.requested_by,
        "decided_by": record.decided_by,
        "approval_channel": record.approval_channel,
        "actor_source": record.actor_source,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "decided_at": record.decided_at.isoformat() if record.decided_at else None,
    }


@router.post("/projects/{project_id}/approvals")
async def request_approval(
    request: Request,
    project_id: Annotated[int, Path(gt=0)],
    body: ApprovalRequestBody,
    _gate: None = Depends(_require_browser_origin_in_solo),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    channel, actor = _channel_and_actor(request)
    record = await svc.request_approval(
        db,
        project_id=project_id,
        artifact_kind=body.artifact_kind,
        artifact_id=body.artifact_id,
        version=body.version,
        user=user,
        approval_channel=channel,
        actor_source=actor,
    )
    return _out(record)


@router.get("/projects/{project_id}/approvals")
async def list_approvals(
    project_id: Annotated[int, Path(gt=0)],
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    records = await svc.list_approvals(db, project_id=project_id, user=user)
    return {"items": [_out(r) for r in records]}


@router.get("/projects/{project_id}/approvals/{record_id}")
async def get_approval(
    project_id: Annotated[int, Path(gt=0)],
    record_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    record = await svc.get_approval(db, project_id=project_id, record_id=record_id, user=user)
    return _out(record)


@router.post("/projects/{project_id}/approvals/{record_id}/approve")
async def approve(
    request: Request,
    project_id: Annotated[int, Path(gt=0)],
    record_id: str,
    body: ApproveBody,
    _gate: None = Depends(_require_browser_origin_in_solo),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    channel, actor = _channel_and_actor(request)
    # solo mode 已由閘門保證瀏覽器來源；非 solo 以有效 JWT 登入視為人類通道。
    human_origin = _browser_origin_present(request) or not _solo_mode_enabled()
    record = await svc.approve(
        db,
        project_id=project_id,
        record_id=record_id,
        current_version=body.current_version,
        user=user,
        human_origin=human_origin,
        approval_channel=channel,
        actor_source=actor,
    )
    return _out(record)


@router.post("/projects/{project_id}/approvals/{record_id}/reject")
async def reject(
    request: Request,
    project_id: Annotated[int, Path(gt=0)],
    record_id: str,
    _gate: None = Depends(_require_browser_origin_in_solo),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    channel, actor = _channel_and_actor(request)
    record = await svc.reject(
        db, project_id=project_id, record_id=record_id, user=user,
        approval_channel=channel, actor_source=actor,
    )
    return _out(record)


@router.post("/projects/{project_id}/approvals/{record_id}/withdraw")
async def withdraw(
    request: Request,
    project_id: Annotated[int, Path(gt=0)],
    record_id: str,
    _gate: None = Depends(_require_browser_origin_in_solo),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    channel, actor = _channel_and_actor(request)
    record = await svc.withdraw(
        db, project_id=project_id, record_id=record_id, user=user,
        approval_channel=channel, actor_source=actor,
    )
    return _out(record)
