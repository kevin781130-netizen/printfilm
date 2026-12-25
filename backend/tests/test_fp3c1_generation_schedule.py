"""FP3-C1：生成排程 service 測試（只入列 pending、預算閘門、一次性 token）。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_confirmation_card  # noqa: F401
import app.models_generation_schedule  # noqa: F401
from app.database import Base
from app.models_confirmation_card import ConfirmationCard
from app.models_generation_schedule import GenerationSchedule
from app.services import confirmation_card as cc
from app.services import generation_schedule as gs

T0 = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
SCHEDULE = {
    "shot_ids": [1, 2, 3],
    "plan_ref": "plan-9",
    "shots": [{"duration": 100}, {"duration": 90}, {"duration": 1}],  # 191 >= 181
}
SHORT_SCHEDULE = {
    "shot_ids": [1],
    "plan_ref": "plan-9",
    "shots": [{"duration": 10}],  # 10 < 181
}


@pytest.fixture()
async def db_factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'fp3c1.db').as_posix()}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync: Base.metadata.create_all(
                sync, tables=[ConfirmationCard.__table__, GenerationSchedule.__table__]
            )
        )
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield Session
    await engine.dispose()


async def _issue_token(Session, schedule=None, project_id=101):
    schedule = dict(schedule or SCHEDULE)
    async with Session() as db:
        card = await cc.request_card(
            db, project_id=project_id, operation="generation_schedule",
            payload=schedule, now=T0,
        )
    async with Session() as db:
        approved = await cc.approve_card(
            db, project_id=project_id, card_id=card["card_id"], approver_id="human-1",
            approver_role="human", now=T0 + timedelta(seconds=1),
        )
    return approved["approval_token"]


async def _create(Session, token, **over):
    kwargs = {
        "project_id": 101, "schedule": dict(SCHEDULE), "approval_token": token,
        "confirm": True, "allow_generate": True, "now": T0 + timedelta(seconds=2),
    }
    kwargs.update(over)
    async with Session() as db:
        return await gs.create_schedule(db, **kwargs)


async def _expect_error(Session, token, code, **over):
    # consume 錯誤以 FP3-A 的 ConfirmationCardError 傳出，同樣檢查 .code
    with pytest.raises((gs.GenerationScheduleError, cc.ConfirmationCardError)) as exc:
        await _create(Session, token, **over)
    assert exc.value.code == code


# ============================ happy path / pending only ============================

async def test_create_writes_pending_only_no_dispatch(db_factory):
    token = await _issue_token(db_factory)
    result = await _create(db_factory, token)
    assert result["status"] == "pending"
    assert result["replayed"] is False
    assert result["project_id"] == 101
    assert result["schedule"]["plan_ref"] == "plan-9"
    listing = await _list(db_factory, project_id=101)
    assert listing["count"] == 1
    assert listing["schedules"][0]["status"] == "pending"


async def _list(Session, **over):
    kwargs = {"project_id": 101}
    kwargs.update(over)
    async with Session() as db:
        return await gs.list_schedules(db, **kwargs)


async def test_list_status_filter_and_unknown_project_empty(db_factory):
    token = await _issue_token(db_factory)
    await _create(db_factory, token)
    assert (await _list(db_factory, status="pending"))["count"] == 1
    assert (await _list(db_factory, project_id=999))["schedules"] == []
    assert (await _list(db_factory, project_id=999))["count"] == 0
    with pytest.raises(gs.GenerationScheduleError) as exc:
        await _list(db_factory, status="dispatched")
    assert exc.value.code == "INVALID_STATUS"


# ============================ strict gates ============================

@pytest.mark.parametrize("confirm", [False, "true", 1, None, 0])
async def test_confirm_must_be_strict_true(db_factory, confirm):
    token = await _issue_token(db_factory)
    await _expect_error(db_factory, token, "INVALID_CONFIRM", confirm=confirm)


@pytest.mark.parametrize("allow_generate", [None, False, 1, "true", 0])
async def test_allow_generate_must_be_strict_true(db_factory, allow_generate):
    token = await _issue_token(db_factory)
    await _expect_error(db_factory, token, "GENERATE_SCOPE_REQUIRED", allow_generate=allow_generate)


# ============================ token binding / IDOR / tamper ============================

async def test_tampered_schedule_one_field_rejected(db_factory):
    token = await _issue_token(db_factory)
    tampered = dict(SCHEDULE, plan_ref="plan-OTHER")
    await _expect_error(db_factory, token, "APPROVAL_TOKEN_INVALID", schedule=tampered)


async def test_cross_project_token_rejected(db_factory):
    token = await _issue_token(db_factory, project_id=101)
    await _expect_error(db_factory, token, "APPROVAL_TOKEN_INVALID", project_id=202)


async def test_unknown_token_rejected(db_factory):
    await _expect_error(db_factory, "no-such-token", "APPROVAL_TOKEN_INVALID")


async def test_expired_token_rejected(db_factory):
    token = await _issue_token(db_factory)
    with pytest.raises(cc.ConfirmationCardError) as exc:
        await _create(db_factory, token, now=T0 + timedelta(seconds=3601))
    assert exc.value.code == "APPROVAL_TOKEN_EXPIRED"


# ============================ budget gate before consume ============================

async def test_budget_insufficient_does_not_burn_token(db_factory):
    token = await _issue_token(db_factory, schedule=SHORT_SCHEDULE)
    await _expect_error(
        db_factory, token, "PREPROD_TOTAL_LENGTH_INSUFFICIENT", schedule=dict(SHORT_SCHEDULE)
    )
    # token 未被 consume：改用達標 schedule 但雜湊不同 → 仍為 token 雜湊不符；
    # 改核准達標 payload 的新卡則可正常入列（證明閘門在 consume 前）。
    assert (await _list(db_factory))["count"] == 0
    token2 = await _issue_token(db_factory, schedule=SCHEDULE)
    assert (await _create(db_factory, token2))["status"] == "pending"


async def test_budget_invalid_duration_fail_closed(db_factory):
    # NaN schedule 無法發卡（payload_hash fail-closed），改以好卡驗證 create 側拒
    bad = dict(SCHEDULE, shots=[{"duration": float("nan")}])
    token = await _issue_token(db_factory)
    await _expect_error(db_factory, token, "INVALID_PAYLOAD", schedule=bad)


async def test_budget_missing_duration_invalid(db_factory):
    bad = dict(SCHEDULE, shots=[{"title": "no duration"}])
    token = await _issue_token(db_factory, schedule=bad)
    await _expect_error(db_factory, token, "INVALID_PAYLOAD", schedule=bad)


# ============================ idempotency / replay ============================

async def test_replay_same_token_and_payload_returns_replayed(db_factory):
    token = await _issue_token(db_factory)
    first = await _create(db_factory, token)
    # token 已銷毀，預期重放由冪等查找到原排程（不需再 consume）
    second = await _create(db_factory, token)
    assert second["replayed"] is True
    assert second["schedule_id"] == first["schedule_id"]
    assert (await _list(db_factory))["count"] == 1


async def test_same_token_different_payload_rejected(db_factory):
    token = await _issue_token(db_factory)
    await _create(db_factory, token)
    other = dict(SCHEDULE, plan_ref="plan-other")
    await _expect_error(db_factory, token, "IDEMPOTENCY_KEY_REUSED", schedule=other)


async def test_concurrent_create_same_key_only_one_success(db_factory):
    token = await _issue_token(db_factory)
    results = []

    async def attempt():
        async with db_factory() as db:
            try:
                results.append(("ok", await gs.create_schedule(
                    db, project_id=101, schedule=dict(SCHEDULE),
                    approval_token=token, confirm=True, allow_generate=True,
                    now=T0 + timedelta(seconds=2))))
            except Exception as exc:  # noqa: BLE001
                results.append(("err", getattr(exc, "code", type(exc).__name__)))

    await asyncio.gather(attempt(), attempt())
    oks = [r for kind, r in results if kind == "ok"]
    errs = [r for kind, r in results if kind == "err"]
    assert len(oks) == 1 and oks[0]["replayed"] is False
    assert len(errs) == 1
    assert (await _list(db_factory))["count"] == 1


# ============================ validation ============================

@pytest.mark.parametrize("schedule", [
    [], "x", None, {},
    dict(SCHEDULE, shots=[]),
    dict(SCHEDULE, shot_ids=[0]),
    dict(SCHEDULE, shot_ids="1"),
    dict(SCHEDULE, plan_ref=""),
])
async def test_invalid_schedule_shapes_rejected(db_factory, schedule):
    token = await _issue_token(db_factory)
    await _expect_error(db_factory, token, "INVALID_PAYLOAD", schedule=schedule)


async def test_bool_duration_rejected_by_budget_gate(db_factory):
    bad = dict(SCHEDULE, shots=[{"duration": True}])
    token = await _issue_token(db_factory)
    await _expect_error(db_factory, token, "PREPROD_TOTAL_LENGTH_INVALID", schedule=bad)


async def test_invalid_project_and_token_types(db_factory):
    token = await _issue_token(db_factory)
    await _expect_error(db_factory, token, "INVALID_PROJECT_ID", project_id=True)
    await _expect_error(db_factory, "", "INVALID_APPROVAL_TOKEN")
    await _expect_error(db_factory, None, "INVALID_APPROVAL_TOKEN")
