"""COMMERCIAL-SPRINT-1 tests: token admin service + CLI, Memory/Timeline/Assembly MCP tools.

Covers: issue/list/revoke (hash-only storage, one-time plaintext), CLI
roundtrip on a throwaway sqlite DB, tools/list registry growth (26) with
annotations, write/read scope enforcement, cross-project refusal, version
conflicts, pin->plan determinism through the agent endpoint, audit rows,
and the runtime per-token rate registry.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_agent  # noqa: F401  (full model set so create_all sees every FK target)
import app.models_agent_mcp  # noqa: F401
import app.models_creation  # noqa: F401
import app.models_engines  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
import app.models_project_memory  # noqa: F401
import app.models_settings  # noqa: F401
import app.models_tasks  # noqa: F401
import app.models_team_billing  # noqa: F401
import app.models_team_locks  # noqa: F401
import app.models_teams  # noqa: F401
import app.models_timeline_v3  # noqa: F401
from app.database import Base, get_db
from app.models import User
from app.models_agent_mcp import AgentAuditLog, AgentServiceToken
from app.models_drama import DramaProject
from app.services import agent_token_admin as admin
from app.services import timeline_v3 as tl
from app.services.agent_mcp_auth import AgentAuthError, authenticate_agent_token

NEW_TOOLS = {
    "memory_get_context", "memory_upsert_character_bible", "memory_upsert_episode_recap",
    "memory_upsert_relationship_lock", "timeline_create_cut", "timeline_add_clip",
    "timeline_pin_cut", "assembly_build_plan",
}


@pytest_asyncio.fixture
async def env(tmp_path):
    from app.api.agent import mcp as agent_route

    agent_route.rate_limiter.reset()
    agent_route.reset_dedicated_rate_limiters()
    admin.clear_runtime_rate_limits()

    db_file = tmp_path / "commercial.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with factory() as db:
        owner = User(email="commercial-owner@example.com", hashed_password="x", role="user")
        other = User(email="commercial-other@example.com", hashed_password="x", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="Commercial Project")
        proj2 = DramaProject(user_id=other.id, title="Other Project")
        db.add_all([proj, proj2])
        await db.flush()
        read = await admin.issue_agent_token(db, "reader", ["read"], [proj.id])
        write = await admin.issue_agent_token(db, "writer", ["read", "write"], [proj.id])
        await db.commit()
        data = SimpleNamespace(
            factory=factory, engine=engine, tmp=tmp_path,
            pid=proj.id, other_pid=proj2.id, owner_id=owner.id, other_id=other.id,
            read_token=read.plaintext, write_token=write.plaintext,
            read_id=read.token_id, write_id=write.token_id,
        )

    app = FastAPI()
    app.include_router(agent_route.router, prefix="/api")

    async def _override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            data.client = client
            yield data
    finally:
        agent_route.rate_limiter.reset()
        agent_route.reset_dedicated_rate_limiters()
        admin.clear_runtime_rate_limits()
        await engine.dispose()


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _call(env, token: str, name: str, arguments: dict, *, req_id: int = 1):
    return await env.client.post(
        "/api/agent/mcp", headers=_headers(token),
        json={"jsonrpc": "2.0", "id": req_id, "method": "tools/call",
              "params": {"name": name, "arguments": arguments}},
    )


def _structured(resp):
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert "error" not in payload, payload
    assert payload["result"]["isError"] is False
    return payload["result"]["structuredContent"]


def _error(resp):
    assert resp.status_code == 200, resp.text  # HTTP 200 + JSON-RPC error envelope
    payload = resp.json()
    assert "error" in payload, payload
    return payload["error"]


# --- Token admin service -----------------------------------------------------------

async def test_admin_issue_list_revoke_and_validation(env):
    async with env.factory() as db:
        issued = await admin.issue_agent_token(
            db, "svc-main", ["write", "read", "write"], [env.pid, env.pid], expires_in_days=30
        )
        await db.commit()
        assert issued.scopes == ("write", "read") and issued.project_ids == (env.pid,)
        assert issued.plaintext.startswith("fp_agent_") and len(issued.plaintext) > 40
        assert issued.plaintext not in repr(issued)

        row = await admin.list_agent_tokens(db)
        mine = next(r for r in row if r["id"] == issued.token_id)
        assert "token_hash" not in mine and "plaintext" not in mine
        assert issued.plaintext not in str(mine)
        stored = await db.get(AgentServiceToken, issued.token_id)
        assert stored.token_hash != issued.plaintext and stored.token_hash not in str(mine)
        assert mine["revoked"] is False and mine["expires_at"] is not None

        authed = await authenticate_agent_token(db, f"Bearer {issued.plaintext}")
        assert authed.id == issued.token_id
        await db.commit()

        revoked = await admin.revoke_agent_token(db, issued.token_id)
        await db.commit()
        assert revoked.revoked_at is not None
        again = await admin.revoke_agent_token(db, issued.token_id)  # idempotent
        assert again.revoked_at == revoked.revoked_at
        await db.rollback()
        with pytest.raises(AgentAuthError):
            await authenticate_agent_token(db, f"Bearer {issued.plaintext}")
        await db.rollback()
        with pytest.raises(admin.TokenAdminNotFoundError):
            await admin.revoke_agent_token(db, 999999)
        await db.rollback()

    async with env.factory() as db:
        bad_calls = [
            dict(name="  ", scopes=["read"], project_ids=[env.pid]),
            dict(name="x", scopes=["admin"], project_ids=[env.pid]),
            dict(name="x", scopes=[], project_ids=[env.pid]),
            dict(name="x", scopes=["read"], project_ids=[]),
            dict(name="x", scopes=["read"], project_ids=[True]),
            dict(name="x", scopes=["read"], project_ids=[0]),
            dict(name="x", scopes=["read"], project_ids=[env.pid], expires_in_days=0),
            dict(name="x", scopes=["read"], project_ids=[env.pid], rate_limit_per_min=0),
        ]
        for kwargs in bad_calls:
            with pytest.raises(admin.TokenAdminValidationError):
                await admin.issue_agent_token(db, **kwargs)
            await db.rollback()


# --- CLI ---------------------------------------------------------------------------

def _load_cli():
    script = Path(__file__).resolve().parents[1] / "scripts" / "issue_agent_token.py"
    spec = importlib.util.spec_from_file_location("issue_agent_token_cli", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_cli_issue_list_revoke_roundtrip(env, capsys):
    cli = _load_cli()
    db_url = f"sqlite+aiosqlite:///{(env.tmp / 'cli.db').as_posix()}"
    parser = cli.build_parser()
    parsed = parser.parse_args(["issue", "--name", "x", "--project-ids", "1"])
    assert parsed.command == "issue" and parsed.scopes == "read"  # documented default

    rc = await cli.run(
        ["issue", "--name", "cli-agent", "--scopes", "read,write",
         "--project-ids", str(env.pid), "--expires-in-days", "30"],
        database_url=db_url,
    )
    assert rc == 0
    out = capsys.readouterr()
    lines = out.out.splitlines()
    token_line = next(i for i, line in enumerate(lines) if "shown once" in line)
    plaintext = lines[token_line + 1].strip()
    assert plaintext.startswith("fp_agent_")
    assert "WARNING" in out.err

    rc = await cli.run(["list"], database_url=db_url)
    assert rc == 0
    listed = capsys.readouterr().out
    assert "cli-agent" in listed and "active" in listed
    assert plaintext not in listed  # listing never exposes the secret

    from sqlalchemy.ext.asyncio import async_sessionmaker as _mk
    from sqlalchemy.ext.asyncio import create_async_engine as _mk_engine

    engine = _mk_engine(db_url, future=True)
    factory = _mk(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as db:
        authed = await authenticate_agent_token(db, f"Bearer {plaintext}")
        token_id = int(authed.id)
        await db.commit()
    await engine.dispose()

    rc = await cli.run(["revoke", "--token-id", str(token_id)], database_url=db_url)
    assert rc == 0
    assert f"id={token_id}" in capsys.readouterr().out

    engine = _mk_engine(db_url, future=True)
    factory = _mk(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as db:
        with pytest.raises(AgentAuthError):  # revoked token no longer authenticates
            await authenticate_agent_token(db, f"Bearer {plaintext}")
        await db.rollback()
    await engine.dispose()

    rc = await cli.run(
        ["issue", "--name", "bad", "--scopes", "admin", "--project-ids", str(env.pid)],
        database_url=db_url,
    )
    assert rc == 2
    capsys.readouterr()


# --- Tools list ---------------------------------------------------------------------

async def test_tools_list_includes_new_tools_with_annotations(env):
    resp = await env.client.post(
        "/api/agent/mcp", headers=_headers(env.read_token),
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert resp.status_code == 200
    rows = resp.json()["result"]["tools"]
    # 必要性證明（FP180-S2 計數同步，MCP_DEFERRED §3/§4.3）：此斷言在基線 1631d2d 即已紅
    # （實測 assert 42 == 29，1 failed/5 passed）——旧注解「18+8+3=29」為 W296 時代計數，
    # 其後 G2 production_compose_video、G3 production_request_first_frame_approval、
    # longstory +4、turnaround/identity +6、FP-INT-01 export_preview_board 已使基線達 42；
    # FP180-S2 preprod_plan/preprod_commit +2 → 44。此為計數/預期同步（非弱化：
    # 其餘斷言全數保留且更嚴——另見 test_agent_mcp_endpoint 之 S2 工具清單審計測試）。
    assert len(rows) == 44  # 42 baseline (1631d2d measured) + FP180-S2 preprod +2
    by_name = {r["name"]: r for r in rows}
    assert NEW_TOOLS <= set(by_name)
    assert by_name["memory_get_context"]["risk_level"] == "READ_ONLY"
    assert by_name["memory_get_context"]["annotations"]["readOnlyHint"] is True
    assert by_name["assembly_build_plan"]["annotations"]["idempotentHint"] is True
    for name in NEW_TOOLS - {"memory_get_context", "assembly_build_plan"}:
        assert by_name[name]["risk_level"] == "EDIT", name
        assert by_name[name]["annotations"]["readOnlyHint"] is False, name
        assert by_name[name]["annotations"]["writePermitted"] is False, name  # read token sees writes denied
        assert by_name[name]["outputSchema"]["type"] == "object", name


# --- Memory tools ---------------------------------------------------------------------

async def test_memory_tools_roundtrip_and_scope_enforcement(env):
    w = env.write_token
    created = _structured(await _call(env, w, "memory_upsert_character_bible", {
        "project_id": env.pid, "character_key": "hero", "display_name": "林小雨",
        "appearance_anchors": {"face": "圓臉、左眉痣"}, "personality_traits": ["冷靜"],
        "default_costume": "深藍制服", "invariants": ["左眉痣不可消失"],
    }))
    assert created["created"] is True and created["version"] == 1
    assert created["character_bible"]["display_name"] == "林小雨"

    err = _error(await _call(env, w, "memory_upsert_character_bible", {
        "project_id": env.pid, "character_key": "hero", "display_name": "重複建立",
    }))
    assert err["code"] == -32602 and "PROJECT_MEMORY_DUPLICATE" in err["message"]

    updated = _structured(await _call(env, w, "memory_upsert_character_bible", {
        "project_id": env.pid, "character_key": "hero", "expected_version": 1,
        "invariants": ["新約束"], "notes": "第二版",
    }))
    assert updated["created"] is False and updated["version"] == 2
    assert updated["character_bible"]["invariants"] == ["新約束"]
    assert updated["character_bible"]["display_name"] == "林小雨"  # partial update preserves

    err = _error(await _call(env, w, "memory_upsert_character_bible", {
        "project_id": env.pid, "character_key": "hero", "expected_version": 1, "notes": "stale",
    }))
    assert "PROJECT_MEMORY_VERSION_CONFLICT" in err["message"]

    recap = _structured(await _call(env, w, "memory_upsert_episode_recap", {
        "project_id": env.pid, "episode_no": 1, "summary": "小雨入學。",
        "key_events": ["入學"], "open_threads": ["神秘信件"],
    }))
    assert recap["created"] is True and recap["version"] == 1
    recap2 = _structured(await _call(env, w, "memory_upsert_episode_recap", {
        "project_id": env.pid, "episode_no": 1, "expected_version": 1,
        "open_threads": ["神秘信件", "車票去向"],
    }))
    assert recap2["version"] == 2 and recap2["episode_recap"]["summary"] == "小雨入學。"

    lock = _structured(await _call(env, w, "memory_upsert_relationship_lock", {
        "project_id": env.pid, "character_a_key": "mentor", "character_b_key": "hero",
        "relation_status": "師徒", "address_rules": {"hero": "老師", "mentor": "小雨"},
    }))
    assert lock["created"] is True
    assert lock["relationship_lock"]["character_a_key"] == "hero"  # canonical pair order

    # Read scope: context assembly works; writes are refused at the scope gate.
    ctx = _structured(await _call(env, env.read_token, "memory_get_context", {
        "project_id": env.pid, "up_to_episode_no": 1,
    }))
    assert ctx["counts"]["characters"] == 1 and ctx["counts"]["episode_recaps"] == 1
    assert ctx["open_threads"] == ["神秘信件", "車票去向"]
    assert ctx["character_bible"][0]["invariants"] == ["新約束"]

    err = _error(await _call(env, env.read_token, "memory_upsert_character_bible", {
        "project_id": env.pid, "character_key": "hero", "expected_version": 2, "notes": "denied",
    }))
    assert err["code"] == -32003 and err["data"]["code"] == "MCP_WRITE_FORBIDDEN"

    err = _error(await _call(env, w, "memory_get_context", {"project_id": env.other_pid}))
    assert err["code"] == -32003 and err["data"]["code"] == "AGENT_SCOPE_DENIED"

    async with env.factory() as db:  # every call audited, no plaintext secrets anywhere
        rows = list((await db.scalars(select(AgentAuditLog).order_by(AgentAuditLog.id))).all())
        tools_seen = {r.tool_or_resource for r in rows if r.tool_or_resource}
        assert {"memory_upsert_character_bible", "memory_get_context"} <= tools_seen
        assert {r.decision for r in rows} == {"allow", "deny"}
        for row in rows:
            assert env.write_token not in str(row.request_summary)
            assert env.read_token not in str(row.request_summary)


# --- Timeline + assembly tools ----------------------------------------------------------

async def test_timeline_and_assembly_tools_roundtrip(env):
    w, pid = env.write_token, env.pid
    cut = _structured(await _call(env, w, "timeline_create_cut", {
        "project_id": pid, "name": "rough_cut", "title": "粗剪",
    }))
    assert cut["version"] == 1 and cut["cut"]["name"] == "rough_cut"

    err = _error(await _call(env, w, "timeline_create_cut", {"project_id": pid, "name": "rough_cut"}))
    assert "TIMELINE_DUPLICATE" in err["message"]

    clip1 = _structured(await _call(env, w, "timeline_add_clip", {
        "project_id": pid, "cut_name": "rough_cut", "expected_version": 1,
        "track_kind": "video", "shot_ref": "shot-01", "source_version": "shot-v2",
        "media_ref": "media://shot1.mp4", "source_in_ms": 0, "source_out_ms": 4000,
        "timeline_start_ms": 0,
    }))
    assert clip1["cut_version"] == 2 and clip1["clip"]["duration_ms"] == 4000

    err = _error(await _call(env, w, "timeline_add_clip", {
        "project_id": pid, "cut_name": "rough_cut", "expected_version": 1,  # stale cut revision
        "track_kind": "video", "shot_ref": "shot-02", "source_in_ms": 0, "source_out_ms": 2000,
        "timeline_start_ms": 4000,
    }))
    assert "TIMELINE_VERSION_CONFLICT" in err["message"]

    clip2 = _structured(await _call(env, w, "timeline_add_clip", {
        "project_id": pid, "cut_name": "rough_cut", "expected_version": 2,
        "track_kind": "video", "shot_ref": "shot-02", "source_in_ms": 1000, "source_out_ms": 3000,
        "timeline_start_ms": 4000, "media_ref": "media://shot2.mp4",
    }))
    assert clip2["cut_version"] == 3
    clip3 = _structured(await _call(env, w, "timeline_add_clip", {
        "project_id": pid, "cut_name": "rough_cut", "expected_version": 3,
        "track_kind": "audio", "media_ref": "media://voice.wav",
        "source_in_ms": 0, "source_out_ms": 4000, "timeline_start_ms": 0,
    }))
    assert clip3["cut_version"] == 4

    pinned = _structured(await _call(env, w, "timeline_pin_cut", {
        "project_id": pid, "cut_name": "rough_cut", "expected_version": 4, "label": "交付候選",
    }))
    assert pinned["cut_version"] == 4 and pinned["clip_count"] == 3 and len(pinned["digest"]) == 64
    repinned = _structured(await _call(env, w, "timeline_pin_cut", {
        "project_id": pid, "cut_name": "rough_cut", "expected_version": 4,
    }))
    assert repinned["digest"] == pinned["digest"] and repinned["pin_id"] != pinned["pin_id"]

    plan = _structured(await _call(env, env.read_token, "assembly_build_plan", {
        "project_id": pid, "pin_id": pinned["pin_id"],
    }))
    assert plan["pin_digest"] == pinned["digest"] and len(plan["digest"]) == 64
    assert plan["counts"] == {"video": 2, "audio": 1, "music": 0, "subtitle": 0, "skipped_disabled": 0}
    assert plan["total_duration_ms"] == 6000
    assert [s["shot_ref"] for s in plan["video_segments"]] == ["shot-01", "shot-02"]

    # Foreign-project pin is invisible through this project's scope.
    async with env.factory() as db:
        await tl.create_timeline_cut(db, env.other_pid, name="rough_cut")
        await db.commit()
        await tl.create_timeline_clip(
            db, env.other_pid, "rough_cut", expected_version=1, track_kind="video",
            shot_ref="foreign", source_in_ms=0, source_out_ms=1000, timeline_start_ms=0,
        )
        foreign_pin = await tl.pin_timeline_cut(db, env.other_pid, "rough_cut", expected_version=2)
        await db.commit()
        foreign_pin_id = foreign_pin.id

    err = _error(await _call(env, env.read_token, "assembly_build_plan", {
        "project_id": pid, "pin_id": foreign_pin_id,
    }))
    assert err["code"] == -32002 and "ASSEMBLY_PIN_NOT_FOUND" in err["message"]

    # Later edits bump the cut but cannot drift the pinned plan.
    _structured(await _call(env, w, "timeline_add_clip", {
        "project_id": pid, "cut_name": "rough_cut", "expected_version": 4,
        "track_kind": "music", "media_ref": "media://bgm.mp3",
        "source_in_ms": 0, "source_out_ms": 6000, "timeline_start_ms": 0,
    }))
    plan_again = _structured(await _call(env, env.read_token, "assembly_build_plan", {
        "project_id": pid, "pin_id": pinned["pin_id"],
    }))
    assert plan_again["digest"] == plan["digest"]


# --- Per-token runtime rate registry -----------------------------------------------------

async def test_per_token_rate_limit_registry(env):
    async with env.factory() as db:
        issued = await admin.issue_agent_token(
            db, "limited", ["read"], [env.pid], rate_limit_per_min=2
        )
        await db.commit()
        limited_token = issued.plaintext

    ok1 = _structured(await _call(env, limited_token, "memory_get_context", {"project_id": env.pid}))
    ok2 = _structured(await _call(env, limited_token, "memory_get_context", {"project_id": env.pid}))
    assert ok1["project_id"] == env.pid and ok2["project_id"] == env.pid
    err = _error(await _call(env, limited_token, "memory_get_context", {"project_id": env.pid}))
    assert err["code"] == -32029 and err["data"]["code"] == "RATE_LIMITED"

    # Other tokens use the global limiter and remain unaffected.
    still_ok = _structured(await _call(env, env.read_token, "memory_get_context", {"project_id": env.pid}))
    assert still_ok["project_id"] == env.pid


async def test_fp180_s2_fix1_preprod_tools_listed_with_confirm_schema(env):
    """FIX1（HTTP 層）：tools/list 含 preprod_plan/preprod_commit；preprod_commit
    inputSchema confirm 為 const True 且 required 含 confirm。"""
    resp = await env.client.post(
        "/api/agent/mcp", headers=_headers(env.read_token),
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert resp.status_code == 200, resp.text
    rows = {r["name"]: r for r in resp.json()["result"]["tools"]}
    assert "preprod_plan" in rows and "preprod_commit" in rows
    schema = rows["preprod_commit"]["inputSchema"]
    assert schema["properties"]["confirm"] == {"type": "boolean", "const": True}
    assert "confirm" in schema["required"]
