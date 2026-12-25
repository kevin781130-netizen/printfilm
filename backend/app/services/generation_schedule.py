"""FP3-C1：生成排程 service——只入列 pending，絕不派發。

安全語意（FP_3_DESIGN §1–§5）：
- ``create_schedule`` 嚴格 ``confirm is True`` 與 ``allow_generate is True``；
  先驗證 schedule 形狀與預算閘門（``check_preprod_total_length``，缺口
  ``PREPROD_TOTAL_LENGTH_INSUFFICIENT``），**再** consume FP3-A 一次性
  approval_token（operation 須為 ``generation_schedule``、參數雜湊須等於
  本次 schedule 的 canonical 雜湊，竄改一欄必拒）。預算/驗證失敗時 token
  不被燒毀；consume 後寫入失敗屬殘餘風險（consume 為獨立交易，見
  ``consume_approval`` 內部 commit），本切片以事前全驗證降低發生率。
- 冪等鍵 ``(project_id, approval_token 雜湊, payload_hash)``：同鍵重送回
  原排程 ``replayed=True``；同 token 異 payload 拒 ``IDEMPOTENCY_KEY_REUSED``。
- 排程列帶 ``card_id``（consume 後的被消費確認卡 id）；一卡一排程
  （model ``card_id`` unique），replayed 路徑回傳原列含 ``card_id``。
- ``list_schedules`` 只查本專案，跨專案/未知專案回空列表（同形）。
- 本模組不 import dispatch/ComfyUI，入列後不派發生成。
- 入列時 ``shots`` 為呼叫端自報值（未查 DB 核對 ``shot_ids`` 存在/歸屬/實長）：
  列一律標記 ``budget_verified=False``；FP3-E 派發前必須重驗 shot_ids 歸屬
  與真實鏡長 >=181s，未重驗通過不得派發。
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_generation_schedule import STATUS_PENDING, GenerationSchedule
from app.services import confirmation_card as _cc
from app.services.preprod_budget import PreprodBudgetError, check_preprod_total_length

_OPERATION = "generation_schedule"
_ALLOWED_STATUSES = frozenset({STATUS_PENDING})


class GenerationScheduleError(ValueError):
    """穩定錯誤碼（``CODE: message``）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _fail(code: str, message: str) -> GenerationScheduleError:
    return GenerationScheduleError(code, message)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_project_id(project_id: Any) -> int:
    if not _is_int(project_id) or project_id <= 0:
        raise _fail("INVALID_PROJECT_ID", "project_id must be a positive int")
    return project_id


def _resolve_now(now: datetime | None) -> datetime:
    """正規化為 UTC aware datetime（同 confirmation_card._resolve_now，FP3 R3 P2-1）。

    帶時區的 ``now`` 一律 ``.astimezone(timezone.utc)``；naive datetime 語意
    明確定義為「已是 UTC」，直接補上 ``timezone.utc``。
    """
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime):
        raise _fail("INVALID_NOW", "now must be a datetime")
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _validate_schedule(schedule: Any) -> None:
    """形狀驗證（大小/深度/NaN 委 payload_hash fail-closed），並檢查 shots。"""
    if not isinstance(schedule, dict):
        raise _fail("INVALID_PAYLOAD", "schedule must be a JSON object")
    _cc.payload_hash(schedule)  # 型別錯/NaN/超長/過深一律 INVALID_PAYLOAD
    shots = schedule.get("shots")
    if not isinstance(shots, list) or not shots:
        raise _fail("INVALID_PAYLOAD", "schedule.shots must be a non-empty list")
    for shot in shots:
        if not isinstance(shot, dict):
            raise _fail("INVALID_PAYLOAD", "each shot must be an object")
        if "duration" not in shot and "duration_sec" not in shot:
            raise _fail("INVALID_PAYLOAD", "each shot needs duration or duration_sec")
        if "duration" in shot and "duration_sec" in shot:
            # P2-2：雙欄位同時出現且值不同（或任一欄位型別不合）一律 fail-closed，
            # 不得讓預算閘門靜默只讀 duration 而與自報 duration_sec 脫鉤。
            # 兩值相等的重複宣告無歧義，允許通過。單欄位型別錯誤維持既有
            # 預算閘門 PREPROD_TOTAL_LENGTH_INVALID 語意，不在此攔截。
            for key in ("duration", "duration_sec"):
                if isinstance(shot[key], bool) or not isinstance(shot[key], (int, float)):
                    raise _fail("INVALID_PAYLOAD", f"each shot {key} must be a number")
            if float(shot["duration"]) != float(shot["duration_sec"]):
                raise _fail(
                    "INVALID_PAYLOAD",
                    "shot duration and duration_sec conflict; declare only one",
                )
    if "shot_ids" in schedule:
        ids = schedule["shot_ids"]
        if not isinstance(ids, list) or not ids or any(not _is_int(i) or i <= 0 for i in ids):
            raise _fail("INVALID_PAYLOAD", "schedule.shot_ids must be a non-empty list of positive ints")
    if "plan_ref" in schedule and (
        not isinstance(schedule["plan_ref"], str) or not 1 <= len(schedule["plan_ref"]) <= 256
    ):
        raise _fail("INVALID_PAYLOAD", "schedule.plan_ref must be a string of 1-256 chars")


def _serialize(row: GenerationSchedule) -> dict[str, Any]:
    return {
        "schedule_id": row.id,
        "project_id": row.project_id,
        "schedule": row.schedule,
        "payload_hash": row.payload_hash,
        "status": row.status,
        # FP3-E P2-2：排程與消費的確認卡 1-to-1 綁定。
        "card_id": row.card_id,
        "budget_verified": bool(getattr(row, "budget_verified", False)),
        "created_at": row.created_at.isoformat() if row.created_at is not None else None,
    }


async def create_schedule(
    db: AsyncSession,
    *,
    project_id: Any,
    schedule: Any,
    approval_token: Any,
    confirm: Any = None,
    allow_generate: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """驗證＋預算閘門 → consume 確認卡 → 只寫 pending 排程列。"""
    project_id = _validate_project_id(project_id)
    if confirm is not True:
        raise _fail("INVALID_CONFIRM", "confirm must be exactly True")
    if allow_generate is not True:
        raise _fail(
            "GENERATE_SCOPE_REQUIRED",
            "generation tools require an explicit generate scope (allow_generate must be True)",
        )
    if not isinstance(approval_token, str) or not approval_token:
        raise _fail("INVALID_APPROVAL_TOKEN", "approval_token is required")
    _validate_schedule(schedule)
    digest = _cc.payload_hash(schedule)
    token_hash = hashlib.sha256(approval_token.encode("utf-8")).hexdigest()
    now = _resolve_now(now)

    # 冪等：同 token 既有排程 → 同 payload 回 replayed，異 payload 拒。
    existing = (
        await db.execute(
            select(GenerationSchedule).where(
                GenerationSchedule.project_id == project_id,
                GenerationSchedule.approval_token_hash == token_hash,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.payload_hash != digest:
            raise _fail(
                "IDEMPOTENCY_KEY_REUSED",
                "approval token already used with a different schedule",
            )
        return {**_serialize(existing), "replayed": True}

    # 預算閘門在 consume 之前：缺口/非法一律 fail-closed 且不燒 token。
    try:
        sufficient = check_preprod_total_length(schedule["shots"])
    except (PreprodBudgetError, OverflowError):
        # P3-2：duration 溢位（10**400 → float() OverflowError；1e308+1e308 →
        # math.fsum OverflowError）原生例外會變宿主 500；轉成穩定
        # GenerationScheduleError（仍發生在 consume 前，不燒 token）。
        raise _fail(
            "PREPROD_TOTAL_LENGTH_INVALID", "total shot length cannot be computed"
        ) from None
    if not sufficient:
        raise _fail(
            "PREPROD_TOTAL_LENGTH_INSUFFICIENT",
            "total shot length is below the minimum required",
        )

    # consume：驗 token＋專案＋參數雜湊＋未過期，成功即銷毀（重放必拒）。
    consumed = await _cc.consume_approval(
        db, project_id=project_id, token=approval_token, payload=schedule, now=now
    )
    if consumed.get("operation") != _OPERATION:
        raise _fail("INVALID_OPERATION", "approval was not issued for generation_schedule")

    # FP3-E P2-2：consume 成功回傳被消費卡 id；排程與卡 1-to-1（model 唯一約束）。
    card_id = consumed.get("card_id")
    if not isinstance(card_id, str) or not card_id:
        raise _fail("CARD_ID_MISSING", "consumed approval did not return card_id")

    row = GenerationSchedule(
        project_id=project_id,
        schedule=schedule,
        payload_hash=digest,
        approval_token_hash=token_hash,
        status=STATUS_PENDING,
        card_id=card_id,
        budget_verified=False,  # 入列自報 shots，未經 DB 重驗（FP3-E 派發前責任）
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        again = (
            await db.execute(
                select(GenerationSchedule).where(
                    GenerationSchedule.project_id == project_id,
                    GenerationSchedule.approval_token_hash == token_hash,
                    GenerationSchedule.payload_hash == digest,
                )
            )
        ).scalar_one_or_none()
        if again is not None:
            return {**_serialize(again), "replayed": True}
        raise _fail("SCHEDULE_CREATE_FAILED", "generation schedule could not be created") from None
    except SQLAlchemyError:
        await db.rollback()
        raise _fail("SCHEDULE_CREATE_FAILED", "generation schedule could not be created") from None
    await db.refresh(row)
    return {**_serialize(row), "replayed": False}


async def list_schedules(
    db: AsyncSession,
    *,
    project_id: Any,
    status: Any = None,
) -> dict[str, Any]:
    """只查本專案排程；跨專案/未知專案回空列表。"""
    project_id = _validate_project_id(project_id)
    # P3-2：status=[]/{} 會在 `not in frozenset` 觸發原生 TypeError（unhashable）
    # → 宿主 500；先驗型別（fail-closed → GenerationScheduleError），僅 str 才做
    # 集合Membership 檢查。
    if status is not None and (
        not isinstance(status, str) or status not in _ALLOWED_STATUSES
    ):
        raise _fail("INVALID_STATUS", f"status must be one of {sorted(_ALLOWED_STATUSES)}")
    query = select(GenerationSchedule).where(GenerationSchedule.project_id == project_id)
    if status is not None:
        query = query.where(GenerationSchedule.status == status)
    rows = (await db.execute(query.order_by(GenerationSchedule.created_at))).scalars().all()
    schedules = [_serialize(row) for row in rows]
    return {"project_id": project_id, "status": status, "schedules": schedules, "count": len(schedules)}
