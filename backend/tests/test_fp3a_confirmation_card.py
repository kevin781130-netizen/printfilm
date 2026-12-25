"""FP3-A：確認卡 service 測試（DB 持久化、一次性 token、fail-closed）。

使用 aiosqlite 檔案庫＋僅 ConfirmationCard 表；時間以 now 注入，不靠牆鐘。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_confirmation_card  # noqa: F401
from app.database import Base
from app.models_confirmation_card import ConfirmationCard
from app.services import confirmation_card as cc

T0 = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
PAYLOAD = {"shot_ids": [1, 2], "plan_ref": "plan-9", "duration_sec": 181}


@pytest.fixture()
async def db_factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'fp3a.db').as_posix()}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        # 只建本切片表（Base.metadata 含其他模型 FK，整庫 create_all 會缺 teams 等表）
        await conn.run_sync(
            lambda sync: Base.metadata.create_all(sync, tables=[ConfirmationCard.__table__])
        )
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield Session
    await engine.dispose()


async def _new_session(Session):
    return Session()


async def _request(Session, **over):
    kwargs = {"project_id": 101, "operation": "generation_schedule",
              "payload": dict(PAYLOAD), "now": T0}
    kwargs.update(over)
    async with Session() as db:
        return await cc.request_card(db, **kwargs)


async def _approve(Session, card_id, **over):
    async with Session() as db:
        return await cc.approve_card(
            db, project_id=101, card_id=card_id, approver_id="human-1",
            approver_role="human", now=T0 + timedelta(seconds=1), **over)


async def _consume(Session, token, **over):
    kwargs = {"project_id": 101, "token": token, "payload": dict(PAYLOAD),
              "now": T0 + timedelta(seconds=2)}
    kwargs.update(over)
    async with Session() as db:
        return await cc.consume_approval(db, **kwargs)


def _canonical_hash(payload):
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


# ============================ request ============================

async def test_request_creates_pending_card_bound_to_payload_hash(db_factory):
    card = await _request(db_factory, expires_in_sec=900)
    assert card["status"] == "pending"
    assert card["project_id"] == 101
    assert card["operation"] == "generation_schedule"
    assert card["payload_hash"] == _canonical_hash(PAYLOAD)
    assert card["expires_at"] == (T0 + timedelta(seconds=900)).isoformat()
    assert card["replayed"] is False


async def test_request_key_order_independent_hash(db_factory):
    a = await _request(db_factory, payload={"b": 1, "a": 2})
    b = await _request(db_factory, payload={"a": 2, "b": 1})
    assert a["payload_hash"] == b["payload_hash"]


@pytest.mark.parametrize("expires", [0, -1, 3601, 1.5, True, "900", None])
async def test_request_rejects_bad_expiry(db_factory, expires):
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.request_card(db, project_id=101, operation="generation_schedule",
                                  payload=dict(PAYLOAD), expires_in_sec=expires, now=T0)
        assert exc.value.code == "INVALID_EXPIRES_IN_SEC"


@pytest.mark.parametrize("project_id", [True, 1.0, "101", 0, -3, None])
async def test_request_rejects_bad_project_id(db_factory, project_id):
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.request_card(db, project_id=project_id, operation="generation_schedule",
                                  payload=dict(PAYLOAD), now=T0)
        assert exc.value.code == "INVALID_PROJECT_ID"


@pytest.mark.parametrize("payload", [
    [], "x", 1, None, {"x": float("nan")}, {"x": float("inf")},
    {1: "int-key"}, {"x": object()}, {"x": "y" * 5000},
])
async def test_request_rejects_bad_payload(db_factory, payload):
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.request_card(db, project_id=101, operation="generation_schedule",
                                  payload=payload, now=T0)
        assert exc.value.code == "INVALID_PAYLOAD"


async def test_request_rejects_unknown_operation(db_factory):
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.request_card(db, project_id=101, operation="delete_everything",
                                  payload=dict(PAYLOAD), now=T0)
        assert exc.value.code == "INVALID_OPERATION"


async def test_idempotency_key_replay_and_conflict(db_factory):
    first = await _request(db_factory, idempotency_key="k-1")
    second = await _request(db_factory, idempotency_key="k-1")
    assert second["card_id"] == first["card_id"] and second["replayed"] is True
    async with db_factory() as db:
        count = (await db.execute(select(func.count()).select_from(ConfirmationCard))).scalar_one()
        assert count == 1
    with pytest.raises(cc.ConfirmationCardError) as exc:
        await _request(db_factory, idempotency_key="k-1", payload={"shot_ids": [9]})
    assert exc.value.code == "IDEMPOTENCY_KEY_REUSED"


async def test_idempotency_key_scoped_per_project(db_factory):
    await _request(db_factory, idempotency_key="k-2")
    other = await _request(db_factory, project_id=202, idempotency_key="k-2")
    assert other["project_id"] == 202 and other["replayed"] is False


# ============================ status / IDOR ============================

async def test_status_unknown_and_cross_project_identical(db_factory):
    card = await _request(db_factory)
    async with db_factory() as db:
        unknown = await cc.get_card_status(db, project_id=101, card_id="no-such-id", now=T0)
        cross = await cc.get_card_status(db, project_id=202, card_id=card["card_id"], now=T0)
        own = await cc.get_card_status(db, project_id=101, card_id=card["card_id"], now=T0)
    assert unknown["status"] == "pending" and unknown["payload_hash"] is None
    assert cross["status"] == "pending" and cross["payload_hash"] is None
    assert cross["project_id"] == 202 and cross["card_id"] == card["card_id"]
    # 跨專案回應不得洩露本卡雜湊/過期資訊：除 project_id/card_id 外，與未知 id 同形
    assert {k: v for k, v in cross.items() if k not in ("project_id", "card_id")} == \
           {k: v for k, v in unknown.items() if k not in ("project_id", "card_id")}
    assert own["status"] == "pending" and own["payload_hash"] == card["payload_hash"]


async def test_status_expired_after_card_expiry(db_factory):
    card = await _request(db_factory, expires_in_sec=10)
    async with db_factory() as db:
        st = await cc.get_card_status(db, project_id=101, card_id=card["card_id"],
                                       now=T0 + timedelta(seconds=11))
    assert st["status"] == "expired"


# ============================ approve ============================

@pytest.mark.parametrize("role", ["bot", "agent", "BOT", "admin", "", None, True])
async def test_approve_rejects_non_human(db_factory, role):
    card = await _request(db_factory)
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.approve_card(db, project_id=101, card_id=card["card_id"],
                                  approver_id="bot-1", approver_role=role, now=T0)
        assert exc.value.code == "BOT_APPROVAL_FORBIDDEN"


async def test_approve_cross_project_and_unknown_not_found(db_factory):
    card = await _request(db_factory)
    async with db_factory() as db:
        for pid, cid in [(202, card["card_id"]), (101, "missing")]:
            with pytest.raises(cc.ConfirmationCardError) as exc:
                await cc.approve_card(db, project_id=pid, card_id=cid,
                                      approver_id="h", approver_role="human", now=T0)
            assert exc.value.code == "CARD_NOT_FOUND"


async def test_approve_issues_token_stored_as_hash_only(db_factory):
    card = await _request(db_factory)
    approved = await _approve(db_factory, card["card_id"])
    assert approved["status"] == "approved"
    assert approved["approval_token"]
    async with db_factory() as db:
        row = (await db.execute(select(ConfirmationCard).where(ConfirmationCard.id == card["card_id"]))).scalar_one()
        assert row.approval_token_hash == hashlib.sha256(approved["approval_token"].encode()).hexdigest()
        assert row.approval_token_hash != approved["approval_token"]
        assert row.approver_role == "human" and row.approver_id == "human-1"
    # 二次核准必拒
    with pytest.raises(cc.ConfirmationCardError) as exc:
        await _approve(db_factory, card["card_id"])
    assert exc.value.code == "CARD_NOT_PENDING"


@pytest.mark.parametrize("role", [
    "humanoid", "h", "ｈｕｍａｎ", "\x00", "", " Human ", "HUMAN", "human\n", "human ", " human",
])
async def test_approve_rejects_role_lookalikes_exact_match_only(db_factory, role):
    # P2-1/P3-4：角色必須精確 == "human"，近似值/大小寫/頭尾空白一律拒。
    card = await _request(db_factory)
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.approve_card(db, project_id=101, card_id=card["card_id"],
                                  approver_id="h", approver_role=role, now=T0)
        assert exc.value.code == "BOT_APPROVAL_FORBIDDEN"


async def test_request_rejects_payload_over_64kib(db_factory):
    payload = {f"k{i}": "v" * 100 for i in range(800)}  # 每字串 ≤4096，總量 >65536B
    assert len(json.dumps(payload).encode()) > 65536
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.request_card(db, project_id=101, operation="generation_schedule",
                                  payload=payload, now=T0)
        assert exc.value.code == "INVALID_PAYLOAD"


async def test_request_rejects_depth_21_nesting(db_factory):
    nested: dict = {"shot_ids": []}
    for _ in range(21):
        nested = {"level": nested}
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.request_card(db, project_id=101, operation="generation_schedule",
                                  payload=nested, now=T0)
        assert exc.value.code == "INVALID_PAYLOAD"


async def test_request_rejects_lone_surrogate_as_card_error(db_factory):
    # P3-1：孤立代理字元的 encode 例外必須轉 ConfirmationCardError，不得外洩原生例外。
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.request_card(db, project_id=101, operation="generation_schedule",
                                  payload={"x": "\ud800"}, now=T0)
        assert exc.value.code == "INVALID_PAYLOAD"


async def test_concurrent_approve_only_first_wins(db_factory):
    card = await _request(db_factory)

    async def attempt(approver_id):
        async with db_factory() as db:
            return await cc.approve_card(
                db, project_id=101, card_id=card["card_id"], approver_id=approver_id,
                approver_role="human", now=T0 + timedelta(seconds=1))

    results = await asyncio.gather(
        attempt("human-first"), attempt("human-second"), return_exceptions=True)
    oks = [r for r in results if isinstance(r, dict)]
    errs = [r for r in results if isinstance(r, cc.ConfirmationCardError)]
    assert len(oks) == 1 and len(errs) == 1, results
    assert errs[0].code == "CARD_NOT_PENDING"
    winner = oks[0]
    # 先核准者的 token 與 approver_id 不被覆蓋。
    async with db_factory() as db:
        row = (await db.execute(select(ConfirmationCard).where(
            ConfirmationCard.id == card["card_id"]))).scalar_one()
        assert row.approver_id == winner["approver_id"]
        assert row.approval_token_hash == hashlib.sha256(winner["approval_token"].encode()).hexdigest()
        assert row.status == "approved"


async def test_approve_expired_card_rejected(db_factory):
    card = await _request(db_factory, expires_in_sec=10)
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.approve_card(db, project_id=101, card_id=card["card_id"],
                                  approver_id="h", approver_role="human",
                                  now=T0 + timedelta(seconds=11))
        assert exc.value.code == "CARD_EXPIRED"


# ============================ consume ============================

async def test_consume_success_then_replay_rejected(db_factory):
    card = await _request(db_factory)
    token = (await _approve(db_factory, card["card_id"]))["approval_token"]
    result = await _consume(db_factory, token)
    assert result["status"] == "consumed" and result["card_id"] == card["card_id"]
    async with db_factory() as db:
        row = (await db.execute(select(ConfirmationCard).where(ConfirmationCard.id == card["card_id"]))).scalar_one()
        assert row.status == "consumed" and row.approval_token_hash is None
    with pytest.raises(cc.ConfirmationCardError) as exc:
        await _consume(db_factory, token)
    assert exc.value.code in ("APPROVAL_TOKEN_INVALID", "APPROVAL_TOKEN_ALREADY_CONSUMED")


async def test_consume_tampered_payload_one_field_rejected(db_factory):
    card = await _request(db_factory)
    token = (await _approve(db_factory, card["card_id"]))["approval_token"]
    tampered = dict(PAYLOAD, duration_sec=999)
    with pytest.raises(cc.ConfirmationCardError) as exc:
        await _consume(db_factory, token, payload=tampered)
    assert exc.value.code == "APPROVAL_TOKEN_INVALID"


async def test_consume_wrong_project_and_unknown_token(db_factory):
    card = await _request(db_factory)
    token = (await _approve(db_factory, card["card_id"]))["approval_token"]
    with pytest.raises(cc.ConfirmationCardError):
        await _consume(db_factory, token, project_id=202)
    with pytest.raises(cc.ConfirmationCardError):
        await _consume(db_factory, "not-a-real-token")


async def test_consume_expired_token_rejected(db_factory):
    card = await _request(db_factory, expires_in_sec=10)
    token = (await _approve(db_factory, card["card_id"]))["approval_token"]
    with pytest.raises(cc.ConfirmationCardError) as exc:
        await _consume(db_factory, token, now=T0 + timedelta(seconds=11))
    assert exc.value.code == "APPROVAL_TOKEN_EXPIRED"


async def test_consume_concurrent_only_one_succeeds(db_factory):
    card = await _request(db_factory)
    token = (await _approve(db_factory, card["card_id"]))["approval_token"]

    async def attempt():
        async with db_factory() as db:
            return await cc.consume_approval(db, project_id=101, token=token,
                                             payload=dict(PAYLOAD), now=T0 + timedelta(seconds=2))

    results = await asyncio.gather(attempt(), attempt(), return_exceptions=True)
    oks = [r for r in results if isinstance(r, dict)]
    errs = [r for r in results if isinstance(r, cc.ConfirmationCardError)]
    assert len(oks) == 1 and len(errs) == 1, results


# ============================ generate scope gate ============================

def test_require_generate_scope_explicit_true_only():
    cc.require_generate_scope(True)  # 不得拋錯
    for bad in [None, False, 1, "true", "True", []]:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            cc.require_generate_scope(bad)
        assert exc.value.code == "GENERATE_SCOPE_REQUIRED"


# ============================ R3：非 UTC aware now / 過期邊界 ============================

async def test_r3_aware_plus08_expiry_not_extended(db_factory):
    """Neon 探針：+08:00 建 60 秒卡，存 UTC 08:01；1 小時後以真實 UTC 核准必拒。"""
    t0_taipei = datetime(2026, 12, 25, 16, 0, tzinfo=timezone(timedelta(hours=8)))
    async with db_factory() as db:
        card = await cc.request_card(db, project_id=101, operation="generation_schedule",
                                     payload=dict(PAYLOAD), expires_in_sec=60, now=t0_taipei)
    assert card["expires_at"] == "2026-12-25T08:01:00+00:00"
    async with db_factory() as db:  # 30 秒內（UTC）仍可核准
        ok = await cc.approve_card(db, project_id=101, card_id=card["card_id"],
                                   approver_id="h", approver_role="human",
                                   now=datetime(2026, 12, 25, 8, 0, 30, tzinfo=timezone.utc))
    assert ok["approval_token"]
    async with db_factory() as db:  # 1 小時後必過期（舊 bug 會核准成功）
        card2 = await cc.request_card(db, project_id=101, operation="generation_schedule",
                                      payload=dict(PAYLOAD), expires_in_sec=60, now=t0_taipei)
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.approve_card(db, project_id=101, card_id=card2["card_id"],
                                  approver_id="h", approver_role="human",
                                  now=datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc))
        assert exc.value.code == "CARD_EXPIRED"


async def test_r3_aware_minus12_and_expiry_point_is_expired(db_factory):
    """-12:00 正規化為 UTC；到期時間點即過期（>= 邊界）。"""
    t0_minus12 = datetime(2026, 12, 24, 20, 0, tzinfo=timezone(timedelta(hours=-12)))
    async with db_factory() as db:
        card = await cc.request_card(db, project_id=101, operation="generation_schedule",
                                     payload=dict(PAYLOAD), expires_in_sec=60, now=t0_minus12)
    assert card["expires_at"] == "2026-12-25T08:01:00+00:00"
    async with db_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.approve_card(db, project_id=101, card_id=card["card_id"],
                                  approver_id="h", approver_role="human",
                                  now=datetime(2026, 12, 25, 8, 1, 0, tzinfo=timezone.utc))
        assert exc.value.code == "CARD_EXPIRED"
    async with db_factory() as db:
        st = await cc.get_card_status(db, project_id=101, card_id=card["card_id"],
                                      now=datetime(2026, 12, 25, 8, 1, 0, tzinfo=timezone.utc))
    assert st["status"] == "expired"


async def test_r3_token_expiry_boundary_independent(db_factory):
    """token 到期點獨立於卡到期：token_expires_at 提前到 T0+30，T0+30 consume 必拒。"""
    card = await _request(db_factory, expires_in_sec=900)
    token = (await _approve(db_factory, card["card_id"]))["approval_token"]
    async with db_factory() as db:
        row = (await db.execute(select(ConfirmationCard).where(
            ConfirmationCard.id == card["card_id"]))).scalar_one()
        row.token_expires_at = T0 + timedelta(seconds=30)
        await db.commit()
    with pytest.raises(cc.ConfirmationCardError) as exc:
        await _consume(db_factory, token, now=T0 + timedelta(seconds=30))
    assert exc.value.code == "APPROVAL_TOKEN_EXPIRED"


async def test_r3_consume_at_exact_expiry_rejected(db_factory):
    card = await _request(db_factory, expires_in_sec=60)
    token = (await _approve(db_factory, card["card_id"]))["approval_token"]
    with pytest.raises(cc.ConfirmationCardError) as exc:
        await _consume(db_factory, token, now=T0 + timedelta(seconds=60))
    assert exc.value.code == "APPROVAL_TOKEN_EXPIRED"


async def test_r3_naive_now_treated_as_utc(db_factory):
    naive = datetime(2026, 12, 25, 12, 0)  # 無 tzinfo：語意定義為已是 UTC
    async with db_factory() as db:
        card = await cc.request_card(db, project_id=101, operation="generation_schedule",
                                     payload=dict(PAYLOAD), expires_in_sec=60, now=naive)
    assert card["expires_at"] == (T0 + timedelta(seconds=60)).isoformat()
    async with db_factory() as db:
        ok = await cc.approve_card(db, project_id=101, card_id=card["card_id"],
                                   approver_id="h", approver_role="human",
                                   now=datetime(2026, 12, 25, 12, 0, 30))
    assert ok["approval_token"]
