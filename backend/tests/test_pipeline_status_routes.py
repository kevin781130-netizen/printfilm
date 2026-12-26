"""FP S-c 管線儀表狀態查詢測試（CPU；報告持久化以 tmp 目錄為根）。

涵蓋：非擁有者 404 同形、無報告 no_report（不假裝）、有報告 reported 往返、
報告檔損毀誠實 500（不偽裝 no_report）、record_report 淨化拒收（未知段/未知鍵/
路徑型 dst/超size）、回應零本機路徑。
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base, get_db
from app.deps import get_current_user
from app.models import Project, Template, User
from app.models_teams import Team
from app.services.pipeline_reports import (
    CANONICAL_PIPELINE_STAGES,
    PipelineReportError,
    latest_report,
    record_report,
)

FULL_STAGES = list(CANONICAL_PIPELINE_STAGES)


class Env:
    pass


async def _setup(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FILMPRINT_PIPELINE_REPORTS_DIR", str(tmp_path / "reports"))
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'sc.db').as_posix()}",
                                 connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(
            sync, tables=[User.__table__, Team.__table__, Template.__table__, Project.__table__]))
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    env = Env()
    env.engine, env.Session = engine, Session
    env.tmp = tmp_path
    async with Session() as db:
        owner = User(email="sc-owner@example.com", hashed_password="unused", role="user")
        other = User(email="sc-other@example.com", hashed_password="unused", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = Project(user_id=owner.id, template_id="default", source_text="sc", title="S-c Project")
        db.add(proj)
        await db.commit()
        env.owner_id, env.other_id, env.proj_id = owner.id, other.id, proj.id

    app = FastAPI()
    from app.api import pipeline_status as pipeline_status_routes

    async def _db():
        async with Session() as session:
            yield session

    app.include_router(pipeline_status_routes.router, prefix="/api")
    app.dependency_overrides[get_db] = _db
    env.app = app
    return env


def _client(env: Env, user: str = "owner") -> httpx.AsyncClient:
    async def _user_override():
        async with env.Session() as session:
            return await session.get(User, env.owner_id if user == "owner" else env.other_id)

    env.app.dependency_overrides[get_current_user] = _user_override
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://test")


def _url(project_id: int) -> str:
    return f"/api/projects/{project_id}/pipeline/status"


# ============================ owner gate ============================

async def test_non_owner_gets_same_shape_404(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(env, user="other") as client:
            resp = await client.get(_url(env.proj_id))
            assert resp.status_code == 404
            assert resp.json()["detail"]["code"] == "PROJECT_NOT_FOUND"
    finally:
        await env.engine.dispose()


# ============================ 無報告：誠實 no_report ============================

async def test_no_report_is_honest(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(env) as client:
            resp = await client.get(_url(env.proj_id))
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "no_report"
            assert body["stages"] == FULL_STAGES
            assert body["report"] is None
    finally:
        await env.engine.dispose()


# ============================ 有報告：往返與淨化 ============================

async def test_reported_roundtrip_without_path_leak(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        record_report(env.proj_id, {
            "stages": FULL_STAGES, "ok": True, "burn_subtitles": False,
            "qc": {"status": "PASS"}, "dst": "final.mp4",
        })
        async with _client(env) as client:
            resp = await client.get(_url(env.proj_id))
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "reported"
            report = body["report"]
            assert report["stages"] == FULL_STAGES
            assert report["ok"] is True
            assert report["qc"] == {"status": "PASS"}
            assert report["dst"] == "final.mp4"
            assert report.get("recorded_at")
        raw = json.dumps(body)
        assert str(env.tmp) not in raw
        assert "reports" not in raw
    finally:
        await env.engine.dispose()


async def test_corrupt_report_file_is_honest_500_not_no_report(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        # 直接寫壞報告檔（模擬落盤後損毀）——端點須誠實 500，不偽裝 no_report。
        reports_dir = tmp_path / "reports" / str(env.proj_id)
        reports_dir.mkdir(parents=True, exist_ok=True)
        (reports_dir / "latest.json").write_text("{not json", encoding="utf-8")
        async with _client(env) as client:
            resp = await client.get(_url(env.proj_id))
            assert resp.status_code == 500
            assert resp.json()["detail"]["code"] == "REPORT_CORRUPT"
    finally:
        await env.engine.dispose()


# ============================ record_report 淨化（service 層） ============================

def test_record_report_rejects_unknown_stage(tmp_path, monkeypatch):
    monkeypatch.setenv("FILMPRINT_PIPELINE_REPORTS_DIR", str(tmp_path / "reports"))
    with pytest.raises(PipelineReportError) as exc:
        record_report(1, {"stages": ["pacing", "bogus_stage"], "ok": True})
    assert exc.value.code == "STAGES_INVALID"


def test_record_report_rejects_unknown_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("FILMPRINT_PIPELINE_REPORTS_DIR", str(tmp_path / "reports"))
    with pytest.raises(PipelineReportError) as exc:
        record_report(1, {"stages": ["pacing"], "ok": True, "secret": "x"})
    assert exc.value.code == "REPORT_INVALID"


def test_record_report_rejects_path_like_dst(tmp_path, monkeypatch):
    monkeypatch.setenv("FILMPRINT_PIPELINE_REPORTS_DIR", str(tmp_path / "reports"))
    with pytest.raises(PipelineReportError) as exc:
        record_report(1, {"stages": ["pacing"], "ok": True, "dst": "C:\\secrets\\final.mp4"})
    assert exc.value.code == "REPORT_INVALID"
    with pytest.raises(PipelineReportError):
        record_report(1, {"stages": ["pacing"], "ok": True, "dst": "../escape.mp4"})


def test_record_report_rejects_oversized(tmp_path, monkeypatch):
    monkeypatch.setenv("FILMPRINT_PIPELINE_REPORTS_DIR", str(tmp_path / "reports"))
    with pytest.raises(PipelineReportError) as exc:
        record_report(1, {"stages": ["pacing"], "ok": True, "qc": {"blob": "x" * 70_000}})
    assert exc.value.code == "REPORT_TOO_LARGE"


def test_latest_report_corrupt_raises_stable_code(tmp_path, monkeypatch):
    monkeypatch.setenv("FILMPRINT_PIPELINE_REPORTS_DIR", str(tmp_path / "reports"))
    target = tmp_path / "reports" / "7" / "latest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("[1,2,3]", encoding="utf-8")  # 非物件 → CORRUPT
    with pytest.raises(PipelineReportError) as exc:
        latest_report(7)
    assert exc.value.code == "REPORT_CORRUPT"