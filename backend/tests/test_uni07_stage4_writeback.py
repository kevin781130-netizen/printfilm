"""UNI-07 S2：影片任務終態 → 自動 QC → Canvas 回寫（DB-backed；SQLite 與真實 PostgreSQL 皆驗證）。

PostgreSQL 由 E2E_DATABASE_URL 指定；REQUIRE_E2E_INFRA=1（CI）時缺少即失敗，不以 skip 掩蓋。
"""
from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import User
from app.models_drama import DramaProject
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.models_tasks import TaskRun
from app.printfilm_studio.production_pipeline import (
    mark_video_pending,
    regenerate_shot,
    render_previs_3d,
    resume_production,
)
from app.services import production_writeback as pw
from app.services import storage
from tests.uni07_support import build_document, make_corrupt_mp4, make_mp4, require_ffmpeg

SHOT = "shot-01"


def _db_urls(tmp_path: Path) -> dict[str, str | None]:
    return {"sqlite": f"sqlite+aiosqlite:///{(tmp_path / 'uni07.db').as_posix()}", "postgres": os.environ.get("E2E_DATABASE_URL")}


class Env:
    """測試環境：獨立 DB session 工廠 + 靜態檔根目錄 + 建立 TaskRun/Canvas 的輔助方法。"""

    def __init__(self, tmp_path: Path, factory, project_id: int, user_id: int):
        self.tmp, self.factory, self.pid, self.uid = tmp_path, factory, project_id, user_id
        self.static = storage.STATIC_ROOT
        self.n = 0
        self.valid = make_mp4(self.static / "generated" / f"p{project_id}" / "valid-src.mp4")

    async def seed_document(self, doc: dict) -> None:
        async with self.factory() as db:
            db.add(PrintfilmStudioCanvasDocument(project_id=self.pid, document=doc, document_version=1,
                                                 created_by=self.uid, updated_by=self.uid))
            await db.commit()

    async def load(self) -> tuple[dict, int]:
        async with self.factory() as db:
            row = await db.scalar(select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == self.pid))
            return dict(row.document), int(row.document_version)

    async def store(self, doc: dict) -> None:
        async with self.factory() as db:
            row = await db.scalar(select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == self.pid))
            row.document, row.document_version = doc, row.document_version + 1
            await db.commit()

    def artifact(self, kind: str = "valid") -> str:
        """產生一個獨立的產物檔並回傳 /static URL。"""
        self.n += 1
        dest = self.static / "generated" / f"p{self.pid}" / f"out-{self.n}.mp4"
        if kind == "valid":
            shutil.copyfile(self.valid, dest)
        else:
            make_corrupt_mp4(dest)
        return f"/static/generated/p{self.pid}/{dest.name}"

    async def new_task(self, *, status: str = "succeeded", url: str | None = None, register: bool = True,
                       binding: dict | None = None, shot: str = SHOT) -> int:
        """建立 production 影片 TaskRun；register=True 時同步在文件登記 pending（對齊 S3 派發契約）。"""
        doc, _ = await self.load()
        s = doc["production"]["shots"][shot]
        bind = binding or pw.build_production_payload(project_id=self.pid, shot_id=shot,
                                                      previs_sha256=s["previs"]["sha256"], storyboard_revision=s["revision"])
        async with self.factory() as db:
            task = TaskRun(domain="studio", task_type="tool_video", queue_type="video", status=status, requested_by=self.uid,
                           drama_project_id=self.pid, payload={"model_id": "wan2.1-local", "production": bind},
                           result_payload={"urls": [url or self.artifact()]} if status == "succeeded" else None)
            db.add(task)
            await db.commit()
            tid = int(task.id)
        if register:
            await self.register(tid, shot=shot)
        return tid

    async def register(self, tid: int, *, shot: str = SHOT) -> None:
        doc, _ = await self.load()
        s = doc["production"]["shots"][shot]
        new, _ = mark_video_pending(doc, project_id=self.pid, shot_id=shot, task_id=pw.production_task_id(tid),
                                    expected_previs_sha256=s["previs"]["sha256"], expected_storyboard_revision=s["revision"])
        await self.store(new)

    async def set_status(self, tid: int, status: str, **fields) -> None:
        async with self.factory() as db:
            task = await db.get(TaskRun, tid)
            task.status = status
            for k, v in fields.items():
                setattr(task, k, v)
            await db.commit()

    async def task(self, tid: int) -> TaskRun:
        async with self.factory() as db:
            return await db.get(TaskRun, tid)

    async def reconcile(self, tid: int | None = None, **kw) -> dict[int, str]:
        async with self.factory() as db:
            return await pw.reconcile_production_video_tasks(db, task_id=tid, limit=500, **kw)

    async def shot(self, shot: str = SHOT) -> dict:
        return (await self.load())[0]["production"]["shots"][shot]


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def env(request, tmp_path, monkeypatch):
    require_ffmpeg()
    url = _db_urls(tmp_path)[request.param]
    if url is None:
        if os.environ.get("REQUIRE_E2E_INFRA") == "1":
            pytest.fail("E2E_DATABASE_URL is required when REQUIRE_E2E_INFRA=1 (no silent PostgreSQL skip)")
        pytest.skip("E2E_DATABASE_URL not set; PostgreSQL scenario not run locally")
    import app.models_tasks  # noqa: F401
    from app.api.admin import router as _  # noqa: F401  載入全部 mapper
    from app.database import Base

    static = tmp_path / "static"
    monkeypatch.setattr(storage, "STATIC_ROOT", static)
    monkeypatch.setattr(storage, "GENERATED_ROOT", static / "generated")
    engine = create_async_engine(url, future=True)
    # 防止「PG 場景實際跑在 SQLite」：方言必須與參數一致。
    assert engine.dialect.name == {"sqlite": "sqlite", "postgres": "postgresql"}[request.param]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    monkeypatch.setattr(pw, "AsyncSessionLocal", factory)
    async with factory() as db:
        user = User(email=f"uni07-{os.urandom(5).hex()}@example.com", hashed_password="x", role="user")
        db.add(user)
        await db.flush()
        project = DramaProject(user_id=user.id, title="uni07")
        db.add(project)
        await db.commit()
        uid, pid = int(user.id), int(project.id)
    e = Env(tmp_path, factory, pid, uid)
    await e.seed_document(build_document(static / "generated" / f"p{pid}", project_id=pid))  # 專案目錄內的 previs（FP-HARDEN-PATHS）
    yield e
    await pw.drain_notifications()
    async with factory() as db:  # 共用 PG 庫：清掉本測試資料
        await db.execute(delete(TaskRun).where(TaskRun.requested_by == uid))
        await db.execute(delete(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == pid))
        await db.execute(delete(DramaProject).where(DramaProject.id == pid))
        await db.execute(delete(User).where(User.id == uid))
        await db.commit()
    await engine.dispose()


# 1. 正常 PASS：自動 QC 通過後寫回 Canvas
async def test_pass_writes_canvas_video_node_and_marks_task(env):
    tid = await env.new_task()
    _, v0 = await env.load()
    assert await env.reconcile(tid) == {tid: "written"}
    doc, v1 = await env.load()
    shot = doc["production"]["shots"][SHOT]
    assert v1 == v0 + 1
    assert shot["video"]["task_id"] == pw.production_task_id(tid) and shot["video"]["qc_status"] == "PASS"
    assert shot["video"]["probe"]["frame_decoded"] is True and len(shot["video"]["probe"]["sha256"]) == 64
    assert shot["video_task"]["status"] == "completed" and shot["video_task"]["artifact_sha256"] == shot["video"]["probe"]["sha256"]
    node = next(n for n in doc["nodes"] if n["id"] == f"video:{SHOT}")
    assert node["data"]["status"] == "completed" and node["data"]["qcStatus"] == "PASS"
    assert (await env.task(tid)).payload["production"]["writeback"] == "written"
    assert resume_production(doc)["qc_passed_shots"] == [SHOT]


# 2. QC FAIL：不回寫影片，保留產物與原因
async def test_qc_fail_keeps_artifact_and_never_fakes_completed(env):
    url = env.artifact("corrupt")
    tid = await env.new_task(url=url)
    assert await env.reconcile(tid) == {tid: "qc_failed"}
    doc, _ = await env.load()
    shot = doc["production"]["shots"][SHOT]
    assert not shot.get("video") and shot["video_task"]["status"] == "qc_failed"
    assert shot["video_task"]["error_type"] == "VIDEO_QC_FAILED" and shot["video_task"]["qc_report"]["passed"] is False
    assert not any(n["id"] == f"video:{SHOT}" for n in doc["nodes"])
    assert storage.local_path_from_url(url).is_file()
    assert resume_production(doc)["qc_failed_shots"] == [SHOT] and resume_production(doc)["completed_shots"] == []


async def test_missing_or_escaping_artifact_is_qc_failed(env):
    tid1 = await env.new_task(url="/static/generated/nope.mp4")
    assert (await env.reconcile(tid1))[tid1] == "qc_failed"
    shot = await env.shot()
    assert shot["video_task"]["error_type"] == "ARTIFACT_MISSING" and not shot.get("video")
    outside = env.tmp / "outside.mp4"
    shutil.copyfile(env.valid, outside)
    assert pw._resolve_artifact(f"/static/../{outside.name}", env.pid) is None


# 3. 同一 task_id 事件重複送達
async def test_duplicate_task_event_is_idempotent(env):
    tid = await env.new_task()
    assert (await env.reconcile(tid))[tid] == "written"
    doc1, v1 = await env.load()
    for _ in range(3):
        assert (await env.reconcile(tid))[tid] == "already_done"
    doc2, v2 = await env.load()
    assert v2 == v1 and doc2 == doc1 and not doc2["production"]["shots"][SHOT].get("video_history")


# 4. 同 Shot 重複派發：未登記的第二個任務不得寫入
async def test_duplicate_dispatch_unregistered_second_task_rejected(env):
    first = await env.new_task()
    second = await env.new_task(register=False)  # 繞過登記的第二個任務
    assert (await env.reconcile(second))[second] == "rejected_stale"
    assert not (await env.shot()).get("video")
    assert (await env.reconcile(first))[first] == "written"
    assert (await env.shot())["video"]["task_id"] == pw.production_task_id(first)
    _, v = await env.load()
    assert (await env.reconcile(second))[second] == "already_done" and (await env.load())[1] == v


# 5. 舊 Previs SHA
async def test_old_previs_sha_rejected(env):
    tid = await env.new_task()
    doc, _ = await env.load()
    doc, _ = render_previs_3d(doc, project_id=env.pid, shot_id=SHOT, scene_spec={"camera": {"yaw": 80.0}},
                              output_dir=env.static / "generated" / f"p{env.pid}" / "previs")
    await env.store(doc)
    _, v = await env.load()
    assert (await env.reconcile(tid))[tid] == "rejected_stale"
    shot = await env.shot()
    assert not shot.get("video") and shot["video_task"]["status"] == "stale" and (await env.load())[1] == v
    # 綁定與已登記 SHA 不一致（payload 被竄改）同樣拒收
    forged = pw.build_production_payload(project_id=env.pid, shot_id=SHOT, previs_sha256="f" * 64,
                                         storyboard_revision=shot["revision"])
    tid2 = await env.new_task(binding=forged, register=False)
    assert (await env.reconcile(tid2))[tid2] == "rejected_stale" and not (await env.shot()).get("video")


# 6. 舊 storyboard revision
async def test_old_storyboard_revision_rejected(env):
    tid = await env.new_task()
    doc, _ = await env.load()
    doc, _ = regenerate_shot(doc, project_id=env.pid, shot_id=SHOT)
    doc, _ = render_previs_3d(doc, project_id=env.pid, shot_id=SHOT, output_dir=env.static / "generated" / f"p{env.pid}" / "previs")
    await env.store(doc)
    assert (await env.reconcile(tid))[tid] == "rejected_stale"
    assert not (await env.shot()).get("video")


# 7 + 13. 任務已完成但 DB 未回寫（事件遺失）／產物存在但狀態仍 pending：週期補償接手
async def test_completed_but_not_written_recovered_by_periodic_scan(env):
    tid = await env.new_task()  # 未呼叫任何通知（等同事件遺失）
    assert (await env.shot())["video_task"]["status"] == "pending" and not (await env.shot()).get("video")
    assert (await env.reconcile())[tid] == "written"  # 無 task_id 的掃描模式 = scheduler 補償
    assert (await env.shot())["video"]["task_id"] == pw.production_task_id(tid)


async def test_artifact_exists_but_task_not_terminal_is_not_trusted(env):
    tid = await env.new_task(status="succeeded")
    await env.set_status(tid, "running")  # 產物檔已在磁碟，但任務尚未終態
    assert (await env.reconcile(tid))[tid] == "not_terminal" and (await env.reconcile()).get(tid) is None
    assert not (await env.shot()).get("video")
    await env.set_status(tid, "succeeded")
    assert (await env.reconcile())[tid] == "written"


# 8. 回寫中重啟（Worker 被終止於計算途中）：未留下半套狀態，重啟後由補償完成
async def test_restart_mid_writeback_recovers_without_partial_state(env, monkeypatch):
    tid = await env.new_task()
    _, v0 = await env.load()
    real = pw._compute_new_document

    async def _killed(*_a, **_k):
        raise asyncio.CancelledError()

    monkeypatch.setattr(pw, "_compute_new_document", _killed)
    with pytest.raises(asyncio.CancelledError):
        await env.reconcile(tid)
    assert (await env.load())[1] == v0 and not (await env.shot()).get("video")
    assert (await env.task(tid)).payload["production"].get("writeback") is None
    monkeypatch.setattr(pw, "_compute_new_document", real)  # 「重啟」後的新程序
    assert (await env.reconcile())[tid] == "written"
    assert (await env.load())[1] == v0 + 1


# 9. PG 交易失敗：文件 CAS 與 TaskRun 標記同交易，失敗整體回滾；之後由補償恢復
async def test_commit_failure_rolls_back_both_and_recovers(env, monkeypatch):
    tid = await env.new_task()
    _, v0 = await env.load()
    real_commit, calls = pw._commit, {"n": 0}

    async def _flaky(db):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated commit failure")
        await real_commit(db)

    monkeypatch.setattr(pw, "_commit", _flaky)
    assert (await env.reconcile(tid))[tid] == "error"
    doc, v1 = await env.load()
    assert v1 == v0 and not doc["production"]["shots"][SHOT].get("video")  # 文件寫入隨交易回滾
    prod = (await env.task(tid)).payload["production"]
    assert prod.get("writeback") is None and prod["writeback_attempts"] == 1  # 仍待處理 + 記錄嘗試次數
    assert (await env.reconcile())[tid] == "written"  # 下一輪補償完成
    assert (await env.load())[1] == v0 + 1 and (await env.shot())["video"]["qc_status"] == "PASS"


# 10. 使用者取消
async def test_user_cancel_marks_cancelled_without_video(env):
    tid = await env.new_task(status="cancelled")
    assert (await env.reconcile(tid))[tid] == "cancelled"
    shot = await env.shot()
    assert shot["video_task"]["status"] == "cancelled" and not shot.get("video")
    # 取消後可重新派發新任務
    tid2 = await env.new_task()
    assert (await env.reconcile(tid2))[tid2] == "written"


# 11. Worker 異常退出
async def test_worker_abnormal_exit_failed_state_and_running_untouched(env):
    tid = await env.new_task(status="running")
    _, v0 = await env.load()
    assert (await env.reconcile(tid))[tid] == "not_terminal" and (await env.load())[1] == v0  # 尚未被回收：不動
    await env.set_status(tid, "failed", error_code="WorkerLost", error_message="worker exited abnormally")  # 孤兒回收後
    assert (await env.reconcile())[tid] == "failed"
    shot = await env.shot()
    assert shot["video_task"]["status"] == "failed" and shot["video_task"]["error_type"] == "WorkerLost"
    assert not shot.get("video")


# 12. 兩個 Worker 同時處理同 Shot
async def test_two_workers_racing_same_task_single_write(env):
    tid = await env.new_task()
    _, v0 = await env.load()
    r = await asyncio.gather(env.reconcile(tid), env.reconcile(tid))
    outcomes = sorted(next(iter(x.values())) for x in r)
    assert set(outcomes) <= {"written", "skipped", "already_done"} and "written" in outcomes
    doc, v1 = await env.load()
    assert v1 == v0 + 1 and doc["production"]["shots"][SHOT]["video"]["task_id"] == pw.production_task_id(tid)
    assert not doc["production"]["shots"][SHOT].get("video_history")


async def test_two_workers_racing_two_tasks_same_shot_only_registered_wins(env):
    a = await env.new_task()
    b = await env.new_task(register=False)
    await asyncio.gather(env.reconcile(a), env.reconcile(b))
    shot = await env.shot()
    assert shot["video"]["task_id"] == pw.production_task_id(a) and not shot.get("video_history")
    assert (await env.task(b)).payload["production"]["writeback"] == "rejected_stale"


# 14. 晚到的舊任務不可覆蓋新版本
async def test_late_old_task_cannot_overwrite_new_video(env):
    old = await env.new_task()
    assert (await env.reconcile(old))[old] == "written"
    doc, _ = await env.load()
    doc, _ = regenerate_shot(doc, project_id=env.pid, shot_id=SHOT)
    doc, _ = render_previs_3d(doc, project_id=env.pid, shot_id=SHOT, output_dir=env.static / "generated" / f"p{env.pid}" / "previs")
    await env.store(doc)
    new = await env.new_task(url=env.artifact())
    assert (await env.reconcile(new))[new] == "written"
    before, v = await env.load()
    # 舊任務「晚到重送」：清除其處理標記後再次回寫，必須被拒絕且文件不變
    async with env.factory() as db:
        t = await db.get(TaskRun, old)
        t.payload = {**t.payload, "production": {k: x for k, x in t.payload["production"].items() if k != "writeback"}}
        await db.commit()
    assert (await env.reconcile(old))[old] == "rejected_stale"
    after, v2 = await env.load()
    assert after == before and v2 == v
    assert after["production"]["shots"][SHOT]["video"]["task_id"] == pw.production_task_id(new)


# 15. 重複 reconcile 無副作用
async def test_repeated_reconcile_has_no_side_effects(env):
    tids = [await env.new_task(), await env.new_task(url=env.artifact("corrupt"), register=False)]
    await env.reconcile()
    base_doc, base_v = await env.load()
    marks = [(await env.task(t)).payload for t in tids]
    for _ in range(3):
        assert not {k: v for k, v in (await env.reconcile()).items() if k in tids}
    assert (await env.load()) == (base_doc, base_v)
    assert [(await env.task(t)).payload for t in tids] == marks


# 通知掛點：事件路徑即時回寫；通知失敗不影響任務收尾
async def test_notify_hook_writes_back_and_never_raises(env, monkeypatch):
    tid = await env.new_task()
    await pw.notify_production_task_finished(await env.task(tid))
    await pw.drain_notifications()
    assert (await env.shot())["video"]["task_id"] == pw.production_task_id(tid)

    from app.services.tasks import executor

    class _Plain:  # 非 production 任務：立即返回、不排程
        id, domain, task_type, payload = 1, "drama", "fragment_video", {}

    await pw.notify_production_task_finished(_Plain())
    assert not pw._background

    async def _boom(_task):
        raise RuntimeError("notify exploded")

    monkeypatch.setattr(pw, "notify_production_task_finished", _boom)
    await executor._notify_production(await env.task(tid))  # 不得拋出


# 真實 executor 收尾路徑：_complete_task / _fail_task 之後自動觸發回寫（不經手動 reconcile）
async def test_executor_finalizers_trigger_automatic_writeback(env):
    from app.services.tasks import executor
    from app.services.tasks.service import get_task_for_runtime

    ok = await env.new_task(status="running")
    async with env.factory() as db:
        task = await get_task_for_runtime(db, ok)
        await executor._complete_task(db, task, {"urls": [env.artifact()], "status": "succeeded"})
    await pw.drain_notifications()
    assert (await env.shot())["video"]["task_id"] == pw.production_task_id(ok)
    assert (await env.task(ok)).status == "succeeded"

    doc, _ = await env.load()
    doc, _ = regenerate_shot(doc, project_id=env.pid, shot_id=SHOT)
    doc, _ = render_previs_3d(doc, project_id=env.pid, shot_id=SHOT, output_dir=env.static / "generated" / f"p{env.pid}" / "previs")
    await env.store(doc)
    bad = await env.new_task(status="running")
    async with env.factory() as db:
        task = await get_task_for_runtime(db, bad)
        await executor._fail_task(db, task, RuntimeError("engine crashed"))
    await pw.drain_notifications()
    shot = await env.shot()
    assert shot["video_task"]["status"] == "failed" and shot["video_task"]["error_type"] == "RuntimeError"
    assert (await env.task(bad)).status == "failed"


# 真實 scheduler._tick 內的補償：事件遺失時不需任何手動呼叫即回寫（沿用既有 scheduler，無第二套）
async def test_scheduler_tick_performs_periodic_compensation(env, monkeypatch):
    from app.services.tasks import scheduler

    monkeypatch.setattr(scheduler, "AsyncSessionLocal", env.factory)
    tid = await env.new_task()
    await scheduler._tick()
    assert (await env.shot())["video"]["task_id"] == pw.production_task_id(tid)
    assert (await env.task(tid)).payload["production"]["writeback"] == "written"
