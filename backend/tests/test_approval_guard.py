"""FP180-S1 核准往返守衛：撤回／改稿／異專案／舊版／非擁有者一律拒絕，
同版重送只建一次，核准結果重啟可回讀，派單只認已核准版本。
"""
from __future__ import annotations

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.drama.approval_routes import router as approval_router
from app.database import Base, get_db
import app.models_approval  # noqa: F401
import app.models_drama  # noqa: F401
from app.deps import get_current_user
from app.models import User
from app.models_drama import DramaProject
from app.services.drama import approval_service as svc

_HASH = "bcrypt$$dummy-not-verified"


async def _setup(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 's1.db').as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with SessionLocal() as db:
        owner = User(email="s1-owner@example.com", hashed_password=_HASH, role="user")
        other = User(email="s1-other@example.com", hashed_password=_HASH, role="user")
        db.add_all([owner, other])
        await db.flush()
        proj_a = DramaProject(user_id=owner.id, title="S1 Project A")
        proj_b = DramaProject(user_id=other.id, title="S1 Project B")
        db.add_all([proj_a, proj_b])
        await db.commit()
        ids = (owner.id, other.id, proj_a.id, proj_b.id)
    state = {"user_id": ids[0]}
    users = {ids[0]: owner, ids[1]: other}

    app = FastAPI()
    app.include_router(approval_router, prefix="/api/drama")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = lambda: users[state["user_id"]]
    return engine, app, state, ids


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _request(client, proj_id, kind="shot", artifact="shot-01", version=1):
    resp = await client.post(
        f"/api/drama/projects/{proj_id}/approvals",
        json={"artifact_kind": kind, "artifact_id": artifact, "version": version},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_approval_guard_withdrawn_cannot_approve(tmp_path):
    engine, app, _state, (owner_id, _other, proj_a, _proj_b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a)
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{record['id']}/withdraw")
            assert resp.status_code == 200 and resp.json()["status"] == "withdrawn"
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{record['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "APPROVAL_NOT_PENDING"
    finally:
        await engine.dispose()


async def test_approval_guard_same_version_idempotent(tmp_path):
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            first = await _request(client, proj_a, version=3)
            second = await _request(client, proj_a, version=3)
            assert first["id"] == second["id"]
            resp = await client.get(f"/api/drama/projects/{proj_a}/approvals")
            assert resp.status_code == 200
            assert len(resp.json()["items"]) == 1
    finally:
        await engine.dispose()


async def test_approval_guard_cross_project_rejected(tmp_path):
    engine, app, state, (_o, other_id, proj_a, proj_b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a)
            state["user_id"] = other_id  # B 的擁有者拿 A 的紀錄 id 去 B 的 URL
            resp = await client.post(
                f"/api/drama/projects/{proj_b}/approvals/{record['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 404
            resp = await client.get(f"/api/drama/projects/{proj_b}/approvals/{record['id']}")
            assert resp.status_code == 404
    finally:
        await engine.dispose()


async def test_approval_guard_changed_artifact_cannot_approve(tmp_path):
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a, version=1)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{record['id']}/approve",
                json={"current_version": 2},  # 已改稿：送審版本 1，現行版本 2
            )
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "ARTIFACT_CHANGED"
    finally:
        await engine.dispose()


async def test_approval_guard_old_version_cannot_approve_after_newer_approved(tmp_path):
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            old = await _request(client, proj_a, version=1)
            new = await _request(client, proj_a, version=2)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{new['id']}/approve",
                json={"current_version": 2},
            )
            assert resp.status_code == 200
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{old['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "STALE_VERSION"
    finally:
        await engine.dispose()


async def test_approval_guard_non_owner_forbidden(tmp_path):
    engine, app, state, (_o, other_id, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a)
            state["user_id"] = other_id
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{record['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 403
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals",
                json={"artifact_kind": "shot", "artifact_id": "shot-02", "version": 1},
            )
            assert resp.status_code == 403
    finally:
        await engine.dispose()


async def test_approval_guard_reject_then_approve_fails(tmp_path):
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a)
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{record['id']}/reject")
            assert resp.status_code == 200 and resp.json()["status"] == "rejected"
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{record['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 409
    finally:
        await engine.dispose()


async def test_approval_guard_dispatch_only_approved_version(tmp_path):
    engine, app, _state, (owner_id, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a, version=1)
            async with async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)() as db:
                assert await svc.is_dispatchable(db, project_id=proj_a, artifact_kind="shot",
                                                artifact_id="shot-01", version=1) is False
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{record['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 200
            async with async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)() as db:
                assert await svc.is_dispatchable(db, project_id=proj_a, artifact_kind="shot",
                                                artifact_id="shot-01", version=1) is True
                assert await svc.is_dispatchable(db, project_id=proj_a, artifact_kind="shot",
                                                artifact_id="shot-01", version=2) is False
    finally:
        await engine.dispose()


async def test_approval_guard_withdraw_after_approve_blocks_dispatch(tmp_path):
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a, version=1)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{record['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 200
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{record['id']}/withdraw")
            assert resp.status_code == 200 and resp.json()["status"] == "withdrawn"
            async with async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)() as db:
                assert await svc.is_dispatchable(db, project_id=proj_a, artifact_kind="shot",
                                                artifact_id="shot-01", version=1) is False
    finally:
        await engine.dispose()


async def test_approval_guard_survives_restart(tmp_path):
    engine, app, _state, (owner_id, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a, version=1)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{record['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 200
        await engine.dispose()  # 模擬重啟：捨棄 engine，同一檔案重新連線
        engine2 = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 's1.db').as_posix()}", future=True)
        SessionLocal2 = async_sessionmaker(engine2, expire_on_commit=False, class_=AsyncSession)
        async with SessionLocal2() as db:
            owner = await db.get(User, owner_id)
            got = await svc.get_approval(db, project_id=proj_a, record_id=record["id"], user=owner)
            assert got.status == "approved"
            assert got.decided_by == owner_id
            assert got.decided_at is not None
            assert await svc.is_dispatchable(db, project_id=proj_a, artifact_kind="shot",
                                            artifact_id="shot-01", version=1) is True
        await engine2.dispose()
    finally:
        await engine.dispose()


async def test_approval_guard_list_non_owner_forbidden(tmp_path):
    engine, app, state, (_o, other_id, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            await _request(client, proj_a)
            state["user_id"] = other_id
            resp = await client.get(f"/api/drama/projects/{proj_a}/approvals")
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "NOT_PROJECT_OWNER"
    finally:
        await engine.dispose()


async def test_approval_guard_get_non_owner_forbidden(tmp_path):
    engine, app, state, (_o, other_id, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a)
            state["user_id"] = other_id
            resp = await client.get(f"/api/drama/projects/{proj_a}/approvals/{record['id']}")
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "NOT_PROJECT_OWNER"
    finally:
        await engine.dispose()


async def test_approval_guard_reject_only_pending(tmp_path):
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            approved = await _request(client, proj_a, artifact="shot-01")
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{approved['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 200
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{approved['id']}/reject")
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "APPROVAL_NOT_PENDING"
            withdrawn = await _request(client, proj_a, artifact="shot-02")
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{withdrawn['id']}/withdraw")
            assert resp.status_code == 200
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{withdrawn['id']}/reject")
            assert resp.status_code == 409
    finally:
        await engine.dispose()


async def test_approval_guard_withdraw_from_rejected_forbidden(tmp_path):
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a)
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{record['id']}/reject")
            assert resp.status_code == 200 and resp.json()["status"] == "rejected"
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{record['id']}/withdraw")
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "APPROVAL_NOT_WITHDRAWABLE"
    finally:
        await engine.dispose()


async def test_approval_guard_request_old_version_after_newer_approved(tmp_path):
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            new = await _request(client, proj_a, version=2)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{new['id']}/approve",
                json={"current_version": 2},
            )
            assert resp.status_code == 200
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals",
                json={"artifact_kind": "shot", "artifact_id": "shot-01", "version": 1},
            )
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "STALE_VERSION"
    finally:
        await engine.dispose()


async def test_approval_guard_race_insert_returns_existing(tmp_path):
    """模擬檢查後、插入前被搶先：另一 session 先建同一唯一鍵，
    本 session 插入撞 IntegrityError → rollback 後回既有紀錄（並發冪等）。"""
    from app.models_approval import ApprovalRecord

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 's1-race.db').as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with SessionLocal() as db:
        owner = User(email="race-owner@example.com", hashed_password=_HASH, role="user")
        db.add(owner)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="Race Project")
        db.add(proj)
        await db.commit()
        owner_id, proj_id = owner.id, proj.id
    try:
        async with SessionLocal() as session:
            owner = await session.get(User, owner_id)
            state = {"done": False}
            orig_scalar = session.scalar

            async def racing_scalar(*args, **kwargs):
                if not state["done"]:
                    state["done"] = True
                    async with SessionLocal() as other:
                        other.add(ApprovalRecord(
                            project_id=proj_id, artifact_kind="shot", artifact_id="shot-01",
                            version=1, status="pending", requested_by=owner_id,
                        ))
                        await other.commit()
                    return None  # 假裝檢查時尚未存在
                return await orig_scalar(*args, **kwargs)

            session.scalar = racing_scalar
            record = await svc.request_approval(
                session, project_id=proj_id, artifact_kind="shot",
                artifact_id="shot-01", version=1, user=owner,
            )
            assert record.status == "pending"
            from sqlalchemy import func, select as sa_select

            count = await session.scalar(
                sa_select(func.count()).select_from(ApprovalRecord).where(
                    ApprovalRecord.project_id == proj_id))
            assert count == 1
    finally:
        await engine.dispose()


async def test_approval_guard_approve_requires_human_origin(tmp_path):
    engine, app, _state, (owner_id, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a)
        SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            try:
                await svc.approve(
                    db, project_id=proj_a, record_id=record["id"],
                    current_version=1, user=owner,
                )
                raise AssertionError("approve without human_origin must be rejected")
            except Exception as exc:  # noqa: BLE001
                assert getattr(exc, "status_code", None) == 403
                assert exc.detail["code"] == "HUMAN_ORIGIN_REQUIRED"  # type: ignore[attr-defined]
    finally:
        await engine.dispose()


async def test_approval_guard_transition_lost_returns_409(tmp_path):
    """並發：紀錄狀態被他人改走後，_transition 的 rowcount 為 0 → rollback
    後重讀狀態不得 MissingGreenlet 500，而是 409。"""
    from fastapi import HTTPException
    from app.models_approval import ApprovalRecord
    from sqlalchemy import update as sa_update

    engine, app, _state, (owner_id, _other, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            record = await _request(client, proj_a)
            rid = record["id"]
        SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            record_obj = await db.get(ApprovalRecord, rid)
            assert record_obj.status == "pending"
            async with SessionLocal() as other:
                await other.execute(
                    sa_update(ApprovalRecord).where(ApprovalRecord.id == rid).values(status="rejected")
                )
                await other.commit()
            try:
                await svc._transition(
                    db, record=record_obj,
                    allowed_statuses=(svc.STATUS_PENDING,),
                    new_status=svc.STATUS_APPROVED,
                    user=owner,
                    approval_channel="api",
                    actor_source="none",
                )
                raise AssertionError("lost transition must raise 409")
            except HTTPException as exc:
                assert exc.status_code == 409
                assert exc.detail["code"] == "APPROVAL_NOT_PENDING"
    finally:
        await engine.dispose()


async def test_approval_guard_transition_old_version_blocked_when_newer_approved(tmp_path):
    """v2 已核准後，v1（仍 pending）的條件式 transition（approve 的 UPDATE）
    不得成功：兩個 pending 版本不得同時 approved。"""
    from fastapi import HTTPException
    from app.models_approval import ApprovalRecord

    engine, app, _state, (owner_id, _other, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            old = await _request(client, proj_a, version=1)
            new = await _request(client, proj_a, version=2)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{new['id']}/approve",
                json={"current_version": 2},
            )
            assert resp.status_code == 200
        SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            old_obj = await db.get(ApprovalRecord, old["id"])
            assert old_obj.status == "pending"
            try:
                await svc._transition(
                    db, record=old_obj,
                    allowed_statuses=(svc.STATUS_PENDING,),
                    new_status=svc.STATUS_APPROVED,
                    user=owner,
                    approval_channel="api",
                    actor_source="none",
                )
                raise AssertionError("old version transition must be rejected")
            except HTTPException as exc:
                assert exc.status_code == 409
                # 狀態仍 pending，拒絕原因是較新版本已核准，須報 STALE_VERSION
                # 而非誤報狀態不符。
                assert exc.detail["code"] == "STALE_VERSION"
    finally:
        await engine.dispose()


async def test_approval_guard_old_pending_rejectable_after_newer_approved(tmp_path):
    """新版已核准後，舊版 pending 仍可 reject（stale 守衛不套 reject）。"""
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            old = await _request(client, proj_a, version=1)
            new = await _request(client, proj_a, version=2)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{new['id']}/approve",
                json={"current_version": 2},
            )
            assert resp.status_code == 200
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{old['id']}/reject")
            assert resp.status_code == 200 and resp.json()["status"] == "rejected"
    finally:
        await engine.dispose()


async def test_approval_guard_old_pending_withdrawable_after_newer_approved(tmp_path):
    """新版已核准後，舊版 pending 仍可 withdraw（stale 守衛不套 withdraw）。"""
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            old = await _request(client, proj_a, version=1)
            new = await _request(client, proj_a, version=2)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{new['id']}/approve",
                json={"current_version": 2},
            )
            assert resp.status_code == 200
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{old['id']}/withdraw")
            assert resp.status_code == 200 and resp.json()["status"] == "withdrawn"
    finally:
        await engine.dispose()


async def test_approval_guard_superseded_approved_withdrawable(tmp_path):
    """先核准舊版、後核准新版（兩者皆 approved）後，舊版 approved 仍可 withdraw。"""
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            old = await _request(client, proj_a, version=1)
            new = await _request(client, proj_a, version=2)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{old['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 200
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{new['id']}/approve",
                json={"current_version": 2},
            )
            assert resp.status_code == 200
            resp = await client.post(f"/api/drama/projects/{proj_a}/approvals/{old['id']}/withdraw")
            assert resp.status_code == 200 and resp.json()["status"] == "withdrawn"
            async with async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)() as db:
                assert await svc.is_dispatchable(db, project_id=proj_a, artifact_kind="shot",
                                                artifact_id="shot-01", version=1) is False
    finally:
        await engine.dispose()


async def test_approval_guard_other_artifact_newer_approved_does_not_block(tmp_path):
    """T9：他 artifact 的較新版本核准不得擋本 artifact 的核准。"""
    engine, app, _state, (_o, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        async with _client(app) as client:
            other_new = await _request(client, proj_a, artifact="shot-02", version=2)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{other_new['id']}/approve",
                json={"current_version": 2},
            )
            assert resp.status_code == 200
            mine = await _request(client, proj_a, artifact="shot-01", version=1)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{mine['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 200, resp.text
    finally:
        await engine.dispose()


async def test_approval_guard_other_project_newer_approved_does_not_block(tmp_path):
    """T10：他專案的較新版本核准不得擋本專案的核准。"""
    engine, app, _state, (owner_id, _t, proj_a, _b) = await _setup(tmp_path)
    try:
        SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        async with SessionLocal() as db:
            proj2 = DramaProject(user_id=owner_id, title="S1 Project A2")
            db.add(proj2)
            await db.commit()
            proj2_id = proj2.id
        async with _client(app) as client:
            other_new = await _request(client, proj2_id, version=2)
            resp = await client.post(
                f"/api/drama/projects/{proj2_id}/approvals/{other_new['id']}/approve",
                json={"current_version": 2},
            )
            assert resp.status_code == 200
            mine = await _request(client, proj_a, version=1)
            resp = await client.post(
                f"/api/drama/projects/{proj_a}/approvals/{mine['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 200, resp.text
    finally:
        await engine.dispose()
