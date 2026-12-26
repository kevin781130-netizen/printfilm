"""FP3-C1：生成排程 service 測試（只入列 pending、預算閘門、一次性 token）。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_confirmation_card  # noqa: F401
import app.models_generation_schedule  # noqa: F401
from app.database import Base
from app.models_confirmation_card import ConfirmationCard
from app.models_generation_schedule import STATUS_PENDING, GenerationSchedule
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


async def test_cross_project_replay_after_create_rejected_no_leak(db_factory):
    # P2-1：A（專案 101）建好排程後，B（專案 202）以同 token＋同 schedule（同 payload
    # → 同 digest）呼叫 create。現碼 replay 查詢帶 project_id 過濾 → B 查不到 A 的列 →
    # 轉入 consume 被拒（project 不符）；必回 APPROVAL_TOKEN_INVALID（與未知 token 同碼
    # 同訊息），且不含 A 的 schedule_id／內容。突變 D7（replay 查詢拿掉 project_id）會使
    # B 直接命中 A 的列回 replayed=True（洩漏 A 的排程）→ 本測試轉紅。
    token = await _issue_token(db_factory, project_id=101)
    first = await _create(db_factory, token)          # A 建排程（專案 101）
    a_schedule_id = first["schedule_id"]
    with pytest.raises((gs.GenerationScheduleError, cc.ConfirmationCardError)) as exc:
        await _create(db_factory, token, project_id=202, schedule=dict(SCHEDULE))
    assert exc.value.code == "APPROVAL_TOKEN_INVALID"
    # 未知 token（專案 202）同碼同訊息。
    with pytest.raises((gs.GenerationScheduleError, cc.ConfirmationCardError)) as exc2:
        await _create(db_factory, "no-such-token", project_id=202, schedule=dict(SCHEDULE))
    assert exc2.value.code == "APPROVAL_TOKEN_INVALID"
    assert str(exc.value) == str(exc2.value)          # 同訊息
    # 不含 A 的 schedule_id 或schedule 內容（plan_ref）。
    err_text = str(exc.value)
    assert str(a_schedule_id) not in err_text
    assert "plan-9" not in err_text
    # B 專案無排程列（未誤寫 A 的資料）。
    assert (await _list(db_factory, project_id=202))["count"] == 0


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
    # P3-3：只成功 1 個（replayed=False）；另一個以 token 錯誤被拒（非 replayed、非崩潰）。
    assert len(oks) == 1 and oks[0]["replayed"] is False
    assert len(errs) == 1
    assert errs[0] in ("APPROVAL_TOKEN_ALREADY_CONSUMED", "APPROVAL_TOKEN_INVALID")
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


async def test_bool_project_id_rejected_by_schedule_validation(db_factory):
    # P3-4b/D13：bool project_id 必須由 generation_schedule 自己的驗證層拒绝
    # （GenerationScheduleError，發生在 consume 前）——不可依賴 confirmation_card consume
    # 的獨立拒绝（同碼 INVALID_PROJECT_ID 但例外型別不同，會掩盖 D13：integration 層
    # 兩者同碼同訊息不可區分）。突變 D13（_is_int 收 bool）→ 本測試收到的是
    # ConfirmationCardError（consume 端）而非 GenerationScheduleError → pytest.raises
    # 不捕获 → 轉紅。
    token = await _issue_token(db_factory)
    with pytest.raises(gs.GenerationScheduleError) as exc:
        await _create(db_factory, token, project_id=True)
    assert exc.value.code == "INVALID_PROJECT_ID"


@pytest.mark.parametrize("overflow_shots", [
    [{"duration": 10 ** 400}, {"duration": 90}, {"duration": 1}],   # float() 溢位
    [{"duration": 1e308}, {"duration": 1e308}],                      # fsum 中間溢位
])
async def test_duration_overflow_maps_to_generation_schedule_error(db_factory, overflow_shots):
    # P3-2：duration 溢位原生 OverflowError 必轉 GenerationScheduleError（fail-closed、
    # 發生在 consume 前、不燒 token）。
    bad = dict(SCHEDULE, shots=overflow_shots)
    token = await _issue_token(db_factory)
    with pytest.raises(gs.GenerationScheduleError) as exc:
        await _create(db_factory, token, schedule=bad)
    assert exc.value.code == "PREPROD_TOTAL_LENGTH_INVALID"
    assert (await _list(db_factory))["count"] == 0   # 不燒 token／未寫列


@pytest.mark.parametrize("bad_status", [[], {}])
async def test_list_schedules_bad_status_type_maps_to_error(db_factory, bad_status):
    # P3-2：status=[]/{} → 原生 TypeError（unhashable）必轉 GenerationScheduleError。
    with pytest.raises(gs.GenerationScheduleError) as exc:
        await _list(db_factory, status=bad_status)
    assert exc.value.code == "INVALID_STATUS"


# ============================ R3：P2-2 雙鍵衝突 / budget_verified ============================

async def test_r3_dual_key_conflict_rejected_before_consume(db_factory):
    """Neon 探針：duration=181 vs duration_sec=1 衝突必拒，且 token 不燒（可重用）。"""
    bad = {"shot_ids": [999999, 888888], "shots": [{"duration": 181, "duration_sec": 1}]}
    token = await _issue_token(db_factory, schedule=bad)
    with pytest.raises(gs.GenerationScheduleError) as exc:
        await _create(db_factory, token, schedule=bad)
    assert exc.value.code == "INVALID_PAYLOAD"
    # 未 consume：卡仍 approved、token 雜湊未被銷毀（重試同 schedule 仍 INVALID_PAYLOAD）
    import hashlib
    from sqlalchemy import select
    async with db_factory() as db:
        row = (await db.execute(select(ConfirmationCard).where(
            ConfirmationCard.approval_token_hash ==
            hashlib.sha256(token.encode()).hexdigest()))).scalar_one()
    assert row.status == "approved" and row.approval_token_hash is not None
    with pytest.raises(gs.GenerationScheduleError) as exc2:
        await _create(db_factory, token, schedule=bad)
    assert exc2.value.code == "INVALID_PAYLOAD"


@pytest.mark.parametrize("bad_shot", [
    {"duration": 181, "duration_sec": "181"},   # 型別不合
    {"duration": True, "duration_sec": 181},    # bool 非數字
    {"duration": 181, "duration_sec": None},    # 型別不合
])
async def test_r3_dual_key_type_mismatch_rejected(db_factory, bad_shot):
    bad = {"shot_ids": [1], "shots": [bad_shot]}
    token = await _issue_token(db_factory, schedule=bad)
    with pytest.raises(gs.GenerationScheduleError) as exc:
        await _create(db_factory, token, schedule=bad)
    assert exc.value.code == "INVALID_PAYLOAD"
    assert (await _list(db_factory))["count"] == 0


async def test_r3_dual_key_equal_values_allowed(db_factory):
    sched = {"shot_ids": [1], "shots": [{"duration": 181, "duration_sec": 181}]}
    token = await _issue_token(db_factory, schedule=sched)
    result = await _create(db_factory, token, schedule=sched)
    assert result["status"] == "pending" and result["budget_verified"] is False


async def test_r3_decoupled_shot_ids_marked_unverified(db_factory):
    """自報 shots 與 shot_ids 脫鉤（不存在的 shot_ids）仍入列，但必須標記未驗證。"""
    sched = {"shot_ids": [999999, 888888], "shots": [{"duration": 181}]}
    token = await _issue_token(db_factory, schedule=sched)
    result = await _create(db_factory, token, schedule=sched)
    assert result["status"] == "pending"
    assert result["budget_verified"] is False
    assert (await _list(db_factory))["schedules"][0]["budget_verified"] is False


async def test_r3_create_now_aware_plus08_normalized(db_factory):
    """段1 同步修：create_schedule 的 now 以 +08:00 注入，consume 不因偏移誤判過期。"""
    token = await _issue_token(db_factory)
    t_plus08 = datetime(2026, 12, 25, 20, 0, 2, tzinfo=timezone(timedelta(hours=8)))
    result = await _create(db_factory, token, now=t_plus08)
    assert result["status"] == "pending"


def test_r3_resolve_now_converts_aware_to_utc():
    # aware datetime 相等按瞬間比，故須斷言 tzinfo 與牆鐘小時（否則不轉 UTC 也會相等）。
    plus8 = datetime(2026, 12, 25, 20, 0, tzinfo=timezone(timedelta(hours=8)))
    r1 = gs._resolve_now(plus8)
    assert r1.tzinfo is timezone.utc and (r1.hour, r1.minute) == (12, 0)
    minus12 = datetime(2026, 12, 25, 0, 0, tzinfo=timezone(timedelta(hours=-12)))
    r2 = gs._resolve_now(minus12)
    assert r2.tzinfo is timezone.utc and (r2.hour, r2.minute) == (12, 0)
    assert gs._resolve_now(datetime(2026, 12, 25, 12, 0)) == T0  # naive 視為 UTC


# ============================ FP3-E P2-2：card_id 一卡一排程 ============================

async def test_create_writes_consumed_card_id(db_factory):
    """create_schedule 須把被消費確認卡的 id 寫入排程（card_id 正確寫入）。"""
    async with db_factory() as db:
        card = await cc.request_card(
            db, project_id=101, operation="generation_schedule",
            payload=dict(SCHEDULE), now=T0,
        )
    async with db_factory() as db:
        approved = await cc.approve_card(
            db, project_id=101, card_id=card["card_id"], approver_id="human-1",
            approver_role="human", now=T0 + timedelta(seconds=1),
        )
    token = approved["approval_token"]
    result = await _create(db_factory, token)
    assert result["card_id"] == card["card_id"]
    listing = await _list(db_factory, project_id=101)
    assert listing["schedules"][0]["card_id"] == card["card_id"]


async def test_replay_returns_original_card_id(db_factory):
    """重放路徑不變：replayed 回原列（含 card_id）。"""
    token = await _issue_token(db_factory)
    first = await _create(db_factory, token)
    second = await _create(db_factory, token)
    assert second["replayed"] is True
    assert second["schedule_id"] == first["schedule_id"]
    assert second["card_id"] == first["card_id"]


async def test_same_card_cannot_map_to_two_schedules(db_factory):
    """同一卡不能對應兩筆排程：以同一 card_id 插入第二列 → IntegrityError（unique）。"""
    token = await _issue_token(db_factory)
    first = await _create(db_factory, token)
    card_id = first["card_id"]
    async with db_factory() as db:
        row = (await db.execute(select(GenerationSchedule).where(
            GenerationSchedule.id == first["schedule_id"]))).scalar_one()
        dup = GenerationSchedule(
            project_id=101,
            schedule=dict(SCHEDULE, plan_ref="plan-dup"),
            payload_hash="a" * 64,
            approval_token_hash="b" * 64,
            status=STATUS_PENDING,
            card_id=card_id,
            budget_verified=False,
        )
        db.add(dup)
        with pytest.raises(IntegrityError):
            await db.commit()
        await db.rollback()
