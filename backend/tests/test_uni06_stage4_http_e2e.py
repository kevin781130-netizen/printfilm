"""經正式 HTTP MCP 端點 + DB-backed Canvas 的四階段產線端到端驗證（含 Stage 4 prepare/record + 真實 ffmpeg 產物 QC）。

資料庫預設為 SQLite；設定 E2E_DATABASE_URL（例如 postgresql+asyncpg://...）即改用 PostgreSQL 驗證同一流程。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# CI（REQUIRE_E2E_INFRA=1）缺 ffmpeg 時失敗而非 skip；本機未設定時維持原 skip 行為。
if shutil.which("ffmpeg") is None and os.environ.get("REQUIRE_E2E_INFRA") == "1":
    raise RuntimeError("ffmpeg is required when REQUIRE_E2E_INFRA=1 (no silent skip of real artifact QC)")
pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required for real artifact QC")


def _make_mp4(dest: Path, color: str = "blue") -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=160x90:d=0.5",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest)],
        capture_output=True, timeout=30, check=True,
    )


async def _rpc(client, headers, path, rid, method, params=None):
    body = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        body["params"] = params
    return await client.post(path, headers=headers, json=body)


async def test_stage4_full_pipeline_through_http_mcp_with_db_canvas(tmp_path, monkeypatch):
    from app.api.admin import router as admin_router
    from app.api.admin import mcp as mcp_route
    from app.config import Settings
    from app.database import Base, get_db
    import app.models_printfilm_studio  # noqa: F401
    from app.models import User
    from app.models_drama import DramaProject
    from app.printfilm_studio.canvas.service import get_or_create, get_project
    from app.services import storage
    from app.services.auth import create_access_token, hash_password
    from app.services.media_models import register_local_video_strategy
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    register_local_video_strategy("wan2.1-local")
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: Settings(_env_file=None, printfilm_studio_enabled=True))
    static_root = tmp_path / "static"
    monkeypatch.setattr(storage, "STATIC_ROOT", static_root)
    monkeypatch.setattr(storage, "GENERATED_ROOT", static_root / "generated")

    db_url = os.environ.get("E2E_DATABASE_URL") or f"sqlite+aiosqlite:///{(tmp_path / 'e2e.db').as_posix()}"
    engine = create_async_engine(db_url, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    suffix = os.urandom(4).hex()
    async with SessionLocal() as db:
        admin = User(email=f"e2e-admin-{suffix}@example.com", hashed_password=hash_password("AdminPass123!"), role="admin")
        db.add(admin)
        await db.flush()
        proj_a = DramaProject(user_id=admin.id, title="A")
        proj_b = DramaProject(user_id=admin.id, title="B")
        db.add_all([proj_a, proj_b])
        await db.commit()
        admin_id, pid, other_pid = admin.id, proj_a.id, proj_b.id

    headers = {"Authorization": f"Bearer {create_access_token(str(admin_id))}"}
    app = FastAPI()
    app.include_router(admin_router, prefix="/api")

    async def _db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _db
    url = f"/api/admin/mcp?project_id={pid}&allow_write=true"
    ro_url = f"/api/admin/mcp?project_id={pid}"

    async def call(client, rid, tool, args, *, write=True):
        r = await _rpc(client, headers, url if write else ro_url, rid, "tools/call", {"name": tool, "arguments": args})
        return r

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # 握手：initialize → notifications/initialized(202) → tools/list 含 Stage 4 工具
            init = await _rpc(client, headers, ro_url, 1, "initialize", {"protocolVersion": "2025-06-18"})
            assert init.status_code == 200
            note = await client.post("/api/admin/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            assert note.status_code == 202
            listed = (await _rpc(client, headers, ro_url, 2, "tools/list")).json()["result"]["tools"]
            names = {t["name"] for t in listed}
            assert {"production_prepare_video", "production_record_video"} <= names

            # Stage 1-3
            args = {"project_id": pid}
            r = await call(client, 3, "production_upsert_asset", {**args, "asset_id": "char-1", "kind": "character", "name": "A", "media_url": "http://127.0.0.1:8000/static/a.png"})
            assert r.status_code == 200, r.text
            assert (await call(client, 4, "production_confirm_asset", {**args, "asset_id": "char-1"})).status_code == 200
            # 惡意 shot_id 在正式端點被拒（P1-B）
            bad = await call(client, 5, "production_create_shot", {**args, "shot_id": "x/../../escaped", "order": 1, "title": "t", "prompt": "p", "asset_ids": ["char-1"]})
            assert bad.status_code == 400 and "INVALID_SHOT_ID" in bad.json()["detail"]["message"]
            ok = await call(client, 6, "production_create_shot", {**args, "shot_id": "shot-1", "order": 1, "title": "t", "prompt": "walk", "asset_ids": ["char-1"]})
            assert ok.status_code == 200, ok.text
            prev1 = await call(client, 7, "production_render_previs_3d", {**args, "shot_id": "shot-1"})
            assert prev1.status_code == 200, prev1.text
            previs1 = prev1.json()["result"]["structuredContent"]["previs"]
            project_dir = storage.project_dir(pid)
            assert Path(previs1["artifact_path"]).parent == project_dir.resolve()  # 專案隔離

            # Stage 4：prepare（唯讀即可）
            plan_r = await call(client, 8, "production_prepare_video", {**args, "shot_id": "shot-1", "model_id": "wan2.1-local"}, write=False)
            assert plan_r.status_code == 200, plan_r.text
            plan = plan_r.json()["result"]["structuredContent"]
            assert plan["previs_sha256"] == previs1["sha256"] and plan["storyboard_revision"] == 1

            rec_args = {**args, "shot_id": "shot-1", "task_id": "local-video:job-1", "model_id": "wan2.1-local",
                        "expected_previs_sha256": plan["previs_sha256"], "expected_storyboard_revision": plan["storyboard_revision"]}
            # 唯讀模式不得記錄
            ro = await call(client, 9, "production_record_video", {**rec_args, "media_file": "v1.mp4"}, write=False)
            assert ro.status_code == 403
            # 路徑越界 / 不存在 / 損毀檔 / 過期 previs 全部拒收
            for rid, name in ((10, "../v1.mp4"), (11, "/etc/passwd"), (12, "sub/v1.mp4"), (13, "missing.mp4")):
                r = await call(client, rid, "production_record_video", {**rec_args, "media_file": name})
                assert r.status_code == 400 and "INVALID_MEDIA_FILE" in r.json()["detail"]["message"], name
            (project_dir / "corrupt.mp4").write_bytes(b"not a video")
            r = await call(client, 14, "production_record_video", {**rec_args, "media_file": "corrupt.mp4"})
            assert r.status_code == 400 and "VIDEO_QC_FAILED" in r.json()["detail"]["message"]
            _make_mp4(project_dir / "v1.mp4")
            r = await call(client, 15, "production_record_video", {**rec_args, "media_file": "v1.mp4", "expected_previs_sha256": "0" * 64})
            assert r.status_code == 400 and "STALE_VIDEO_OUTPUT" in r.json()["detail"]["message"]
            good = await call(client, 16, "production_record_video", {**rec_args, "media_file": "v1.mp4"})
            assert good.status_code == 200, good.text
            video = good.json()["result"]["structuredContent"]["video"]
            assert video["qc_status"] == "PASS" and video["probe"]["frame_decoded"] is True and video["probe"]["frame_count"] >= 1

            status = (await call(client, 17, "get_production_status", args, write=False)).json()["result"]["structuredContent"]
            assert status["complete"] is True and status["qc_complete"] is True

            # 專案隔離：其他專案 scope 被拒
            other = await _rpc(client, headers, ro_url, 18, "tools/call", {"name": "get_production_status", "arguments": {"project_id": other_pid}})
            assert other.status_code == 403

            # 「重新開啟專案」= 全新 DB session 讀回持久化文件
            async with SessionLocal() as db:
                admin_user = await db.get(User, admin_id)
                project = await get_project(db, pid, admin_user)
                row = await get_or_create(db, project, admin_user)
                persisted = row.document["production"]["shots"]["shot-1"]
                assert persisted["video"]["qc_status"] == "PASS" and persisted["video"]["previs_sha256"] == previs1["sha256"]

            # P2-A：修改 scene_spec 重新渲染 → 舊影片 stale，需重新生成；舊 Artifact 保留
            prev2 = await call(client, 19, "production_render_previs_3d", {**args, "shot_id": "shot-1", "scene_spec": {"background": "#552211"}})
            previs2 = prev2.json()["result"]["structuredContent"]["previs"]
            assert previs2["sha256"] != previs1["sha256"]
            assert Path(previs1["artifact_path"]).is_file() and (project_dir / "v1.mp4").is_file()
            status2 = (await call(client, 20, "get_production_status", args, write=False)).json()["result"]["structuredContent"]
            assert status2["complete"] is False and status2["needs_video"] == ["shot-1"] and status2["qc_complete"] is False
            # 以舊 previs 為基礎的影片晚到：拒收
            late = await call(client, 21, "production_record_video", {**rec_args, "media_file": "v1.mp4"})
            assert late.status_code == 400 and "STALE_VIDEO_OUTPUT" in late.json()["detail"]["message"]
            # 針對新 previs 重新生成並記錄
            _make_mp4(project_dir / "v2.mp4", color="red")
            again = await call(client, 22, "production_record_video", {**rec_args, "media_file": "v2.mp4", "task_id": "local-video:job-2", "expected_previs_sha256": previs2["sha256"]})
            assert again.status_code == 200, again.text
            final = (await call(client, 23, "get_production_status", args, write=False)).json()["result"]["structuredContent"]
            assert final["complete"] is True and final["qc_complete"] is True

        # DB 層：樂觀鎖版本衝突（兩個 client 以同一版本寫入，後者 409）
        async with SessionLocal() as db1, SessionLocal() as db2:
            admin_user = await db1.get(User, admin_id)
            port_a = mcp_route._DbCanvasPort(db1, pid, admin_user)
            port_b = mcp_route._DbCanvasPort(db2, pid, admin_user)
            doc_a, _ = await port_a.load()
            doc_b, _ = await port_b.load()
            await port_a.save(doc_a)
            from fastapi import HTTPException
            with pytest.raises(HTTPException) as exc:
                await port_b.save(doc_b)
            assert exc.value.status_code == 409
    finally:
        await engine.dispose()
