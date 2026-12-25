"""FP3-D 人類核准 REST：確認卡 approve／查看（簽發一次性 approval_token 的唯一入口）。

權限與信任邊界（對照 FP_3_DESIGN §2、FP180-S1 approval_routes 慣例）：
- 只有已登入的人類使用者（get_current_user session）才能核准；``approver_id`` 由 session
  推導（``user:<id>``）、角色固定 ``human``，**絕不讀 body／query 的 role／approver／now**
  （核准端點不宣告任何 body 模型，夾帶欄位一律被忽略）。
- Agent 服務 token（MCP 用的 Bearer）一律不得呼叫：持有已登記 Agent token 即 403
  ``AGENT_TOKEN_NOT_ALLOWED``（不論模式、不論 Origin；撤銷／過期 token 亦拒）。
- solo mode 沿用 approval_routes 的瀏覽器來源閘門（Origin／Referer 須為本機前端）；GET 只做擁有者檢查（同樣掛 Agent 閘門與 no-store）。
  誠實聲明：同機同帳號程式仍可偽造 Origin，閘門不是密碼學保證——與既有核准端點相同，不放寬。
- 跨專案／非擁有者／未知卡一律回同形 404（``CONFIRMATION_CARD_NOT_FOUND``），不洩露專案或卡存在與否。
- approval_token 只在核准成功的回應回傳一次（``Cache-Control: no-store``）；GET 與 MCP status 皆不回。
- 本切片沒有 reject：service 無對應動作，列 backlog。
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.drama.approval_routes import _require_browser_origin_in_solo
from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.models_agent_mcp import AgentServiceToken
from app.models_confirmation_card import ConfirmationCard
from app.models_drama import DramaProject
from app.services import confirmation_card as cc
from app.services.agent_mcp_auth import hash_agent_token

logger = logging.getLogger(__name__)

router = APIRouter()

_NOT_FOUND = {"code": "CONFIRMATION_CARD_NOT_FOUND", "message": "confirmation card not found"}

# service 穩定碼 → HTTP 狀態（未列出者一律 400，訊息只含穩定碼，不含內部細節）。
_STATUS_BY_CODE = {
    "CARD_NOT_FOUND": 404,
    "CARD_EXPIRED": 410,
    "CARD_NOT_PENDING": 409,
    "BOT_APPROVAL_FORBIDDEN": 403,
}


def _not_found() -> HTTPException:
    return HTTPException(404, dict(_NOT_FOUND))


# 可能承載 Agent 服務 token 的標頭（deps／agent_mcp_auth 目前只認 Authorization；其餘為縱深防禦）。
_AGENT_CREDENTIAL_HEADERS = (
    "authorization", "proxy-authorization", "x-api-key", "x-agent-token", "x-agent-api-key",
    "x-auth-token", "api-key",
)
_DIGEST_CHUNK = 100


def _candidate_token_digests(request: Request) -> set[str]:
    """從所有憑證標頭的原始位元組抽出每個以任意空白分隔的片段並雜湊。

    刻意不依賴 scheme 解析：前導空白、Tab、多空白、無 scheme、重複標頭都以「任何片段命中即拒」處理。
    原始值同時以 latin-1（Starlette 預設）與 utf-8 兩種解碼各拆一次，Unicode 空白（全角／NBSP）
    不論以哪種編碼上線都會切開。
    """
    digests: set[str] = set()
    for raw_name, raw_value in request.headers.raw:
        if raw_name.decode("latin-1").lower() not in _AGENT_CREDENTIAL_HEADERS:
            continue
        for text in (raw_value.decode("latin-1"), raw_value.decode("utf-8", errors="replace")):
            for fragment in text.split():  # str.split()：任意 Unicode 空白
                try:
                    digests.add(hash_agent_token(fragment))
                except ValueError:
                    continue
    return digests


async def _reject_agent_service_token(request: Request, db: AsyncSession = Depends(get_db)) -> None:
    """MCP／Agent 服務 token 不得通過人類依賴（硬拒絕，與 Origin 閘門無關；含已撤銷 token）。"""
    digests = sorted(_candidate_token_digests(request))
    for i in range(0, len(digests), _DIGEST_CHUNK):
        chunk = digests[i : i + _DIGEST_CHUNK]
        found = await db.scalar(
            select(AgentServiceToken.id).where(AgentServiceToken.token_hash.in_(chunk)).limit(1)
        )
        if found is not None:
            raise HTTPException(
                403,
                {"code": "AGENT_TOKEN_NOT_ALLOWED", "message": "agent service tokens cannot act as a human approver"},
            )


async def _require_owner_or_404(db: AsyncSession, project_id: int, user: User) -> None:
    project = await db.get(DramaProject, project_id)
    if project is None or project.user_id != user.id:
        raise _not_found()


def _map_service_error(exc: cc.ConfirmationCardError) -> HTTPException:
    status = _STATUS_BY_CODE.get(exc.code)
    if status == 404:
        return _not_found()
    if status is None:
        # 未預期的穩定碼：只回碼與通用訊息，不轉出 service 訊息（避免任何內部細節外洩）。
        return HTTPException(400, {"code": exc.code, "message": "request rejected"})
    return HTTPException(status, {"code": exc.code, "message": str(exc).partition(": ")[2] or exc.code})


@router.post("/projects/{project_id}/confirmation-cards/{card_id}/approve")
async def approve_confirmation_card(
    response: Response,
    project_id: Annotated[int, Path(gt=0)],
    card_id: Annotated[str, Path(min_length=1, max_length=64)],
    _agent_gate: None = Depends(_reject_agent_service_token),
    _origin_gate: None = Depends(_require_browser_origin_in_solo),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """人類核准並簽發一次性 approval_token（只回一次）。身分／角色／時間皆由伺服器決定。"""
    await _require_owner_or_404(db, project_id, user)
    try:
        approved = await cc.approve_card(
            db,
            project_id=project_id,
            card_id=card_id,
            approver_id=f"user:{user.id}",
            approver_role="human",
        )
    except cc.ConfirmationCardError as exc:
        raise _map_service_error(exc) from None
    response.headers["Cache-Control"] = "no-store"
    return approved


@router.get("/projects/{project_id}/confirmation-cards/{card_id}")
async def get_confirmation_card(
    response: Response,
    project_id: Annotated[int, Path(gt=0)],
    card_id: Annotated[str, Path(min_length=1, max_length=64)],
    _agent_gate: None = Depends(_reject_agent_service_token),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """人類查看卡內容（operation／payload／狀態／過期）；不含 approval_token。"""
    await _require_owner_or_404(db, project_id, user)
    response.headers["Cache-Control"] = "no-store"
    row = (
        await db.execute(
            select(ConfirmationCard).where(
                ConfirmationCard.id == card_id, ConfirmationCard.project_id == project_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise _not_found()
    status = await cc.get_card_status(db, project_id=project_id, card_id=card_id)
    return {**status, "payload": row.payload}


class ConfirmationCardRequestIn(BaseModel):
    """FP-G3：人類（owner）建卡入參；operation／payload 由 service 驗證（fail-closed）。"""

    operation: str = Field(min_length=1, max_length=64)
    payload: dict[str, Any]
    expires_in_sec: int | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


@router.post("/projects/{project_id}/confirmation-cards")
async def create_confirmation_card(
    response: Response,
    project_id: Annotated[int, Path(gt=0)],
    body: ConfirmationCardRequestIn,
    _agent_gate: None = Depends(_reject_agent_service_token),
    _origin_gate: None = Depends(_require_browser_origin_in_solo),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """人類建立 pending 確認卡（FP-G3 前端重生流程入口）。

    與 MCP confirm_card_request 同語意但僅限人類 owner：agent 服務 token 一律 403；
    solo mode 沿用瀏覽器來源閘門。**不簽發 token**——token 仍只由 approve 端點回一次。
    跨專案／非擁有者一律同形 404；service 穩定碼經 _map_service_error 映射，不外洩細節。
    """
    await _require_owner_or_404(db, project_id, user)
    kwargs: dict[str, Any] = {}
    if body.expires_in_sec is not None:
        kwargs["expires_in_sec"] = body.expires_in_sec
    if body.idempotency_key is not None:
        kwargs["idempotency_key"] = body.idempotency_key
    try:
        card = await cc.request_card(
            db,
            project_id=project_id,
            operation=body.operation,
            payload=body.payload,
            **kwargs,
        )
    except cc.ConfirmationCardError as exc:
        raise _map_service_error(exc) from None
    response.headers["Cache-Control"] = "no-store"
    return card
