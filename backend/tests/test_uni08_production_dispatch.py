"""UNI-08 S3：正式影片派發（REST／MCP 共用服務）+ Project Owner 計費歸屬 + 完整產線鏈。

完整鏈：Authenticated User → Production REST → TaskRun → 既有 Studio 生成／Video Provider（可控上游）
→ 任務完成 → S2 自動 QC → Canvas 回寫 → Project 重開。SQLite 與真實 PostgreSQL 16 皆執行；
REQUIRE_E2E_INFRA=1（CI）時缺 PG／ffmpeg 直接失敗，不 skip。
"""
from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import ToolRun, UsageEvent, User
from app.models_drama import DramaProject
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.models_tasks import TaskEvent, TaskRun, TaskStep, TaskTarget
from app.printfilm_studio.production_pipeline import regenerate_shot, render_previs_3d, resume_production
from app.printfilm_studio.sharing import CanvasMember
from app.services import production_writeback as pw
from app.services import storage
from tests.test_video_task_lifecycle_gpu_lease import _ENDPOINT, _MODEL, ControlledUpstreamVideoServer, _setup_gateway
from tests.uni07_support import build_document, make_mp4, require_ffmpeg

_RealAsyncClient = httpx.AsyncClient  # 在任何 monkeypatch 之前保存（可控上游會替換全域 AsyncClient）
SHOT = "shot-01"
PASSWORD_HASH = "x"


class VideoServer(ControlledUpstreamVideoServer):
    """可控上游：除任務 API 外，另提供已完成影片的實體檔下載（真實 ffmpeg 產物）。"""

    def __init__(self, video_bytes: bytes) -> None:
        super().__init__()
        self.video_bytes = video_bytes
        self.submit_behavior = None  # 可注入提交階段行為（例如 503／429），回傳 httpx.Response

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url).endswith("/videos/generations") and callable(self.submit_behavior):
            self.requests.append((request.method, str(request.url)))
            return self.submit_behavior()
        if request.method == "GET" and str(request.url).endswith(".mp4"):
            self.requests.append((request.method, str(request.url)))
            return httpx.Response(200, content=self.video_bytes, headers={"content-type": "video/mp4"})
        return super().handler(request)


class D:
    """測試環境封裝：HTTP client、DB session 工廠、使用者與輔助查詢。"""

    def __init__(self, **kw):
        self.__dict__.update(kw)

    def hdr(self, user_id: int) -> dict[str, str]:
        from app.services.auth import create_access_token

        return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}

    def url(self, shot: str = SHOT, pid: int | None = None) -> str:
        return f"/api/printfilm-studio/projects/{pid or self.pid}/production/shots/{shot}/video"

    async def binding(self, shot: str = SHOT) -> dict:
        doc, _ = await self.load()
        s = doc["production"]["shots"][shot]
        out = {"expected_previs_sha256": s["previs"]["sha256"], "expected_storyboard_revision": s["revision"]}
        # S-x2 W3：首幀必填——綁定隨帶首幀 sha（文件有 first_frame 時；缺者後端 FIRST_FRAME_REQUIRED）。
        ff = s.get("first_frame")
        if isinstance(ff, dict) and ff.get("sha256"):
            out["expected_first_frame_sha256"] = ff["sha256"]
        return out

    async def post(self, user_id: int, shot: str = SHOT, *, pid: int | None = None, **over) -> httpx.Response:
        body = {"model_id": _MODEL, **(await self.binding(shot) if shot == SHOT and "expected_previs_sha256" not in over else {}), **over}
        return await self.client.post(self.url(shot, pid), headers=self.hdr(user_id), json=body)

    async def load(self) -> tuple[dict, int]:
        async with self.factory() as db:
            row = await db.scalar(select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == self.pid))
            return dict(row.document), int(row.document_version)

    async def store(self, doc: dict) -> None:
        async with self.factory() as db:
            row = await db.scalar(select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == self.pid))
            row.document, row.document_version = doc, row.document_version + 1
            await db.commit()

    async def counts(self) -> dict[str, int]:
        async with self.factory() as db:
            ids = [self.owner, self.operator, self.outsider, self.admin]
            tasks = await db.scalar(select(func.count()).select_from(TaskRun).where(TaskRun.requested_by.in_(ids)))
            runs = await db.scalar(select(func.count()).select_from(ToolRun).where(ToolRun.user_id.in_(ids)))
            return {"tasks": int(tasks), "tool_runs": int(runs)}

    async def task(self, platform_id: int) -> TaskRun:
        async with self.factory() as db:
            return await db.get(TaskRun, platform_id)


def _url(tmp_path: Path, name: str) -> str:
    return f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}"


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def d(request, tmp_path, monkeypatch):
    require_ffmpeg()
    url = _url(tmp_path, "uni08.db") if request.param == "sqlite" else os.environ.get("E2E_DATABASE_URL")
    if url is None:
        if os.environ.get("REQUIRE_E2E_INFRA") == "1":
            pytest.fail("E2E_DATABASE_URL is required when REQUIRE_E2E_INFRA=1 (no silent PostgreSQL skip)")
        pytest.skip("E2E_DATABASE_URL not set; PostgreSQL scenario not run locally")
    from app.api.admin import router as admin_router
    from app.config import Settings, get_settings
    from app.database import Base, get_db
    from app.printfilm_studio.production_routes import router as prod_router
    from app.services.media_models import register_local_video_strategy

    static = tmp_path / "static"
    monkeypatch.setattr(storage, "STATIC_ROOT", static)
    monkeypatch.setattr(storage, "GENERATED_ROOT", static / "generated")
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: Settings(_env_file=None, printfilm_studio_enabled=True))
    monkeypatch.setattr(get_settings(), "billing_enabled", False)

    engine = create_async_engine(url, future=True)
    assert engine.dialect.name == {"sqlite": "sqlite", "postgres": "postgresql"}[request.param]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    import sys

    # 任一 app.* 模組以 from-import 持有的 AsyncSessionLocal 都指向本測試資料庫（含 upstream 授權、media runtime）。
    for name, mod in list(sys.modules.items()):
        if name.startswith("app.") and getattr(mod, "AsyncSessionLocal", None) is not None:
            monkeypatch.setattr(mod, "AsyncSessionLocal", factory)

    sfx = os.urandom(4).hex()
    async with factory() as db:
        users = {n: User(email=f"uni08-{n}-{sfx}@example.com", hashed_password=PASSWORD_HASH, role=r, balance_fen=bal)
                 for n, r, bal in (("owner", "user", 100000), ("operator", "user", 100000), ("outsider", "user", 100000), ("admin", "admin", 100000))}
        db.add_all(users.values())
        await db.flush()
        project = DramaProject(user_id=users["owner"].id, title="uni08")
        other_project = DramaProject(user_id=users["outsider"].id, title="uni08-other")
        db.add_all([project, other_project])
        await db.flush()
        db.add(CanvasMember(project_id=project.id, user_id=users["operator"].id))
        await db.commit()
        ids = {n: int(u.id) for n, u in users.items()}
        pid, other_pid = int(project.id), int(other_project.id)

    app = FastAPI()
    app.include_router(prod_router, prefix="/api")
    app.include_router(admin_router, prefix="/api")

    async def _db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _db
    video = make_mp4(static / "generated" / "upstream-src.mp4", "green")
    server = VideoServer(video.read_bytes())
    gateway, manager, route = _setup_gateway(tmp_path, monkeypatch, server)  # 可控上游 + GpuLeaseManager + 全域 httpx MockTransport
    register_local_video_strategy(_MODEL)
    # 路由固定到可控的本地影片上游（既有 pin/restore 接縫；其餘派發、執行、輪詢、計費流程全為正式程式碼）。
    monkeypatch.setattr("app.services.media_models.planning.pin_route", lambda cap, model: route.model_dump(exclude={"api_key"}))
    monkeypatch.setattr("app.services.media_models.runtime.restore_route", lambda saved: route)
    monkeypatch.setattr("app.services.ark.restore_route", lambda saved: route)
    monkeypatch.setattr("app.services.gpu_lease.get_gpu_lease_manager", lambda: manager)  # scheduler／生命週期服務共用同一租約管理器
    monkeypatch.setattr("app.services.studio_tools.get_ark", lambda: gateway)
    monkeypatch.setattr("app.services.ark.get_ark", lambda: gateway)
    client = _RealAsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")

    env = D(factory=factory, client=client, server=server, manager=manager, gateway=gateway, tmp=tmp_path, static=static, pid=pid, other_pid=other_pid,
            owner=ids["owner"], operator=ids["operator"], outsider=ids["outsider"], admin=ids["admin"])
    doc = build_document(static / "generated" / f"p{pid}", project_id=pid)
    # 導演審批閘門（W288）：派發僅允許 approval_status="approved" 且 execution_mode!="skip"。
    # 既有測試套件需顯式核准鏡頭，方可進入正常的派發與綁定驗證流程。
    for _sid, _shot in (doc.get("production") or {}).get("shots", {}).items():
        if isinstance(_shot, dict):
            _shot["approval_status"] = "approved"
    # FP-HARDEN-PATHS：參考圖本機 URL 必須是「目前專案」目錄內的真實檔案（不再接受不存在的共用 /static/hero.png）。
    _hero = static / "generated" / f"p{pid}" / "hero.png"
    _hero.parent.mkdir(parents=True, exist_ok=True)
    _hero.write_bytes(bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
        "53de0000000c4944415408d763f8ffff3f03000000070482f13e00000000454e44ae426082"))
    doc["production"]["assets"]["char-hero"]["media_url"] = f"/static/generated/p{pid}/hero.png"
    # S-x2 W3（首幀必填契約）：為每鏡掛已核准首幀——真實檔案＋sha 登記吻合＋approved；
    # dispatch 閘會驗檔存在／雜湊／核准，故 fixture 必須提供完整證據（不放寬閘門）。
    import hashlib as _hashlib
    _ff_bytes = bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
        "53de0000000c4944415408d763f8ffff3f03000000070482f13e00000000454e44ae426082")
    _ff_sha = _hashlib.sha256(_ff_bytes).hexdigest()
    for _sid, _shot in (doc.get("production") or {}).get("shots", {}).items():
        if not isinstance(_shot, dict):
            continue
        _ff_path = static / "generated" / f"p{pid}" / f"first_frame_{_sid}.png"
        _ff_path.parent.mkdir(parents=True, exist_ok=True)
        _ff_path.write_bytes(_ff_bytes)
        _shot["first_frame"] = {"sha256": _ff_sha, "artifact_path": str(_ff_path), "stale": False,
                                "approval_state": "approved", "approved_sha256": _ff_sha}
    async with factory() as db:
        db.add(PrintfilmStudioCanvasDocument(project_id=pid, document=doc, document_version=1,
                                             created_by=ids["owner"], updated_by=ids["owner"]))
        await db.commit()
    yield env
    await pw.drain_notifications()
    await client.aclose()
    async with factory() as db:
        user_ids = list(ids.values())
        task_ids = list((await db.scalars(select(TaskRun.id).where(TaskRun.requested_by.in_(user_ids)))).all())
        await db.execute(delete(UsageEvent).where(UsageEvent.user_id.in_(user_ids)))
        if task_ids:
            await db.execute(delete(UsageEvent).where(UsageEvent.task_run_id.in_(task_ids)))
            for model in (TaskEvent, TaskStep, TaskTarget):
                await db.execute(delete(model).where(model.task_id.in_(task_ids)))
            await db.execute(delete(TaskRun).where(TaskRun.id.in_(task_ids)))
        await db.execute(delete(ToolRun).where(ToolRun.user_id.in_(user_ids)))
        await db.execute(delete(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id.in_([pid, other_pid])))
        await db.execute(delete(CanvasMember).where(CanvasMember.project_id.in_([pid, other_pid])))
        await db.execute(delete(DramaProject).where(DramaProject.id.in_([pid, other_pid])))
        await db.execute(delete(User).where(User.id.in_(user_ids)))
        await db.commit()
    await engine.dispose()


# 1–6：正常派發、TaskRun、payload.production、Owner／Operator 歸屬、Pending 原子性
async def test_dispatch_creates_task_with_complete_production_contract(d):
    _, v0 = await d.load()
    res = await d.post(d.operator)  # Operator = 專案成員；Project Owner 另有其人
    assert res.status_code == 202, res.text
    out = res.json()
    task = await d.task(out["platform_task_id"])
    prod = task.payload["production"]
    binding = await d.binding()
    sha, rev = binding["expected_previs_sha256"], binding["expected_storyboard_revision"]
    assert prod == {
        "project_id": d.pid, "shot_id": SHOT, "task_id": f"task-{task.id}", "previs_sha256": sha,
        "storyboard_revision": rev, "billing_owner_id": d.owner, "operator_user_id": d.operator, "attempt": 1,
        # S-x2 W3（契約迁移）：有首幀時 payload.production 登記首幀綁定 sha。
        "first_frame_sha256": binding["expected_first_frame_sha256"],
    }
    assert (task.domain, task.task_type, task.drama_project_id, task.status) == ("studio", "tool_video", d.pid, "pending")
    # 計費歸屬：Project Owner 為既有個人錢包流程的主體；Operator 另行留痕；Admin 非計費主體
    assert task.requested_by == task.billing_payer_user_id == d.owner and d.operator != d.owner
    assert out["billing_owner_id"] == d.owner and out["operator_user_id"] == d.operator
    async with d.factory() as db:
        ev = (await db.scalars(select(TaskEvent).where(TaskEvent.task_id == task.id, TaskEvent.event_type == "production.dispatched"))).one()
        assert ev.payload["billing_owner_id"] == d.owner and ev.payload["operator_user_id"] == d.operator
        assert ev.payload["billing_subject"] == "project_owner"
    # Pending 與 TaskRun 同一交易：文件登記的 task_id 即此 TaskRun
    doc, v1 = await d.load()
    vt = doc["production"]["shots"][SHOT]["video_task"]
    assert vt["task_id"] == prod["task_id"] and vt["status"] == "pending" and v1 == v0 + 1
    assert resume_production(doc)["in_flight_shots"] == [SHOT]


async def test_owner_can_dispatch_and_is_both_owner_and_operator(d):
    res = await d.post(d.owner)
    assert res.status_code == 202
    prod = (await d.task(res.json()["platform_task_id"])).payload["production"]
    assert prod["billing_owner_id"] == prod["operator_user_id"] == d.owner


# 7–12：權限／存在性／綁定驗證，且拒絕時不留下任何資料
async def test_rejections_leave_no_residue(d):
    _, v0 = await d.load()
    sha = (await d.binding())["expected_previs_sha256"]
    cases = [
        ("no permission", await d.post(d.outsider), 403, "PERMISSION_DENIED"),
        ("admin without membership is not a regular user", await d.post(d.admin), 403, "PERMISSION_DENIED"),
        ("missing project", await d.post(d.operator, pid=9_999_999), 404, "PROJECT_NOT_FOUND"),
        ("missing shot", await d.post(d.operator, "shot-99", expected_previs_sha256=sha, expected_storyboard_revision=1), 404, "SHOT_NOT_FOUND"),
        ("stale sha", await d.post(d.operator, expected_previs_sha256="0" * 64, expected_storyboard_revision=1), 409, "STALE_VIDEO_TASK"),
        ("stale revision", await d.post(d.operator, expected_previs_sha256=sha, expected_storyboard_revision=7), 409, "STALE_VIDEO_TASK"),
    ]
    for label, res, status, code in cases:
        assert res.status_code == status and res.json()["detail"]["code"] == code, (label, res.text)
    assert await d.counts() == {"tasks": 0, "tool_runs": 0}
    assert (await d.load())[1] == v0 and not (await d.load())[0]["production"]["shots"][SHOT].get("video_task")


async def test_missing_previs_rejected(d):
    doc, _ = await d.load()
    doc, _ = regenerate_shot(doc, project_id=d.pid, shot_id=SHOT)  # 清除 Previs
    await d.store(doc)
    res = await d.post(d.operator, expected_previs_sha256="a" * 64, expected_storyboard_revision=2)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "PREVIS_REQUIRED"
    assert (await d.counts())["tasks"] == 0


async def test_previs_file_tampered_rejected(d):
    doc, _ = await d.load()
    Path(doc["production"]["shots"][SHOT]["previs"]["artifact_path"]).write_bytes(b"tampered")
    res = await d.post(d.operator)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "PREVIS_ARTIFACT_MISMATCH"
    assert (await d.counts())["tasks"] == 0


async def test_billing_owner_cannot_be_supplied_by_client(d):
    res = await d.post(d.operator, billing_owner_id=d.operator)
    assert res.status_code == 422 and (await d.counts())["tasks"] == 0
    res = await d.post(d.operator, operator_user_id=d.owner)
    assert res.status_code == 422


async def test_unconfirmable_project_owner_rejects_dispatch(d):
    async with d.factory() as db:
        owner = await db.get(User, d.owner)
        owner.closed_at = datetime.now(UTC)  # 帳號已關閉：無法確認可計費的 Project Owner
        await db.commit()
    res = await d.post(d.operator)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "BILLING_OWNER_UNRESOLVED"
    assert (await d.counts())["tasks"] == 0


async def test_admin_member_operates_but_project_owner_is_billed(d):
    async with d.factory() as db:
        db.add(CanvasMember(project_id=d.pid, user_id=d.admin))
        await db.commit()
    res = await d.post(d.admin)
    assert res.status_code == 202
    task = await d.task(res.json()["platform_task_id"])
    assert task.requested_by == task.billing_payer_user_id == d.owner
    assert task.payload["production"]["operator_user_id"] == d.admin and task.payload["production"]["billing_owner_id"] == d.owner


async def test_budget_check_uses_project_owner_wallet_not_operators(d, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "billing_enabled", True)
    monkeypatch.setattr("app.services.billing.settlement.estimate_task_fen", _fixed_estimate(500))
    async with d.factory() as db:
        owner = await db.get(User, d.owner)
        owner.balance_fen = 0  # Owner 無餘額；Operator 餘額充足
        await db.commit()
    res = await d.post(d.operator)
    assert res.status_code == 402 and res.json()["detail"]["code"] == "INSUFFICIENT_BALANCE", res.text
    assert await d.counts() == {"tasks": 0, "tool_runs": 0}
    async with d.factory() as db:
        owner = await db.get(User, d.owner)
        owner.balance_fen = 100000
        await db.commit()
    ok = await d.post(d.operator)
    assert ok.status_code == 202


def _fixed_estimate(fen: int):
    async def _estimate(db, task):
        return fen

    return _estimate


# 13：同 Shot 重複派發（REST 與 MCP 共用 S1 互斥）
async def test_duplicate_dispatch_rejected_by_s1_mutex(d):
    first = await d.post(d.operator)
    assert first.status_code == 202
    second = await d.post(d.owner)
    assert second.status_code == 409 and second.json()["detail"]["code"] == "SHOT_TASK_IN_FLIGHT"
    assert (await d.counts())["tasks"] == 1


# 14–15：失敗不留幽靈 Pending；交易整體回滾（含文件 CAS 已執行之後才失敗的情況）
@pytest.mark.parametrize("fail_point", ["mark_pending", "after_document_update"])
async def test_failure_after_task_creation_rolls_back_everything(d, monkeypatch, fail_point):
    from app.printfilm_studio import production_dispatch as pd

    _, v0 = await d.load()
    with monkeypatch.context() as m:
        if fail_point == "mark_pending":
            m.setattr(pd, "mark_video_pending", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        else:
            async def _boom(*a, **k):
                raise RuntimeError("event append failed after canvas UPDATE")

            m.setattr(pd, "append_task_event", _boom)
        res = await d.post(d.operator)
    assert res.status_code == 500
    assert await d.counts() == {"tasks": 0, "tool_runs": 0}  # 無孤兒 TaskRun／ToolRun
    doc, v1 = await d.load()
    assert v1 == v0 and not doc["production"]["shots"][SHOT].get("video_task")  # 無幽靈 Pending、文件 UPDATE 已回滾
    assert (await d.post(d.operator)).status_code == 202  # 失敗未卡住 Shot：還原後可正常派發


# 16–18：完整鏈
async def test_full_chain_dispatch_to_qc_writeback_and_project_reopen(d):
    from app.services import studio_generation as generation
    from app.services.tasks import executor

    res = await d.post(d.operator)
    assert res.status_code == 202, res.text
    platform_id, tid = res.json()["platform_task_id"], res.json()["task_id"]

    await executor.execute_task_run(platform_id)  # 既有 TaskRuntime executor → Studio 生成 → 本地影片 Provider 提交
    task = await d.task(platform_id)
    assert task.status == "awaiting_poll" and task.provider_task_id.startswith("local-video:"), (task.status, task.error_message)
    assert any(m == "POST" and u.endswith("/videos/generations") for m, u in d.server.requests)
    assert not (await d.load())[0]["production"]["shots"][SHOT].get("video")  # 尚未完成：不得提前回寫

    d.server.tasks["job-1"] = {"id": "job-1", "status": "completed", "video_url": "/outputs/job-1.mp4"}
    await generation.poll_generation_video(platform_id)  # poller 路徑：上游完成 → 下載 → 任務 succeeded
    await pw.drain_notifications()  # executor 收尾掛點觸發的背景回寫

    task = await d.task(platform_id)
    assert task.status == "succeeded" and task.payload["production"]["writeback"] == "written"
    doc, _ = await d.load()
    shot = doc["production"]["shots"][SHOT]
    assert shot["video"]["task_id"] == tid and shot["video"]["qc_status"] == "PASS"
    assert shot["video"]["probe"]["frame_decoded"] is True and len(shot["video"]["probe"]["sha256"]) == 64
    assert shot["video_task"]["status"] == "completed"
    node = next(n for n in doc["nodes"] if n["id"] == f"video:{SHOT}")
    assert node["data"]["status"] == "completed" and node["data"]["qcStatus"] == "PASS"

    # Project 重開：全新連線／全新 Session 仍可取得影片與狀態（Owner 與 Operator 皆可）
    for uid in (d.owner, d.operator):
        status = await d.client.get(f"/api/printfilm-studio/projects/{d.pid}/production/status", headers=d.hdr(uid))
        assert status.status_code == 200, status.text
        body = status.json()
        assert body["shots"][SHOT]["video"]["task_id"] == tid and body["status"]["qc_passed_shots"] == [SHOT]
        local = storage.local_path_from_url(body["shots"][SHOT]["video"]["output_url"])
        assert local is not None and local.is_file()
    outsider = await d.client.get(f"/api/printfilm-studio/projects/{d.pid}/production/status", headers=d.hdr(d.outsider))
    assert outsider.status_code == 404
    # 完成後可再次派發（重拍）：S1 互斥只擋進行中任務
    doc, _ = await d.load()
    doc, _ = regenerate_shot(doc, project_id=d.pid, shot_id=SHOT)
    doc, _ = render_previs_3d(doc, project_id=d.pid, shot_id=SHOT, output_dir=d.static / "generated" / f"p{d.pid}" / "previs")
    await d.store(doc)
    again = await d.post(d.operator)
    assert again.status_code == 202


async def test_chain_scheduler_compensation_when_notification_lost(d, monkeypatch):
    """完成事件遺失（掛點被停用）時，scheduler 週期補償仍完成自動 QC 與回寫。"""
    from app.services import studio_generation as generation
    from app.services.tasks import executor, scheduler

    monkeypatch.setattr(executor, "_notify_production", _noop)
    res = await d.post(d.operator)
    platform_id = res.json()["platform_task_id"]
    await executor.execute_task_run(platform_id)
    d.server.tasks["job-1"] = {"id": "job-1", "status": "completed", "video_url": "/outputs/job-1.mp4"}
    await generation.poll_generation_video(platform_id)
    assert not (await d.load())[0]["production"]["shots"][SHOT].get("video")
    await scheduler._tick()
    doc, _ = await d.load()
    assert doc["production"]["shots"][SHOT]["video"]["qc_status"] == "PASS"


async def _noop(_task):
    return None


async def test_chain_upstream_failure_marks_shot_failed_and_allows_redispatch(d):
    from app.services import studio_generation as generation
    from app.services.tasks import executor

    platform_id = (await d.post(d.operator)).json()["platform_task_id"]
    await executor.execute_task_run(platform_id)
    d.server.tasks["job-1"] = {"id": "job-1", "status": "failed", "error": "engine crashed"}
    await generation.poll_generation_video(platform_id)
    await pw.drain_notifications()
    shot = (await d.load())[0]["production"]["shots"][SHOT]
    assert shot["video_task"]["status"] == "failed" and not shot.get("video")
    assert (await d.post(d.operator)).status_code == 202


async def test_s2_rejects_tampered_billing_owner_binding(d):
    res = await d.post(d.operator)
    platform_id = res.json()["platform_task_id"]
    async with d.factory() as db:
        task = await db.get(TaskRun, platform_id)
        task.status, task.result_payload = "succeeded", {"urls": ["/static/generated/none.mp4"]}
        task.payload = {**task.payload, "production": {**task.payload["production"], "billing_owner_id": d.admin}}
        await db.commit()
    async with d.factory() as db:
        assert (await pw.reconcile_production_video_tasks(db, task_id=platform_id))[platform_id] == "invalid_binding"
    assert not (await d.load())[0]["production"]["shots"][SHOT].get("video")


# MCP：與 REST 共用同一派發服務
async def _mcp(d, user_id, args, *, project_id=None, allow_write=True, rid=1):
    qs = f"?allow_write={'true' if allow_write else 'false'}&project_id={project_id or d.pid}"
    body = {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": "production_dispatch_video", "arguments": args}}
    return await d.client.post(f"/api/admin/mcp{qs}", headers=d.hdr(user_id), json=body)


async def test_mcp_dispatch_shares_service_isolation_and_authorization(d):
    b = await d.binding()
    args = {"project_id": d.pid, "shot_id": SHOT, "model_id": _MODEL, **b}
    # 非 Admin 不得使用 MCP 端點
    assert (await _mcp(d, d.operator, args)).status_code == 403
    # Admin 無專案權限：拒絕（Admin 不是一般使用者，也不會自動取得專案存取）
    denied = await _mcp(d, d.admin, args)
    assert denied.status_code == 403 and "PERMISSION_DENIED" in str(denied.json())
    assert (await d.counts())["tasks"] == 0
    # 未開寫入、跨專案範圍：拒絕
    assert (await _mcp(d, d.admin, args, allow_write=False)).status_code == 403
    assert (await _mcp(d, d.admin, args, project_id=d.other_pid)).status_code == 403
    # Admin 為專案成員後：以 Admin 為 Operator、Project Owner 計費
    async with d.factory() as db:
        db.add(CanvasMember(project_id=d.pid, user_id=d.admin))
        await db.commit()
    ok = await _mcp(d, d.admin, args)
    assert ok.status_code == 200, ok.text
    out = ok.json()["result"]["structuredContent"]
    assert out["billing_owner_id"] == d.owner and out["operator_user_id"] == d.admin
    task = await d.task(out["platform_task_id"])
    assert task.requested_by == d.owner and task.payload["production"]["operator_user_id"] == d.admin
    # 與 REST 共用 S1 互斥
    dup = await d.post(d.operator)
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "SHOT_TASK_IN_FLIGHT"
    again = await _mcp(d, d.admin, args, rid=2)
    assert again.status_code == 400 and "SHOT_TASK_IN_FLIGHT" in str(again.json())
    assert (await d.counts())["tasks"] == 1
