"""FP3-A：MCP 確認卡 service（人類核准 → 一次性 approval_token → 排程入列）。

安全語意（FP_3_DESIGN §2/§5）：
- request 只建 pending 卡，綁 project_id＋operation＋sha256(canonical_json(payload))；
  未核准絕不入列生成。
- 只有人類（approver_role == "human"）能核准；bot 一律拒。
- approval_token 明文只回傳一次，庫內只存 SHA-256 雜湊；綁卡、專案與參數雜湊。
- consume 成功即銷毀（status → consumed、清除 token 雜湊），重放必拒；並發
  consume 以條件 UPDATE 序列化，只成功一次。
- 過期（卡片或 token）失效；任何異常／型別錯／NaN 一律 fail-closed。
本切片只做 service 層：不註冊 MCP 工具、不碰 GPU、不 dispatch 生成。
"""
from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_confirmation_card import (
    OPERATION_GENERATION_SCHEDULE,
    STATUS_APPROVED,
    STATUS_CONSUMED,
    STATUS_PENDING,
    ConfirmationCard,
)

DEFAULT_EXPIRES_IN_SEC = 900
MAX_EXPIRES_IN_SEC = 3600
MAX_PAYLOAD_BYTES = 65_536
MAX_PAYLOAD_DEPTH = 20
_MAX_STRING_LEN = 4_096

_OPERATIONS = frozenset({OPERATION_GENERATION_SCHEDULE})


class ConfirmationCardError(ValueError):
    """穩定錯誤碼（``CODE: message``）；宿主可映射為 JSON-RPC -32602。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _fail(code: str, message: str) -> ConfirmationCardError:
    return ConfirmationCardError(code, message)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _resolve_now(now: datetime | None) -> datetime:
    """正規化為 UTC aware datetime。

    帶時區的 ``now`` 一律 ``.astimezone(timezone.utc)``——SQLite 寫入會丟棄
    ``tzinfo``，若不轉換，+08:00 的呼叫端會把過期時間寫晚 8 小時（P2-1）。
    naive datetime 的語意明確定義為「已是 UTC」：直接補上 ``timezone.utc``，
    不拒絕（既有呼叫端依賴此語意，測試釘住）。
    """
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime):
        raise _fail("INVALID_NOW", "now must be a datetime")
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _validate_project_id(project_id: Any) -> int:
    if not _is_int(project_id) or project_id <= 0:
        raise _fail("INVALID_PROJECT_ID", "project_id must be a positive int")
    return project_id


def _validate_payload(payload: Any) -> None:
    if not isinstance(payload, dict):
        raise _fail("INVALID_PAYLOAD", "payload must be a JSON object")

    def _walk(value: Any, depth: int) -> None:
        if depth > MAX_PAYLOAD_DEPTH:
            raise _fail("INVALID_PAYLOAD", "payload nesting too deep")
        if isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise _fail("INVALID_PAYLOAD", "payload keys must be strings")
                _walk(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                _walk(item, depth + 1)
        elif isinstance(value, str):
            if len(value) > _MAX_STRING_LEN:
                raise _fail("INVALID_PAYLOAD", "payload string too long")
        elif isinstance(value, bool) or value is None:
            return
        elif isinstance(value, int):
            return
        elif isinstance(value, float):
            if value != value or value in (float("inf"), float("-inf")):
                raise _fail("INVALID_PAYLOAD", "payload must be finite (no NaN/inf)")
        else:
            raise _fail("INVALID_PAYLOAD", f"unsupported payload type: {type(value).__name__}")

    _walk(payload, 0)


def payload_hash(payload: dict) -> str:
    """canonical JSON（鍵排序、緊湊、NaN/inf 拒）取 SHA-256 hex。"""
    _validate_payload(payload)
    try:
        canonical = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        encoded = canonical.encode("utf-8")  # 孤立代理字元等 encode 例外亦 fail-closed
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise _fail("INVALID_PAYLOAD", f"payload is not JSON-serializable: {exc}") from None
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise _fail("INVALID_PAYLOAD", "payload too large")
    return hashlib.sha256(encoded).hexdigest()


def require_generate_scope(allow_generate: Any) -> None:
    """新工具一律要求顯式 generate scope：僅 ``True``（bool）放行。

    ``None``（歷史 allow_write 隱含語意）與 ``False``、truthy 非 True 一律拒。
    """
    if allow_generate is not True:
        raise _fail(
            "GENERATE_SCOPE_REQUIRED",
            "generation tools require an explicit generate scope (allow_generate must be True)",
        )


def _iso(value: datetime | None) -> str | None:
    return _as_utc(value).isoformat() if value is not None else None


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite 讀回 naive datetime；統一視為 UTC，避免與 aware now 比較拋錯。"""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _effective_status(row: ConfirmationCard, now: datetime) -> str:
    if row.status in (STATUS_PENDING, STATUS_APPROVED) and now >= _as_utc(row.card_expires_at):
        return "expired"
    return row.status


def _serialize(row: ConfirmationCard, now: datetime) -> dict[str, Any]:
    return {
        "card_id": row.id,
        "project_id": row.project_id,
        "operation": row.operation,
        "payload_hash": row.payload_hash,
        "status": _effective_status(row, now),
        "idempotency_key": row.idempotency_key,
        "approver_id": row.approver_id,
        "expires_at": _iso(row.card_expires_at),
        "token_expires_at": _iso(row.token_expires_at),
        "created_at": _iso(row.created_at),
        "approved_at": _iso(row.approved_at),
        "consumed_at": _iso(row.consumed_at),
    }


async def request_card(
    db: AsyncSession,
    *,
    project_id: Any,
    operation: Any,
    payload: Any,
    expires_in_sec: Any = DEFAULT_EXPIRES_IN_SEC,
    idempotency_key: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """建立 pending 卡；idempotency_key 重送回既有卡（異 payload 必拒）。"""
    project_id = _validate_project_id(project_id)
    if not isinstance(operation, str) or operation not in _OPERATIONS:
        raise _fail("INVALID_OPERATION", f"operation must be one of {sorted(_OPERATIONS)}")
    if not _is_int(expires_in_sec) or not 1 <= expires_in_sec <= MAX_EXPIRES_IN_SEC:
        raise _fail(
            "INVALID_EXPIRES_IN_SEC",
            f"expires_in_sec must be an int in [1, {MAX_EXPIRES_IN_SEC}]",
        )
    if idempotency_key is not None and (
        not isinstance(idempotency_key, str)
        or not 1 <= len(idempotency_key.strip()) <= 128
    ):
        raise _fail("INVALID_IDEMPOTENCY_KEY", "idempotency_key must be a string of 1-128 chars")
    if isinstance(idempotency_key, str):
        idempotency_key = idempotency_key.strip()
    now = _resolve_now(now)
    digest = payload_hash(payload)

    if idempotency_key:
        existing = (
            await db.execute(
                select(ConfirmationCard).where(
                    ConfirmationCard.project_id == project_id,
                    ConfirmationCard.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.payload_hash != digest:
                raise _fail(
                    "IDEMPOTENCY_KEY_REUSED",
                    "idempotency_key already used with a different payload",
                )
            return {**_serialize(existing, now), "replayed": True}

    row = ConfirmationCard(
        id=str(uuid.uuid4()),
        project_id=project_id,
        operation=operation,
        payload=payload,
        payload_hash=digest,
        status=STATUS_PENDING,
        idempotency_key=idempotency_key,
        card_expires_at=now + timedelta(seconds=expires_in_sec),
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        # 並發重送：回既有卡（若為異 payload，序列化後雜湊不同仍須拒）
        if idempotency_key:
            existing = (
                await db.execute(
                    select(ConfirmationCard).where(
                        ConfirmationCard.project_id == project_id,
                        ConfirmationCard.idempotency_key == idempotency_key,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None and existing.payload_hash == digest:
                return {**_serialize(existing, now), "replayed": True}
        raise _fail("CARD_REQUEST_FAILED", "confirmation card could not be created") from None
    await db.refresh(row)
    return {**_serialize(row, now), "replayed": False}


async def get_card_status(
    db: AsyncSession, *, project_id: Any, card_id: Any, now: datetime | None = None
) -> dict[str, Any]:
    """跨專案或未知 id 一律回與未知同形（pending、無雜湊/過期資訊），不洩他專案資訊。"""
    project_id = _validate_project_id(project_id)
    now = _resolve_now(now)
    unknown = {
        "card_id": card_id if isinstance(card_id, str) else None,
        "project_id": project_id,
        "operation": None,
        "payload_hash": None,
        "status": STATUS_PENDING,
        "idempotency_key": None,
        "approver_id": None,
        "expires_at": None,
        "token_expires_at": None,
        "created_at": None,
        "approved_at": None,
        "consumed_at": None,
        "replayed": False,
    }
    if not isinstance(card_id, str) or not card_id:
        return unknown
    row = (
        await db.execute(
            select(ConfirmationCard).where(
                ConfirmationCard.id == card_id, ConfirmationCard.project_id == project_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return unknown
    return {**_serialize(row, now), "replayed": False}


async def approve_card(
    db: AsyncSession,
    *,
    project_id: Any,
    card_id: Any,
    approver_id: Any,
    approver_role: Any,
    now: datetime | None = None,
) -> dict[str, Any]:
    """人類核准並簽發一次性 approval_token；bot 代核准一律拒。

    角色必須精確等於 ``"human"``（不 strip、不 lower），且呼叫端必須由已認證
    session 推導 approver_id/approver_role——絕不得轉傳 MCP/REST args 內的
    role/now 參數。``now`` 僅供測試注入，生產路徑不應傳入。
    """
    project_id = _validate_project_id(project_id)
    if approver_role != "human":
        raise _fail("BOT_APPROVAL_FORBIDDEN", "only a human approver may approve a card")
    if not isinstance(approver_id, str) or not 1 <= len(approver_id.strip()) <= 128:
        raise _fail("INVALID_APPROVER", "approver_id must be a non-empty string")
    if not isinstance(card_id, str) or not card_id:
        raise _fail("CARD_NOT_FOUND", "confirmation card not found")
    now = _resolve_now(now)
    row = (
        await db.execute(
            select(ConfirmationCard).where(
                ConfirmationCard.id == card_id, ConfirmationCard.project_id == project_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise _fail("CARD_NOT_FOUND", "confirmation card not found")
    if now >= _as_utc(row.card_expires_at):
        raise _fail("CARD_EXPIRED", "confirmation card has expired")
    if row.status != STATUS_PENDING:
        raise _fail("CARD_NOT_PENDING", f"confirmation card is not pending (status={row.status})")

    # 條件 UPDATE 序列化並發核准：只有先寫入者成功，後者 rowcount==0 → CARD_NOT_PENDING，
    # 避免先核准者的 token/approver 被覆蓋。token 雜湊用新值寫入，舊 token 即失效。
    token = secrets.token_urlsafe(32)
    try:
        result = await db.execute(
            update(ConfirmationCard)
            .where(
                ConfirmationCard.id == card_id,
                ConfirmationCard.project_id == project_id,
                ConfirmationCard.status == STATUS_PENDING,
            )
            .values(
                approver_id=approver_id.strip(),
                approver_role="human",
                approval_token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
                token_expires_at=row.card_expires_at,
                approved_at=now,
                status=STATUS_APPROVED,
            )
        )
        if result.rowcount != 1:
            await db.rollback()
            raise _fail("CARD_NOT_PENDING", "confirmation card is not pending")
        await db.commit()
    except ConfirmationCardError:
        raise
    except SQLAlchemyError:
        await db.rollback()
        raise _fail("CARD_NOT_PENDING", "confirmation card is not pending") from None
    fresh = (
        await db.execute(
            select(ConfirmationCard).where(ConfirmationCard.id == card_id)
        )
    ).scalar_one()
    return {**_serialize(fresh, now), "approval_token": token}


async def consume_approval(
    db: AsyncSession,
    *,
    project_id: Any,
    token: Any,
    payload: Any,
    now: datetime | None = None,
) -> dict[str, Any]:
    """驗 token＋專案＋參數雜湊＋未過期；成功即銷毀，重放必拒。"""
    project_id = _validate_project_id(project_id)
    if not isinstance(token, str) or not token:
        raise _fail("APPROVAL_TOKEN_INVALID", "approval token is required")
    now = _resolve_now(now)
    digest = payload_hash(payload)  # 型別錯/NaN 一律在此 fail-closed
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = (
        await db.execute(
            select(ConfirmationCard).where(
                ConfirmationCard.approval_token_hash == token_hash
            )
        )
    ).scalar_one_or_none()
    if row is None or row.project_id != project_id:
        raise _fail("APPROVAL_TOKEN_INVALID", "approval token is invalid")
    if row.status == STATUS_CONSUMED:
        raise _fail("APPROVAL_TOKEN_ALREADY_CONSUMED", "approval token has already been consumed")
    if row.status != STATUS_APPROVED:
        raise _fail("APPROVAL_TOKEN_INVALID", "approval token is invalid")
    if row.payload_hash != digest:
        raise _fail("APPROVAL_TOKEN_INVALID", "payload does not match the approved card")
    if now >= _as_utc(row.card_expires_at) or (
        row.token_expires_at is not None and now >= _as_utc(row.token_expires_at)
    ):
        raise _fail("APPROVAL_TOKEN_EXPIRED", "approval token has expired")

    # 條件 UPDATE 序列化並發 consume：只有第一個成功，其餘 rowcount==0。
    try:
        result = await db.execute(
            update(ConfirmationCard)
            .where(
                ConfirmationCard.id == row.id,
                ConfirmationCard.status == STATUS_APPROVED,
                ConfirmationCard.approval_token_hash == token_hash,
            )
            .values(
                status=STATUS_CONSUMED,
                consumed_at=now,
                approval_token_hash=None,
            )
        )
        if result.rowcount != 1:
            await db.rollback()
            raise _fail(
                "APPROVAL_TOKEN_ALREADY_CONSUMED",
                "approval token has already been consumed",
            )
        await db.commit()
    except ConfirmationCardError:
        raise
    except SQLAlchemyError:
        await db.rollback()
        raise _fail("APPROVAL_TOKEN_INVALID", "approval token is invalid") from None
    return {
        "card_id": row.id,
        "project_id": row.project_id,
        "operation": row.operation,
        "status": STATUS_CONSUMED,
        "replayed": False,
    }
