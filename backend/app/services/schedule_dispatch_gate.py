"""FP3-E：生成排程派發閘門——只判斷「能否派發」，絕不派發。

本模組是純 CPU 契約：只做唯讀查詢與判斷，不寫庫、不改 status、不 import
任何生成執行器模組（真派發屬後續 GATED 步驟，GATED NOT RUN）。

規則全部 fail-closed（任一不過即拒）：
1. ``allow_generate`` 必須嚴格 ``True``（``require_generate_scope`` 語意）。
2. 排程列必須屬於本次 ``project_id``；跨專案/未知一律同形 ``SCHEDULE_NOT_FOUND``。
3. 排程 ``status`` 必須為 ``pending``。
4. 必須查得到與排程 ``card_id`` 綁定的確認卡（精確查 ``ConfirmationCard.id ==
   row.card_id`` 且同專案），且卡狀態為 ``consumed``（token 已一次性消費）
   並未過期（到期點即過期，``>=``）。不以 ``(project_id, payload_hash)``
   撈卡：過期舊排程借用同 payload 新卡不得復活。
5. 預算重驗（DB 為準）：``shot_ids`` 不得重複（``len(set(shot_ids)) != len(shot_ids)``
   → ``SCHEDULE_INVALID``，且在計算鏡長之前）；``shot_ids`` 必須全部查得到且
   屬於該專案；實際鏡長總和以 ``preprod_budget`` 邏輯（fsum、NaN/inf/<=0 fail-closed）
   重算，須 >= 181 秒；與入列時自報 ``shots`` 不一致時以 DB 為準並拒
   ``SCHEDULE_BUDGET_MISMATCH``。入列時 ``shots`` 為自報值（列標記
   ``budget_verified=False``），派發前必須重驗。

P3：``now`` 非 datetime 一律拒 ``INVALID_NOW``（不退回牆鐘）；
``Shot.duration`` 為 None 時回明確 ``SHOT_DURATION_MISSING``。
TOCTOU：本閘門純 SELECT 不持鎖；呼叫端須在同一 DB 交易內先以條件
``UPDATE generation_schedules SET status='dispatched', budget_verified=True
WHERE id=:sid AND project_id=:pid AND status='pending'`` 原子搶占並重跑
閘門，避免雙派發或過期/改鏡長競態。

鏡頭長度來源：預設 provider 查 ``app.models.Shot``（``shots.duration``，
秒；``project_id`` 為外鍵，僅回屬於該專案的列）。呼叫端可注入
``shot_lengths_provider`` callable 覆寫（契約：接收
``(db, project_id, shot_ids)``，回傳 ``{shot_id: duration_sec}``，僅含
屬於該專案且存在的鏡頭；可為同步或 async）。找不到 DB 鏡頭長度來源時
fail-closed。真 provider 接線（Shot vs DramaEpisodeFragment 的最終選定）
屬整合步驟 backlog。
"""
from __future__ import annotations

import inspect
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_confirmation_card import (
    OPERATION_GENERATION_SCHEDULE,
    STATUS_CONSUMED,
    ConfirmationCard,
)
from app.models_generation_schedule import STATUS_PENDING, GenerationSchedule
from app.services.preprod_budget import (
    MIN_TOTAL_SHOT_LENGTH_SEC,
    PreprodBudgetError,
    total_shot_length_sec,
)

#: shot_lengths_provider 契約：(db, project_id, shot_ids) -> {shot_id: duration_sec}
ShotLengthsProvider = Any


class ShotDurationMissingError(Exception):
    """預設 provider 查到的某張屬本專案的 Shot 其 duration 為 None（P3）。"""


@dataclass(frozen=True)
class DispatchDecision:
    """派發閘門判斷結果（只讀，不影響任何狀態）。"""

    allowed: bool
    reason: str
    detail: str
    action_required: str  # allowed 時為 "none"；拒絕時為人工動作描述


def _deny(reason: str, detail: str, action: str) -> DispatchDecision:
    return DispatchDecision(allowed=False, reason=reason, detail=detail, action_required=action)


def _resolve_now(now: datetime | None) -> datetime:
    """正規化為 UTC aware datetime（同 confirmation_card / generation_schedule）。

    帶時區的 ``now`` 一律 ``.astimezone(timezone.utc)``；naive datetime 語意
    明確定義為「已是 UTC」。不信任呼叫端傳入的 ``now`` 以外時間來源。
    """
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime):
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


async def _default_shot_lengths(
    db: AsyncSession, project_id: int, shot_ids: list[int]
) -> dict[int, float]:
    """預設 provider：查 ``Shot`` 表，只回屬於該專案的鏡頭長度（秒）。"""
    from app.models import Shot

    rows = (
        await db.execute(select(Shot).where(Shot.id.in_(shot_ids)))
    ).scalars().all()
    result: dict[int, float] = {}
    for row in rows:
        if int(row.project_id) != project_id:
            continue
        if row.duration is None:
            # P3：Shot.duration None 一律明確 SHOT_DURATION_MISSING，不得被吞成 None。
            raise ShotDurationMissingError(f"shot {row.id} has duration None")
        result[int(row.id)] = float(row.duration)
    return result


async def _resolve_shot_lengths(
    db: AsyncSession,
    project_id: int,
    shot_ids: list[int],
    provider: ShotLengthsProvider | None,
) -> dict[int, float] | None:
    """呼叫 provider（可同步/異步）；任何例外一律回 None（fail-closed）。"""
    try:
        if provider is None:
            return await _default_shot_lengths(db, project_id, shot_ids)
        result = provider(db, project_id, shot_ids)
        if inspect.isawaitable(result):
            result = await result
    except ShotDurationMissingError:
        raise
    except Exception:
        return None
    if not isinstance(result, Mapping):
        return None
    return dict(result)


async def evaluate_dispatch(
    db: AsyncSession,
    project_id: Any,
    schedule_id: Any,
    *,
    allow_generate: Any,
    now: datetime | None = None,
    shot_lengths_provider: ShotLengthsProvider | None = None,
) -> DispatchDecision:
    """判斷一筆 pending 排程能否派發（只讀；不寫庫、不改 status）。"""
    # P3：now 非 datetime 一律拒 INVALID_NOW（不退回牆鐘）
    if now is not None and not isinstance(now, datetime):
        return _deny(
            "INVALID_NOW",
            "now must be a datetime",
            "pass a datetime instance",
        )
    # 1. generate scope 嚴格 True
    if allow_generate is not True:
        return _deny(
            "GENERATE_SCOPE_REQUIRED",
            "allow_generate must be exactly True",
            "obtain an explicit generate-scope token",
        )
    # 2. 專案/排程列綁定（跨專案與未知同形，不洩他專案資訊）
    if not _is_int(project_id) or project_id <= 0 or not isinstance(schedule_id, str) or not schedule_id:
        return _deny("SCHEDULE_NOT_FOUND", "schedule not found", "re-issue the schedule")
    row = (
        await db.execute(
            select(GenerationSchedule).where(
                GenerationSchedule.id == schedule_id,
                GenerationSchedule.project_id == project_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return _deny("SCHEDULE_NOT_FOUND", "schedule not found", "re-issue the schedule")
    # 3. 狀態必須 pending
    if row.status != STATUS_PENDING:
        return _deny(
            "SCHEDULE_NOT_PENDING",
            f"schedule status is {row.status!r}, not pending",
            "re-issue a new schedule",
        )
    # 4. 確認卡綁定：精確查 ConfirmationCard.id == row.card_id（P2-2：
    # 不再以 (project_id, payload_hash) 撈卡；一卡一排程）
    now = _resolve_now(now)
    card_id = getattr(row, "card_id", None)
    if not isinstance(card_id, str) or not card_id:
        return _deny(
            "CONFIRMATION_CARD_NOT_CONSUMED",
            "schedule has no bound confirmation card id",
            "re-issue a schedule after consume_approval bound the card",
        )
    card = (
        await db.execute(
            select(ConfirmationCard).where(
                ConfirmationCard.id == card_id,
                ConfirmationCard.project_id == project_id,
                ConfirmationCard.operation == OPERATION_GENERATION_SCHEDULE,
            )
        )
    ).scalar_one_or_none()
    if card is None or card.status != STATUS_CONSUMED:
        return _deny(
            "CONFIRMATION_CARD_NOT_CONSUMED",
            "no consumed confirmation card bound to this schedule",
            "obtain human approval and consume the approval token",
        )
    if now >= _as_utc(card.card_expires_at) or (
        card.token_expires_at is not None and now >= _as_utc(card.token_expires_at)
    ):
        return _deny(
            "CONFIRMATION_CARD_EXPIRED",
            "bound confirmation card has expired",
            "request a new confirmation card and human approval",
        )
    # 5. 預算重驗（DB 為準）
    schedule = row.schedule if isinstance(row.schedule, dict) else {}
    shot_ids = schedule.get("shot_ids")
    if (
        not isinstance(shot_ids, list) or not shot_ids
        or any(not _is_int(s) or s <= 0 for s in shot_ids)
    ):
        return _deny(
            "SCHEDULE_INVALID",
            "schedule.shot_ids must be a non-empty list of positive ints",
            "re-issue the schedule",
        )
    if len(set(shot_ids)) != len(shot_ids):
        return _deny(
            "SCHEDULE_INVALID",
            "schedule.shot_ids must be unique (duplicates inflate the budget)",
            "re-issue the schedule with unique shot_ids",
        )
    try:
        lengths = await _resolve_shot_lengths(db, project_id, shot_ids, shot_lengths_provider)
    except ShotDurationMissingError:
        return _deny(
            "SHOT_DURATION_MISSING",
            "a shot in this project has no duration",
            "fix shot duration data",
        )
    if lengths is None:
        return _deny(
            "SHOT_LOOKUP_FAILED",
            "shot length lookup failed",
            "verify shot data source availability",
        )
    missing = [s for s in shot_ids if s not in lengths]
    if missing:
        return _deny(
            "SHOT_NOT_FOUND",
            f"shot(s) {missing} not found in this project",
            "correct shot_ids to shots belonging to this project",
        )
    try:
        db_total = total_shot_length_sec(
            [{"duration_sec": lengths[s]} for s in shot_ids]
        )
    except (PreprodBudgetError, OverflowError, TypeError, ValueError):
        return _deny(
            "SHOT_LENGTH_INVALID",
            "DB shot durations must be finite numbers > 0",
            "fix shot duration data",
        )
    if db_total < MIN_TOTAL_SHOT_LENGTH_SEC:
        return _deny(
            "SCHEDULE_BUDGET_INSUFFICIENT",
            f"DB total shot length {round(db_total, 2)}s < {MIN_TOTAL_SHOT_LENGTH_SEC}s",
            "add shots so the DB-verified total reaches the threshold",
        )
    self_reported = schedule.get("shots")
    if not isinstance(self_reported, list) or not self_reported:
        return _deny(
            "SCHEDULE_BUDGET_MISMATCH",
            "schedule has no self-reported shots to reconcile against DB",
            "re-issue the schedule with shots",
        )
    try:
        self_total = total_shot_length_sec(self_reported)
    except (PreprodBudgetError, OverflowError, TypeError, ValueError):
        return _deny(
            "SCHEDULE_BUDGET_MISMATCH",
            "self-reported shots are not computable",
            "re-issue the schedule with valid shots",
        )
    if self_total != db_total:
        return _deny(
            "SCHEDULE_BUDGET_MISMATCH",
            f"self-reported total {self_total}s != DB total {db_total}s (DB wins)",
            "re-issue the schedule so self-reported shots match DB durations",
        )
    return DispatchDecision(
        allowed=True,
        reason="OK",
        detail=f"DB total shot length {db_total}s >= {MIN_TOTAL_SHOT_LENGTH_SEC}s; "
        "card consumed and unexpired; schedule pending",
        action_required="none",
    )
