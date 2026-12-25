"""FP3-E：排程派發閘門契約（只判斷、不派發；不呼叫任何生成執行器）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_confirmation_card  # noqa: F401
import app.models_generation_schedule  # noqa: F401
from app.database import Base
from app.models import Shot
from app.models_confirmation_card import ConfirmationCard
from app.models_generation_schedule import GenerationSchedule
from app.services import confirmation_card as cc
from app.services import generation_schedule as gs
from app.services.schedule_dispatch_gate import (
    DispatchDecision,
    ShotDurationMissingError,
    evaluate_dispatch,
)

T0 = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
SCHEDULE = {
    "shot_ids": [1, 2, 3],
    "plan_ref": "plan-9",
    "shots": [{"duration": 100}, {"duration": 90}, {"duration": 1}],  # 191 >= 181
}
GOOD_LENGTHS = {1: 100.0, 2: 90.0, 3: 1.0}


@pytest.fixture()
async def db_factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'fp3e.db').as_posix()}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync: Base.metadata.create_all(
                sync,
                tables=[ConfirmationCard.__table__, GenerationSchedule.__table__, Shot.__table__],
            )
        )
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield Session
    await engine.dispose()


async def _make_consumed_schedule(Session, schedule=None, expires_in_sec=900):
    """經真實 FP3-A/ FP3-C1 流程建立 consumed 卡＋pending 排程，回 schedule_id。"""
    schedule = dict(schedule or SCHEDULE)
    async with Session() as db:
        card = await cc.request_card(db, project_id=101, operation="generation_schedule",
                                     payload=schedule, expires_in_sec=expires_in_sec, now=T0)
    async with Session() as db:
        approved = await cc.approve_card(db, project_id=101, card_id=card["card_id"],
                                         approver_id="human-1", approver_role="human",
                                         now=T0 + timedelta(seconds=1))
    async with Session() as db:
        result = await gs.create_schedule(
            db, project_id=101, schedule=schedule,
            approval_token=approved["approval_token"], confirm=True,
            allow_generate=True, now=T0 + timedelta(seconds=2))
    return result["schedule_id"]


def _provider(lengths):
    async def provider(db, project_id, shot_ids):
        return {sid: lengths[sid] for sid in shot_ids if sid in lengths}
    return provider


async def _eval(Session, schedule_id, **over):
    kwargs = {"allow_generate": True, "now": T0 + timedelta(seconds=3),
              "shot_lengths_provider": _provider(GOOD_LENGTHS)}
    kwargs.update(over)
    async with Session() as db:
        return await evaluate_dispatch(db, 101, schedule_id, **kwargs)


# ============================ 通過與唯讀 ============================

async def test_happy_path_allowed_and_db_unchanged(db_factory):
    sid = await _make_consumed_schedule(db_factory)
    decision = await _eval(db_factory, sid)
    assert isinstance(decision, DispatchDecision)
    assert decision.allowed is True and decision.reason == "OK"
    assert decision.action_required == "none"
    async with db_factory() as db:  # 閘門絕不寫庫
        row = (await db.execute(select(GenerationSchedule).where(GenerationSchedule.id == sid))).scalar_one()
        assert row.status == "pending" and row.budget_verified is False
        card = (await db.execute(select(ConfirmationCard).where(
            ConfirmationCard.payload_hash == row.payload_hash))).scalar_one()
        assert card.status == "consumed"


async def test_sync_provider_supported(db_factory):
    sid = await _make_consumed_schedule(db_factory)
    async with db_factory() as db:
        decision = await evaluate_dispatch(
            db, 101, sid, allow_generate=True, now=T0 + timedelta(seconds=3),
            shot_lengths_provider=lambda _db, _pid, ids: dict(GOOD_LENGTHS))
    assert decision.allowed is True


# ============================ 規則 1：allow_generate ============================

@pytest.mark.parametrize("bad", [None, False, 1, "true", "True", 0])
async def test_allow_generate_strict_true_only(db_factory, bad):
    sid = await _make_consumed_schedule(db_factory)
    decision = await _eval(db_factory, sid, allow_generate=bad)
    assert decision.allowed is False and decision.reason == "GENERATE_SCOPE_REQUIRED"


# ============================ 規則 2：專案綁定 ============================

async def test_cross_project_and_unknown_same_shape(db_factory):
    sid = await _make_consumed_schedule(db_factory)
    async with db_factory() as db:
        cross = await evaluate_dispatch(db, 202, sid, allow_generate=True,
                                        shot_lengths_provider=_provider(GOOD_LENGTHS))
    async with db_factory() as db:
        unknown = await evaluate_dispatch(db, 101, "no-such-id", allow_generate=True,
                                          shot_lengths_provider=_provider(GOOD_LENGTHS))
    assert cross.reason == unknown.reason == "SCHEDULE_NOT_FOUND"
    assert cross.allowed is False and unknown.allowed is False


async def test_bad_project_id_or_schedule_id_not_found(db_factory):
    for pid, sid in [(True, "x"), (0, "x"), (101, 123), (101, "")]:
        async with db_factory() as db:
            d = await evaluate_dispatch(db, pid, sid, allow_generate=True)
        assert d.reason == "SCHEDULE_NOT_FOUND"


class _FakeResult:
    def __init__(self, row=None, rows=None):
        self._row, self._rows = row, rows
    def scalar_one_or_none(self):
        return self._row
    def scalars(self):
        class _S:
            def all(_self):
                return self._rows or []
        return _S()


class _FakeDb:
    """只回第一查詢（排程列）與第二查詢（卡列表）的最小假 session。"""
    def __init__(self, row, cards=()):
        self._row, self._cards = row, list(cards)
    async def execute(self, query):
        if "generation_schedules" in str(query):
            return _FakeResult(row=self._row)
        return _FakeResult(rows=self._cards)


async def test_status_not_pending_rejected():
    fake_row = SimpleNamespace(id="s1", project_id=101, status="dispatched",
                               payload_hash="0" * 64, schedule=dict(SCHEDULE))
    d = await evaluate_dispatch(_FakeDb(fake_row), 101, "s1", allow_generate=True)
    assert d.allowed is False and d.reason == "SCHEDULE_NOT_PENDING"


# ============================ 規則 4：確認卡綁定 ============================

async def test_card_not_consumed_rejected(db_factory):
    schedule = dict(SCHEDULE)
    async with db_factory() as db:  # 只核准、未 consume 的卡
        card = await cc.request_card(db, project_id=101, operation="generation_schedule",
                                     payload=schedule, expires_in_sec=900, now=T0)
    async with db_factory() as db:
        await cc.approve_card(db, project_id=101, card_id=card["card_id"],
                              approver_id="h", approver_role="human",
                              now=T0 + timedelta(seconds=1))
    async with db_factory() as db:  # 偽造 pending 排程列綁同一 payload_hash
        db.add(GenerationSchedule(
            project_id=101, schedule=schedule, payload_hash=card["payload_hash"],
            approval_token_hash="f" * 64, status="pending", budget_verified=False,
            card_id=card["card_id"]))
        await db.commit()
        row = (await db.execute(select(GenerationSchedule))).scalar_one()
    decision = await _eval(db_factory, row.id)
    assert decision.allowed is False and decision.reason == "CONFIRMATION_CARD_NOT_CONSUMED"


async def test_expired_card_rejected_at_boundary(db_factory):
    sid = await _make_consumed_schedule(db_factory, expires_in_sec=60)
    decision = await _eval(db_factory, sid, now=T0 + timedelta(seconds=60))
    assert decision.allowed is False and decision.reason == "CONFIRMATION_CARD_EXPIRED"
    decision2 = await _eval(db_factory, sid, now=T0 + timedelta(seconds=59))
    assert decision2.allowed is True


async def test_aware_plus08_now_accepted(db_factory):
    sid = await _make_consumed_schedule(db_factory, expires_in_sec=60)
    plus8 = datetime(2026, 12, 25, 20, 0, 30, tzinfo=timezone(timedelta(hours=8)))  # = T0+30 UTC
    async with db_factory() as db:
        d = await evaluate_dispatch(db, 101, sid, allow_generate=True, now=plus8,
                                    shot_lengths_provider=_provider(GOOD_LENGTHS))
    assert d.allowed is True


# ============================ P2-1：重複 shot_ids 膨脹門檻 ============================

async def test_duplicate_shot_ids_rejected_before_provider(db_factory):
    # shot_ids=[1]*19 以同一鏡頭重複計 19 次會灌爆 181 秒門檻，必須先拒。
    dup = {"shot_ids": [1] * 19, "plan_ref": "p",
           "shots": [{"duration": 100}] * 19}
    sid = await _make_consumed_schedule(db_factory, schedule=dup)
    calls: list[list[int]] = []

    async def recording_provider(db, project_id, shot_ids):
        calls.append(list(shot_ids))
        return {1: 100.0}

    async with db_factory() as db:
        d = await evaluate_dispatch(db, 101, sid, allow_generate=True,
                                    now=T0 + timedelta(seconds=3),
                                    shot_lengths_provider=recording_provider)
    assert d.allowed is False and d.reason == "SCHEDULE_INVALID"
    assert calls == []  # 重複檢查在查鏡長之前


async def test_partial_duplicate_shot_ids_rejected(db_factory):
    dup = {"shot_ids": [1, 1, 2], "plan_ref": "p",
           "shots": [{"duration": 100}, {"duration": 100}, {"duration": 90}]}
    sid = await _make_consumed_schedule(db_factory, schedule=dup)
    decision = await _eval(db_factory, sid)
    assert decision.allowed is False and decision.reason == "SCHEDULE_INVALID"


# ============================ P2-2：card_id 1:1（新卡不得復活舊排程） ============================

async def test_expired_schedule_not_revived_by_new_card_same_payload(db_factory):
    sid = await _make_consumed_schedule(db_factory, expires_in_sec=60)
    # 舊卡已過期；另發一張同 payload 新卡並 consume（新卡仍有效）。
    async with db_factory() as db:
        card2 = await cc.request_card(db, project_id=101, operation="generation_schedule",
                                      payload=dict(SCHEDULE), expires_in_sec=900,
                                      now=T0 + timedelta(seconds=120))
    async with db_factory() as db:
        approved2 = await cc.approve_card(db, project_id=101, card_id=card2["card_id"],
                                          approver_id="h", approver_role="human",
                                          now=T0 + timedelta(seconds=121))
    async with db_factory() as db:
        await cc.consume_approval(db, project_id=101, token=approved2["approval_token"],
                                  payload=dict(SCHEDULE), now=T0 + timedelta(seconds=122))
    decision = await _eval(db_factory, sid, now=T0 + timedelta(seconds=123))
    assert decision.allowed is False and decision.reason == "CONFIRMATION_CARD_EXPIRED"


# ============================ P3：now 型別 / duration None ============================

async def test_non_datetime_now_rejected(db_factory):
    sid = await _make_consumed_schedule(db_factory)
    async with db_factory() as db:
        d = await evaluate_dispatch(db, 101, sid, allow_generate=True, now="2026-12-25",
                                    shot_lengths_provider=_provider(GOOD_LENGTHS))
    assert d.allowed is False and d.reason == "INVALID_NOW"


async def test_shot_duration_missing_maps_to_decision(db_factory):
    # shots.duration 為 DB NOT NULL，None 無法經真表觸發；以 provider 拋
    # ShotDurationMissingError 驗閘門對應為 SHOT_DURATION_MISSING（不洩例外）。
    sid = await _make_consumed_schedule(db_factory)

    async def _none_provider(db, project_id, shot_ids):
        raise ShotDurationMissingError("shot 1 has duration None")

    async with db_factory() as db:
        d = await evaluate_dispatch(db, 101, sid, allow_generate=True,
                                    now=T0 + timedelta(seconds=3),
                                    shot_lengths_provider=_none_provider)
    assert d.allowed is False and d.reason == "SHOT_DURATION_MISSING"


# ============================ 規則 5：預算重驗（DB 為準） ============================

async def test_missing_shot_id_rejected(db_factory):
    sid = await _make_consumed_schedule(db_factory)
    decision = await _eval(db_factory, sid, shot_lengths_provider=_provider({1: 100.0}))
    assert decision.allowed is False and decision.reason == "SHOT_NOT_FOUND"


async def test_db_total_below_181_rejected(db_factory):
    sid = await _make_consumed_schedule(db_factory)
    decision = await _eval(db_factory, sid,
                           shot_lengths_provider=_provider({1: 50.0, 2: 50.0, 3: 50.0}))
    assert decision.allowed is False and decision.reason == "SCHEDULE_BUDGET_INSUFFICIENT"


async def test_self_reported_mismatch_db_wins(db_factory):
    sid = await _make_consumed_schedule(db_factory)
    decision = await _eval(db_factory, sid,
                           shot_lengths_provider=_provider({1: 100.0, 2: 90.0, 3: 2.0}))
    assert decision.allowed is False and decision.reason == "SCHEDULE_BUDGET_MISMATCH"


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), 0.0, -5.0, True, "100"])
async def test_nonfinite_or_bad_duration_rejected(db_factory, bad_value):
    sid = await _make_consumed_schedule(db_factory)
    decision = await _eval(db_factory, sid,
                           shot_lengths_provider=_provider({1: bad_value, 2: 90.0, 3: 1.0}))
    assert decision.allowed is False and decision.reason == "SHOT_LENGTH_INVALID"


async def test_provider_exception_and_non_mapping_fail_closed(db_factory):
    sid = await _make_consumed_schedule(db_factory)

    async def boom(db, pid, ids):
        raise RuntimeError("db down")

    async with db_factory() as db:
        d1 = await evaluate_dispatch(db, 101, sid, allow_generate=True,
                                     now=T0 + timedelta(seconds=3),
                                     shot_lengths_provider=boom)
    assert d1.reason == "SHOT_LOOKUP_FAILED"
    async with db_factory() as db:
        d2 = await evaluate_dispatch(db, 101, sid, allow_generate=True,
                                     now=T0 + timedelta(seconds=3),
                                     shot_lengths_provider=lambda *a: [1, 2, 3])
    assert d2.reason == "SHOT_LOOKUP_FAILED"


async def test_default_provider_queries_shot_table(db_factory):
    async with db_factory() as db:
        db.add_all([
            Shot(id=1, project_id=101, shot_no=1, duration=100.0),
            Shot(id=2, project_id=101, shot_no=2, duration=90.0),
            Shot(id=3, project_id=202, shot_no=1, duration=1.0),  # 他專案
        ])
        await db.commit()
    schedule = {"shot_ids": [1, 2], "plan_ref": "p",
                "shots": [{"duration": 100}, {"duration": 90}]}
    sid = await _make_consumed_schedule(db_factory, schedule=schedule)
    async with db_factory() as db:  # 無注入 provider，走預設 Shot 查詢
        d = await evaluate_dispatch(db, 101, sid, allow_generate=True, now=T0 + timedelta(seconds=3))
    assert d.allowed is True
    # shot_ids 含他專案 Shot(3) → 預設 provider 不回 → SHOT_NOT_FOUND
    sched2 = {"shot_ids": [1, 2, 3], "plan_ref": "p",
              "shots": [{"duration": 100}, {"duration": 90}, {"duration": 1}]}
    sid2 = await _make_consumed_schedule(db_factory, schedule=sched2)
    async with db_factory() as db:
        d2 = await evaluate_dispatch(db, 101, sid2, allow_generate=True, now=T0 + timedelta(seconds=3))
    assert d2.reason == "SHOT_NOT_FOUND"


# ============================ 模組邊界 ============================

def test_module_never_imports_dispatch_or_comfyui():
    src = (Path(__file__).resolve().parents[1] / "app" / "services" / "schedule_dispatch_gate.py")
    text = src.read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith(("import ", "from ")):
            assert "dispatch" not in line.lower() and "comfy" not in line.lower(), line
    assert "production_dispatch" not in text
