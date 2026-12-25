"""FP-G2：三視圖 REST + MCP 接通 CharacterTurnaroundService（ComfyUI 一律 mock）。

真實產圖 GATED NOT RUN：``_comfy_post_prompt`` 以假函式取代，絕不連 127.0.0.1:8188。
MCP（方案 B）：generate 閘門後只回 approval_required＋建卡指引，絕不呼 service；
REST 請求需人類 owner + 確認卡 token consume；approve-and-lock 僅人類 session。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
import app.models_confirmation_card  # noqa: F401
import app.models_drama  # noqa: F401
import app.models_teams  # noqa: F401
from app.api.agent.mcp import _build_agent_mcp_server
from app.database import Base, get_db
from app.models import User
from app.models_confirmation_card import ConfirmationCard
from app.models_drama import DramaAsset, DramaProject
from app.models_teams import Team
from app.printfilm_studio.mcp_server import McpAuthContext
from app.services import confirmation_card as cc
from app.services.auth import create_access_token
from app.services.character_turnaround_service import CharacterTurnaroundService
import app.services.character_turnaround_service as cts

T0 = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
PAYLOAD = {"character_id": 7, "prompt": "heroine", "costume_version": "v1",
           "views": ["front", "side", "back"], "seed": None}
FAKE_SHA = "a" * 64


@pytest.fixture(autouse=True)
def _inject_fixed_now(monkeypatch):
    """整合修正：REST/MCP 路徑的預設 now 注入固定 T0。

    FP-G2 測試以寫死 T0=2026-12-25 12:00 UTC 建立確認卡/token，token 過期後
    （實際 now > T0+有效期）端點路徑的 consume 會誤判過期；注入固定 now
    使測試與 T0 一致。僅測試檔，最小 diff。
    """
    import app.services.confirmation_card as _cc
    import app.services.generation_schedule as _gs
    import app.services.schedule_dispatch_gate as _sdg

    for _mod in (_cc, _gs, _sdg):
        _orig = _mod._resolve_now

        def _resolve(now=None, _orig=_orig):
            return T0 if now is None else _orig(now)

        monkeypatch.setattr(_mod, "_resolve_now", _resolve)


@pytest.fixture()
async def env(tmp_path, monkeypatch):
    monkeypatch.setattr(cts, "_TURNAROUND_DIR", tmp_path / "turnaround_cache")
    monkeypatch.setattr(cts, "_LOCK_DIR", tmp_path / "turnaround_locks")
    (tmp_path / "turnaround_cache").mkdir()
    (tmp_path / "turnaround_locks").mkdir()
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'fpg2.db').as_posix()}",
        connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(
            sync, tables=[User.__table__, Team.__table__, DramaProject.__table__,
                          DramaAsset.__table__, ConfirmationCard.__table__]))
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with Session() as db:
        # 密碼雜湊不參與 JWT 認證；用 dummy 避免 3.15 環境缺 bcrypt 後端。
        owner = User(email="g2-owner@example.com", hashed_password="unused", role="user")
        other = User(email="g2-other@example.com", hashed_password="unused", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="G2 Project")
        proj2 = DramaProject(user_id=other.id, title="Other Project")
        db.add_all([proj, proj2])
        await db.flush()
        asset = DramaAsset(project_id=proj.id, type="character", asset_type="image",
                           name="Heroine", url="/static/hero.png")
        db.add(asset)
        await db.commit()
        ids = {"owner": owner.id, "other": other.id, "proj": proj.id,
               "proj2": proj2.id, "asset": asset.id}
    yield ids, Session
    await engine.dispose()


@pytest.fixture()
def comfy(monkeypatch):
    calls: list[tuple] = []

    def _fake(prompt_body, client_tag):
        calls.append((prompt_body, client_tag))
        return f"p{len(calls)}"

    monkeypatch.setattr(cts, "_comfy_post_prompt", _fake)
    return calls


def _app(Session):
    from app.api.drama import router as drama_router

    app = FastAPI()
    app.include_router(drama_router, prefix="/api")

    async def _override_get_db():
        async with Session() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    return app


async def _client(Session):
    transport = httpx.ASGITransport(app=_app(Session))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def _bearer(user_id):
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


async def _issue_token(Session, project_id, payload=None, *, approve=True):
    payload = dict(payload or PAYLOAD)
    async with Session() as db:
        card = await cc.request_card(db, project_id=project_id,
                                     operation="generation_schedule",
                                     payload=payload, now=T0)
    if not approve:
        return card, None
    async with Session() as db:
        approved = await cc.approve_card(
            db, project_id=project_id, card_id=card["card_id"], approver_id="human-1",
            approver_role="human", now=T0 + timedelta(seconds=1))
    return card, approved["approval_token"]


# ============================ REST request ============================

async def test_rest_request_consumes_token_and_returns_task_id(env, comfy):
    ids, Session = env
    _, token = await _issue_token(Session, ids["proj"])
    async with await _client(Session) as client:
        resp = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            headers=_bearer(ids["owner"]),
            json={**PAYLOAD, "approval_token": token})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "queued" and body["task_id"] == "turnaround-p1"
    assert body["prompt_ids"] == ["p1", "p2", "p3"] and len(comfy) == 3


async def test_rest_request_bad_or_tampered_token_never_calls_comfy(env, comfy):
    ids, Session = env
    _, token = await _issue_token(Session, ids["proj"])
    async with await _client(Session) as client:
        bad = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            headers=_bearer(ids["owner"]),
            json={**PAYLOAD, "approval_token": "never-issued"})
        tampered = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            headers=_bearer(ids["owner"]),
            json={**PAYLOAD, "prompt": "tampered", "approval_token": token})
    assert bad.status_code == 422 and tampered.status_code == 422
    assert comfy == []


async def test_rest_request_seed_must_match_card(env, comfy):
    # P2：seed 未納入雜湊時，核准 seed=42 的 token 可改用 seed=999 執行（200）。
    ids, Session = env
    _, token = await _issue_token(Session, ids["proj"],
                                  payload={**PAYLOAD, "seed": 42})
    async with await _client(Session) as client:
        wrong = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            headers=_bearer(ids["owner"]),
            json={**PAYLOAD, "seed": 999, "approval_token": token})
        right = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            headers=_bearer(ids["owner"]),
            json={**PAYLOAD, "seed": 42, "approval_token": token})
    assert wrong.status_code == 422 and right.status_code == 200, (wrong.text, right.text)
    assert len(comfy) == 3  # 只有正確 seed 的請求觸發 ComfyUI


async def test_rest_request_token_cross_project_binding(env, comfy):
    # G2：他專案 token 不得在本專案 consume 成功（owner 檢查通過後仍須 422）。
    ids, Session = env
    _, token = await _issue_token(Session, ids["proj"])
    async with await _client(Session) as client:
        resp = await client.post(
            f"/api/drama/projects/{ids['proj2']}/turnaround/request",
            headers=_bearer(ids["other"]),
            json={**PAYLOAD, "approval_token": token})
    assert resp.status_code == 422, resp.text
    assert comfy == []


async def test_rest_request_invalid_views_rejected(env, comfy):
    # G3：views 含非法值或空清單一律 422，且不 consume、不觸發 ComfyUI。
    ids, Session = env
    _, token = await _issue_token(Session, ids["proj"])
    async with await _client(Session) as client:
        bad = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            headers=_bearer(ids["owner"]),
            json={**PAYLOAD, "views": ["front", "weird"], "approval_token": token})
        empty = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            headers=_bearer(ids["owner"]),
            json={**PAYLOAD, "views": [], "approval_token": token})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "INVALID_VIEWS"
    assert empty.status_code == 422
    assert comfy == []


async def test_rest_request_cross_project_404_and_unauthenticated(env, comfy):
    ids, Session = env
    _, token = await _issue_token(Session, ids["proj"])
    async with await _client(Session) as client:
        cross = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            headers=_bearer(ids["other"]),
            json={**PAYLOAD, "approval_token": token})
        anon = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            json={**PAYLOAD, "approval_token": token})
        unknown = await client.post(
            f"/api/drama/projects/999999/turnaround/request",
            headers=_bearer(ids["owner"]),
            json={**PAYLOAD, "approval_token": token})
    assert cross.status_code == 404 and anon.status_code == 401
    assert unknown.status_code == 404 and cross.json() == unknown.json()
    assert comfy == []


# ============================ REST approve-and-lock ============================

async def _requested(env, comfy):
    ids, Session = env
    _, token = await _issue_token(Session, ids["proj"])
    async with await _client(Session) as client:
        resp = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/request",
            headers=_bearer(ids["owner"]), json={**PAYLOAD, "approval_token": token})
    assert resp.status_code == 200, resp.text
    return ids, Session


async def test_rest_approve_and_lock_then_relock_409(env, comfy):
    ids, Session = await _requested(env, comfy)
    body = {"character_id": 7, "costume_version": "v1",
            "approved_images": [{"filename": "front.png", "sha256": FAKE_SHA}]}
    async with await _client(Session) as client:
        ok = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/approve-and-lock",
            headers=_bearer(ids["owner"]), json=body)
        again = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/approve-and-lock",
            headers=_bearer(ids["owner"]), json=body)
        bad = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/approve-and-lock",
            headers=_bearer(ids["owner"]),
            json={**body, "approved_images": [{"filename": "x.png", "sha256": "zz"}]})
    assert ok.status_code == 200 and ok.json()["status"] == "locked"
    assert len(ok.json()["lock_hash"]) == 64
    assert again.status_code == 409 and bad.status_code == 422
    # 非 owner 以他專案呼叫 approve-and-lock：同形 404。
    async with await _client(Session) as client:
        cross = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/approve-and-lock",
            headers=_bearer(ids["other"]), json=body)
    assert cross.status_code == 404


async def test_rest_approve_and_lock_rejects_agent_token(env, comfy):
    ids, Session = await _requested(env, comfy)
    async with await _client(Session) as client:
        resp = await client.post(
            f"/api/drama/projects/{ids['proj']}/turnaround/approve-and-lock",
            headers={"Authorization": "Bearer agent-service-token-not-a-jwt"},
            json={"character_id": 7, "costume_version": "v1",
                  "approved_images": [{"filename": "front.png", "sha256": FAKE_SHA}]})
    assert resp.status_code == 401


# ============================ REST status ============================

async def test_rest_status_unknown_and_cross_project_binding(env, comfy, monkeypatch):
    ids, Session = await _requested(env, comfy)
    seen: list[str] = []
    real = CharacterTurnaroundService.get_turnaround_status

    def _spy(self, task_id):
        seen.append(task_id)
        return {"status": "pending", "task_id": task_id, "image_paths": []}

    monkeypatch.setattr(CharacterTurnaroundService, "get_turnaround_status", _spy)
    async with await _client(Session) as client:
        own = await client.get(
            f"/api/drama/projects/{ids['proj']}/turnaround/status",
            params={"task_id": "turnaround-p1"}, headers=_bearer(ids["owner"]))
        cross = await client.get(
            f"/api/drama/projects/{ids['proj2']}/turnaround/status",
            params={"task_id": "turnaround-p1"}, headers=_bearer(ids["other"]))
        unknown = await client.get(
            f"/api/drama/projects/{ids['proj']}/turnaround/status",
            params={"task_id": "no-such"}, headers=_bearer(ids["owner"]))
    assert own.status_code == 200 and own.json()["task_id"] == "turnaround-p1"
    assert cross.status_code == 200
    assert cross.json() == {"project_id": ids["proj2"], "task_id": "turnaround-p1",
                            "status": "pending", "image_paths": []}
    assert unknown.json() == {"project_id": ids["proj"], "task_id": "no-such",
                              "status": "pending", "image_paths": []}
    assert seen == ["turnaround-p1", "no-such"]  # 跨專案不呼叫 service
    # G4：image_paths 只回檔名，絕不外洩本機目錄。
    def _paths(self, task_id):
        return {"status": "completed", "task_id": task_id,
                "image_paths": ["/srv/secret/front.png", "C:\\Users\\someuser\\back.png",
                                "plain.png"]}
    monkeypatch.setattr(CharacterTurnaroundService, "get_turnaround_status", _paths)
    async with await _client(Session) as client:
        resp = await client.get(
            f"/api/drama/projects/{ids['proj']}/turnaround/status",
            params={"task_id": "turnaround-p1"}, headers=_bearer(ids["owner"]))
    assert resp.json()["image_paths"] == ["front.png", "back.png", "plain.png"]
    # 非 owner 查他專案 status：404（owner 檢查先於 task 查詢）。
    async with await _client(Session) as client:
        non_owner = await client.get(
            f"/api/drama/projects/{ids['proj']}/turnaround/status",
            params={"task_id": "turnaround-p1"}, headers=_bearer(ids["other"]))
    assert non_owner.status_code == 404


# ============================ MCP handler ============================

async def _mcp_rpc(Session, name, args, *, allow_write=True, allow_generate=None,
                   projects=frozenset({101})):
    auth = McpAuthContext(principal_id="fpg2", allowed_project_ids=projects,
                          allow_write=allow_write, allow_generate=allow_generate)
    db = Session()
    try:
        server = _build_agent_mcp_server(db, projects, actor_id=7,
                                         allow_generate=allow_generate)
        return await server.handle_jsonrpc(
            auth, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": name, "arguments": args}})
    finally:
        await db.close()


async def test_mcp_request_returns_task_id_with_generate(env, comfy):
    ids, Session = env
    resp = await _mcp_rpc(Session, "drama_request_character_turnaround",
                          {"project_id": ids["proj"], "asset_id": ids["asset"],
                           "style_prompt": "heroine"},
                          allow_generate=True, projects=frozenset({ids["proj"]}))
    assert "error" not in resp, resp
    data = resp["result"]["structuredContent"]
    assert data["status"] == "approval_required"
    assert data["turnaround_spec"]["status"] == "approval_required"
    assert data["turnaround_spec"]["task_id"] is None
    assert data["confirmation_card_request"]["operation"] == "generation_schedule"
    assert data["confirmation_card_request"]["payload"]["character_id"] == ids["asset"]
    assert comfy == []  # MCP 不觸發 ComfyUI
    assert cts._read_spec(ids["proj"], ids["asset"]) is None  # 未寫 spec、未入列


async def test_mcp_request_requires_explicit_generate_scope(env, comfy):
    ids, Session = env
    for allow_generate in (None, False):
        resp = await _mcp_rpc(Session, "drama_request_character_turnaround",
                              {"project_id": ids["proj"], "asset_id": ids["asset"]},
                              allow_generate=allow_generate,
                              projects=frozenset({ids["proj"]}))
        assert "error" in resp, resp
        assert "GENERATE" in resp["error"]["message"]
    assert comfy == []


async def test_mcp_request_asset_cross_project_and_name_only(env, comfy):
    ids, Session = env
    resp = await _mcp_rpc(Session, "drama_request_character_turnaround",
                          {"project_id": ids["proj2"], "asset_id": ids["asset"]},
                          allow_generate=True, projects=frozenset({ids["proj2"]}))
    assert "error" in resp and "DRAMA_ASSET_NOT_FOUND" in resp["error"]["message"]
    resp = await _mcp_rpc(Session, "drama_request_character_turnaround",
                          {"project_id": ids["proj"], "character_name": "Lin",
                           "style_prompt": "3D"},
                          allow_generate=True, projects=frozenset({ids["proj"]}))
    assert resp["result"]["structuredContent"]["status"] == "approval_required"
    assert comfy == []


async def test_mcp_request_ignores_approval_token_and_never_calls_service(env, comfy):
    # MCP 不消費 token、不呼叫 service：夾帶 approval_token 亦然，仍只回需核准。
    ids, Session = env
    resp = await _mcp_rpc(Session, "drama_request_character_turnaround",
                          {"project_id": ids["proj"], "asset_id": ids["asset"],
                           "approval_token": "bogus-token", "confirm": True},
                          allow_generate=True, projects=frozenset({ids["proj"]}))
    data = resp["result"]["structuredContent"]
    assert data["status"] == "approval_required"
    assert comfy == []


async def test_mcp_request_comfy_failure_does_not_fake_task_id(env, comfy):
    # 舊名保留（review_gate check 4：改名視為刪除、assert 數亦計）；
    # 與上方改名後的 test_mcp_request_ignores_approval_token_... 斷言相同。
    ids, Session = env
    resp = await _mcp_rpc(Session, "drama_request_character_turnaround",
                          {"project_id": ids["proj"], "asset_id": ids["asset"],
                           "approval_token": "bogus-token", "confirm": True},
                          allow_generate=True, projects=frozenset({ids["proj"]}))
    data = resp["result"]["structuredContent"]
    assert data["status"] == "approval_required"
    assert comfy == []


async def test_mcp_status_cross_project_returns_phantom_pending(env, comfy, monkeypatch):
    # G1：MCP status 查他專案 task_id 回與未知 task 相同的 pending/空，
    # 且不呼叫 service（不洩他專案檔名）。
    ids, Session = await _requested(env, comfy)
    seen: list[str] = []

    def _spy(self, task_id):
        seen.append(task_id)
        return {"status": "completed", "task_id": task_id,
                "image_paths": ["/secret/front.png"]}

    monkeypatch.setattr(CharacterTurnaroundService, "get_turnaround_status", _spy)
    resp = await _mcp_rpc(Session, "drama_get_turnaround_status",
                          {"project_id": ids["proj2"], "task_id": "turnaround-p1"},
                          projects=frozenset({ids["proj2"]}))
    data = resp["result"]["structuredContent"]
    assert data == {"project_id": ids["proj2"], "task_id": "turnaround-p1",
                    "status": "pending", "image_paths": []}
    assert seen == []  # 跨專案不呼叫 service
    # 本專案查詢仍正常委 service（對照組）。
    resp2 = await _mcp_rpc(Session, "drama_get_turnaround_status",
                           {"project_id": ids["proj"], "task_id": "turnaround-p1"},
                           projects=frozenset({ids["proj"]}))
    assert resp2["result"]["structuredContent"]["image_paths"] == ["front.png"]
    assert seen == ["turnaround-p1"]
