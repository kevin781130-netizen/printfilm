"""Director endpoints over the existing workflow and local media services."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Sequence

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import blocking, director_workflow as workflow
from app.database import get_db
from app.deps import get_current_user
from app.services import director_absorb_media as media
from app.services import director_refs, director_state, tela_serve_client as tela
from app.services.storage import STATIC_ROOT

router = APIRouter(prefix="/director-workflow", tags=["director-workflow"])
logger = logging.getLogger(__name__)
_batch_lock = threading.Lock()
_batch_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="director-batch")
_batch_jobs: dict[str, tuple[int, int, dict[str, Any]]] = {}
_actor_lock = threading.Lock()
# W4201：可注入的對嘴精修 runner——讀成片＋台詞 wav，寫回成片；未安裝時 None（端點回 503 中文提示）。
_LIPSYNC_RUNNER: Callable[[Path, Sequence[Path]], Path] | None = None


class LipsyncShotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_no: int = Field(ge=1, le=200)
    confirm_gpu: bool = False


@router.post("/lipsync-shot/{project_id}")
async def lipsync_shot(project_id: int, body: LipsyncShotIn, user: Any = Depends(get_current_user),
                       db: AsyncSession = Depends(get_db)):
    """真實導演台單鏡對嘴精修：驗 owner＋confirm_gpu，讀 shot_NNN.mp4 與 audio/shot_NNN_role*.wav，
    呼叫可注入 _LIPSYNC_RUNNER；W4205：無台詞 wav 直接回 400；runner 結果須存在且非空，
    驗證後才原子覆寫成片（失敗不留半套）；未裝 runner 回 503 中文提示（不假裝成功）。"""
    await workflow._authorize(user, db, project_id)
    if not body.confirm_gpu:
        raise HTTPException(400, "對嘴精修需要 confirm_gpu=true")
    root = STATIC_ROOT.resolve()
    video = director_state.resolve_shot_path(root, project_id, body.shot_no)
    if not video.is_file():
        raise HTTPException(409, f"鏡 {body.shot_no} 尚未有成片，無法對嘴精修。")
    audio_dir = director_state.project_dir(root, project_id) / "audio"
    audios = sorted(audio_dir.glob(f"shot_{body.shot_no:03d}_role*.wav"))
    if not audios:
        raise HTTPException(400, f"鏡 {body.shot_no} 沒有任何台詞語音（audio/shot_{body.shot_no:03d}_role*.wav 為空），無法對嘴精修。")
    if _LIPSYNC_RUNNER is None:
        raise HTTPException(503, "對嘴精修服務尚未接線（未安裝 runner）；請稍後再試或聯絡管理員。")
    # W4209：呼叫 runner 前先把正式成片複製進臨時目錄的隔離副本，只把副本路徑交給 runner——
    # runner 失敗或把輸出截成 0 bytes 絕不會毀掉原正式成片；驗證輸出非空後才原子替換正式成片。
    with tempfile.TemporaryDirectory(prefix="lipsync_shot_") as workdir:
        isolated = Path(workdir) / video.name
        shutil.copyfile(video, isolated)
        try:
            refined = Path(await run_in_threadpool(_LIPSYNC_RUNNER, isolated, audios))
        except Exception:
            logger.exception("Lipsync shot %s of project %s failed", body.shot_no, project_id)
            raise HTTPException(502, "對嘴精修處理失敗。") from None
        if not refined.is_file() or refined.stat().st_size == 0:
            raise HTTPException(502, "對嘴精修結果不存在或為空，成片未被覆寫。")
        staged = video.with_name(video.name + ".lipsync.tmp")
        try:
            shutil.copyfile(refined, staged)
            os.replace(staged, video)
        except OSError:
            logger.exception("Lipsync shot %s of project %s publish failed", body.shot_no, project_id)
            raise HTTPException(502, "對嘴精修寫回成片失敗。") from None
        finally:
            staged.unlink(missing_ok=True)
    return {"shot_no": body.shot_no, "audio_count": len(audios),
            "url": f"{director_state._URL.format(pid=int(project_id))}/shot_{body.shot_no:03d}.mp4"}


class MvAnalyzeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_url: str = Field(min_length=1, max_length=2048)
    bpm_hint: float | None = Field(default=None, ge=30, le=300)


def _local_ref(url: str) -> str:
    try:
        return director_refs.resolve_static_ref(url, STATIC_ROOT)
    except (ValueError, OSError, RuntimeError) as exc:
        raise HTTPException(400, "Invalid or missing static media reference") from exc


@router.post("/mv-analyze")
async def mv_analyze(body: MvAnalyzeIn, user: Any = Depends(get_current_user)):
    path = _local_ref(body.audio_url)
    try:
        return await run_in_threadpool(media.analyze_audio, path, body.bpm_hint)
    except media.MediaUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, "Audio duration could not be read") from exc


_batch_transports: dict[str, Any] = {}


def _engine_unavailable(exc: BaseException) -> bool:
    import httpx

    return isinstance(exc, (httpx.TransportError, ConnectionError, FileNotFoundError, PermissionError))


def _run_batch(job_id, root, project_id, plans, transport):
    with _batch_lock:
        job = _batch_jobs[job_id][2]
        if job["status"] == "cancelled":  # W4453：排隊時就被取消，永不開跑
            _batch_transports.pop(job_id, None)
            return
        job["status"] = "running"
    try:
        for plan in plans:
            with _batch_lock:
                if job["cancel_requested"]:
                    break
                job["current_shot"] = plan.shot_no
            data = tela.render_shot(transport, plan)
            url = director_state.save_shot(root, project_id, plan.shot_no, data)
            with _batch_lock:
                job["results"].append({"shot_no": plan.shot_no, "url": url})
                job["completed"] += 1
    except Exception as exc:
        with _batch_lock:
            cancelled = job["cancel_requested"] and isinstance(exc, tela.TelaCancelled)
        if cancelled:
            with _batch_lock:
                job.update(status="cancelled", current_shot=None)
        else:
            logger.exception("Director batch %s failed", job_id)
            with _batch_lock:
                job.update(status="failed", error=f"Shot {job['current_shot']} failed",
                           error_code="engine_unavailable" if _engine_unavailable(exc) else "render_failed")
    else:
        with _batch_lock:
            if job["cancel_requested"]:
                job.update(status="cancelled", current_shot=None)
            else:
                job.update(status="done", current_shot=None)
    finally:
        with _batch_lock:
            _batch_transports.pop(job_id, None)


@router.post("/batch-render/{project_id}", status_code=202)
async def batch_render(project_id: int, body: workflow.PlanIn, user: Any = Depends(get_current_user),
                       db: AsyncSession = Depends(get_db)):
    await workflow._authorize(user, db, project_id)
    if not body.confirm_gpu:
        raise HTTPException(400, "Batch rendering requires confirm_gpu=true")
    if body.project_id not in (None, project_id):
        raise HTTPException(400, "Project ID does not match the route")
    plans = sorted(workflow._plans(body), key=lambda item: item.shot_no)
    if len({plan.shot_no for plan in plans}) != len(plans):
        raise HTTPException(400, "Duplicate shot numbers")
    transport = workflow._client_factory()
    root = STATIC_ROOT.resolve()
    job_id = uuid.uuid4().hex
    queued = {"job_id": job_id, "status": "queued", "total": len(plans), "completed": 0,
              "current_shot": None, "results": [], "error": None, "error_code": None,
              "cancel_requested": False}
    with _batch_lock:
        if sum(row[2]["status"] in ("queued", "running") for row in _batch_jobs.values()) >= 8:
            raise HTTPException(429, "Batch queue is full")
        if len(_batch_jobs) >= 128:
            oldest = next(key for key, row in _batch_jobs.items() if row[2]["status"] in ("done", "failed", "cancelled"))
            del _batch_jobs[oldest]
        _batch_jobs[job_id] = (user.id, project_id, deepcopy(queued))
        _batch_transports[job_id] = transport
        _batch_worker.submit(_run_batch, job_id, root, project_id, plans, transport)
    return queued


@router.post("/batch-cancel/{job_id}")
async def batch_cancel(job_id: str, user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """W4453：取消批次。排隊中＝立即 cancelled；進行中＝標記取消、中止引擎子行程，目前鏡不入庫、已完成的鏡頭保留、
    後續鏡頭不再開跑；已結束的批次原樣回傳（冪等）。
    限制（W4469 補揭露）：HTTP/tela-serve 模式引擎端無取消 API，已送出的那一鏡仍會跑完（取消只影響後續鏡與輪詢中止）；
    只有 CLI 模式會殺 tela 子行程。"""
    with _batch_lock:
        row = _batch_jobs.get(job_id)
        if row is None or row[0] != user.id:
            raise HTTPException(404, "Batch job not found")
        project_id = row[1]
    await workflow._authorize(user, db, project_id)
    transport = None
    with _batch_lock:
        job = row[2]
        if job["status"] in ("queued", "running"):
            job["cancel_requested"] = True
            if job["status"] == "queued":
                job.update(status="cancelled", current_shot=None)
            else:
                transport = _batch_transports.get(job_id)
        snapshot = deepcopy(job)
    cancel = getattr(transport, "cancel", None)
    if callable(cancel):
        try:
            await run_in_threadpool(cancel)
        except Exception:  # 取消只是盡力中止；旗標已設，批次會在目前鏡結束後停止
            logger.exception("Director batch %s transport cancel failed", job_id)
    return snapshot


@router.get("/batch-status/{job_id}")
async def batch_status(job_id: str, user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    with _batch_lock:
        row = _batch_jobs.get(job_id)
        if row is None or row[0] != user.id:
            raise HTTPException(404, "Batch job not found")
        project_id, snapshot = row[1], deepcopy(row[2])
    await workflow._authorize(user, db, project_id)
    return snapshot


class ActorIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    voice: str = Field(default="", max_length=128)
    head_url: str = Field(min_length=1, max_length=2048)
    sheet_url: str = Field(min_length=1, max_length=2048)


def _actors(path):
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream)
    except FileNotFoundError:
        return {}


def _actor_store(user_id, *, actor=None, delete_id=None):
    target = STATIC_ROOT / "actor_library" / "actors.json"
    with _actor_lock:
        records = _actors(target)
        own = records.get(str(user_id), [])
        if actor is None and delete_id is None:
            return own
        if delete_id is not None:
            updated = [item for item in own if item["id"] != delete_id]
            if len(updated) == len(own):
                raise HTTPException(404, "Actor not found")
        else:
            if len(own) >= 200:
                raise HTTPException(409, "Actor library is full")
            updated = [*own, actor]
        if updated:
            records[str(user_id)] = updated
        else:
            records.pop(str(user_id), None)
        director_state.write_atomic(target, json.dumps(records, ensure_ascii=False).encode("utf-8"))
        return actor


@router.get("/actor-library")
async def list_actors(user: Any = Depends(get_current_user)):
    return await run_in_threadpool(_actor_store, user.id)


@router.post("/actor-library", status_code=201)
async def save_actor(body: ActorIn, user: Any = Depends(get_current_user)):
    _local_ref(body.head_url)
    _local_ref(body.sheet_url)
    actor = {"id": uuid.uuid4().hex, **body.model_dump()}
    return await run_in_threadpool(_actor_store, user.id, actor=actor)


@router.delete("/actor-library/{actor_id}", status_code=204)
async def delete_actor(actor_id: str, user: Any = Depends(get_current_user)):
    await run_in_threadpool(_actor_store, user.id, delete_id=actor_id)
    return Response(status_code=204)


@router.post("/export-master/{project_id}")
async def export_master(project_id: int, user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await workflow._authorize(user, db, project_id)
    try:
        return await run_in_threadpool(media.export_master, STATIC_ROOT.resolve(), project_id)
    except media.MediaUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/blocking-clips/{project_id}")
async def blocking_clips(project_id: int, user: Any = Depends(get_current_user), db: AsyncSession = Depends(get_db), shot_no: int | None = None):
    await workflow._authorize(user, db, project_id)
    source = blocking.get_service().project_root(project_id)
    return await run_in_threadpool(media.blocking_clips, STATIC_ROOT.resolve(), project_id, source, shot_no)



def _open_folder(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))
    else:
        subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


_OPEN_FOLDER = _open_folder


def _open_project_output(project_id: int) -> Path:
    root = STATIC_ROOT.resolve()
    expected = director_state.project_dir(root, project_id)
    folder = expected.resolve()
    if not folder.is_relative_to(root) or folder != expected:
        raise HTTPException(status_code=400, detail="專案輸出資料夾路徑無效。")
    folder.mkdir(parents=True, exist_ok=True)
    if folder.resolve() != folder:
        raise HTTPException(status_code=400, detail="專案輸出資料夾路徑無效。")
    _OPEN_FOLDER(folder)
    return folder


@router.post("/open-output-folder/{project_id}")
async def open_output_folder(project_id: int, user: Any = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    await workflow._authorize(user, db, project_id)
    try:
        folder = await run_in_threadpool(_open_project_output, project_id)
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="無法開啟輸出資料夾，請確認檔案總管可用後再試。") from exc
    return {"ok": True, "path": str(folder)}
