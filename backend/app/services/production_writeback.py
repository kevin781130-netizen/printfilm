"""Stage 4 自動 QC 與 Canvas 回寫（薄層，沿用既有 TaskRuntime 掛點）。

Production Task Contract（S3 派發必須沿用，本模組只消費不派發）：
  * TaskRun：domain="studio"、task_type="tool_video"、drama_project_id=<project_id>。
  * TaskRun.payload["production"] = {project_id:int, shot_id:str, previs_sha256:str, storyboard_revision:int}
    （`build_production_payload` 產生；`production_binding` 驗證）。
  * 文件內任務識別 shot["video_task"]["task_id"] == f"task-{TaskRun.id}"（`production_task_id`），
    並於派發前由 `mark_video_pending` 登記。
  * 計費歸屬：Billing Owner = Project Owner、Operator = 認證使用者（由 S3 派發端負責，本模組不介入計費）。

回寫流程：任務進入終態（succeeded/failed/cancelled）→ 讀取已登記的 Shot 任務 → 成功時確認 Artifact 存在並走
`record_video_output(strict=True)`（ffprobe／首幀解碼／SHA256／Previs SHA／分鏡修訂／既有 Shot QC，PASS 才寫入）
→ 以文件版本 CAS 與 TaskRun 完成標記在**同一交易**內提交。事件遺失、程序重啟、回寫中斷由 scheduler 週期補償接手。
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import AsyncSessionLocal
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.models_tasks import TaskRun
from app.printfilm_studio.canvas.codec import decode_canvas_document
from app.printfilm_studio.project_paths import ProjectPathError, resolve_project_reference
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    mark_video_failed,
    record_video_output,
)
from app.services import storage

logger = logging.getLogger("app.services.production_writeback")

PRODUCTION_KEY = "production"
TERMINAL_TASK_STATUSES = ("succeeded", "failed", "cancelled")
MAX_ATTEMPTS = 20  # 連續例外超過此次數即放棄，避免對壞資料每個 tick 重跑 ffprobe
CAS_RETRIES = 3

# 版本／任務已被取代：文件完全不動，只標記該 TaskRun 已處理。
_STALE_CODES = frozenset({"STALE_VIDEO_OUTPUT", "STALE_VIDEO_TASK", "PROJECT_MISMATCH", "SHOT_NOT_FOUND", "INVALID_SHOT_ID"})
# 影片本身或其綁定 Artifact 驗證失敗：持久化為 qc_failed（不寫入正式影片）。
_QC_CODES = frozenset({
    "VIDEO_QC_FAILED", "VIDEO_QC_NOT_PASSED", "PREVIS_REQUIRED", "PREVIS_ARTIFACT_MISMATCH", "INCOMPLETE_BINDING",
})

_background: set[asyncio.Task] = set()


def production_task_id(task_run_id: int) -> str:
    """文件內使用的任務識別（與 studio ToolRun.task_id 同格式）。"""
    return f"task-{int(task_run_id)}"


def build_production_payload(
    *, project_id: int, shot_id: str, previs_sha256: str, storyboard_revision: int
) -> dict[str, Any]:
    """產生 TaskRun.payload["production"]（供 S3 派發端使用）。"""
    return {
        "project_id": int(project_id),
        "shot_id": str(shot_id),
        "previs_sha256": str(previs_sha256),
        "storyboard_revision": int(storyboard_revision),
    }


def production_binding(task: Any) -> dict[str, Any] | None:
    """回傳通過基本型別驗證的 production 綁定；非 production 任務或格式不符回傳 None（不碰資料庫）。"""
    if getattr(task, "domain", None) != "studio" or getattr(task, "task_type", None) != "tool_video":
        return None
    payload = getattr(task, "payload", None)
    raw = payload.get(PRODUCTION_KEY) if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return None
    try:
        project_id = int(raw["project_id"])
        revision = int(raw["storyboard_revision"])
    except (KeyError, TypeError, ValueError):
        return None
    shot_id, sha = raw.get("shot_id"), raw.get("previs_sha256")
    if not isinstance(shot_id, str) or not shot_id or not isinstance(sha, str) or not sha:
        return None
    return {**raw, "project_id": project_id, "shot_id": shot_id, "previs_sha256": sha, "storyboard_revision": revision}


async def _commit(db: AsyncSession) -> None:
    """單一提交點（文件 CAS 與 TaskRun 標記共用同一交易）；測試以此注入交易中斷。"""
    await db.commit()


async def _safe_rollback(db: AsyncSession) -> None:
    try:
        await db.rollback()
    except Exception:  # noqa: BLE001
        logger.exception("production writeback rollback failed")


def _owner_output_roots(owner_user_id: int | None) -> tuple[Path, ...]:
    """生成引擎把成片寫在 ``generated/p0/tools/u{owner}``（任務擁有者的輸出目錄）；只信任該擁有者自己的目錄。"""
    if owner_user_id is None:
        return ()
    return (Path(storage.GENERATED_ROOT) / "p0" / "tools" / f"u{int(owner_user_id)}",)


def _resolve_artifact(url: Any, project_id: int, owner_user_id: int | None = None) -> Path | None:
    """把任務結果 URL 解析為本機、確實存在的一般檔案；否則回傳 None。

    只接受：目前專案媒體目錄（``generated/p{id}``）或任務擁有者自己的生成輸出目錄。
    經 project_paths 檢查（逐層 lstat 拒絕符號連結／junction、編碼／穿越／file:// 變體一律拒絕）；
    他專案檔案、他人輸出目錄、外部 URL 一律回傳 None，不區分原因。
    """
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        return resolve_project_reference(project_id, url.strip(), extra_roots=_owner_output_roots(owner_user_id))
    except ProjectPathError:
        return None


def _mark(task: TaskRun, outcome: str, **extra: Any) -> None:
    """在 TaskRun.payload 記錄已處理結果（重新賦值 dict 以觸發 JSON 變更偵測）。"""
    payload = dict(task.payload or {})
    prod = dict(payload.get(PRODUCTION_KEY) or {})
    prod["writeback"] = outcome
    prod.update(extra)
    payload[PRODUCTION_KEY] = prod
    task.payload = payload


async def _load_document(db: AsyncSession, project_id: int) -> PrintfilmStudioCanvasDocument | None:
    return await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project_id)
    )


async def _compute_new_document(
    task: TaskRun, binding: dict[str, Any], document: dict[str, Any]
) -> tuple[dict[str, Any] | None, str]:
    """依任務終態計算新文件；回傳 (新文件或 None=不需變更, 處理結果標記)。"""
    project_id, shot_id = binding["project_id"], binding["shot_id"]
    tid = production_task_id(task.id)
    try:
        if task.status == "succeeded":
            urls = (task.result_payload or {}).get("urls") or []
            url = urls[0] if urls else ""
            path = _resolve_artifact(url, project_id, task.requested_by)
            if path is None:
                new_doc, _ = mark_video_failed(
                    document, project_id=project_id, shot_id=shot_id, task_id=tid, status="qc_failed",
                    error_type="ARTIFACT_MISSING",
                    error_message="video artifact is missing or not a local file inside the current project",
                )
                return new_doc, "qc_failed"
            try:
                # ffprobe／首幀解碼為阻塞子程序：放到執行緒，不卡事件迴圈與 scheduler tick。
                new_doc, _ = await asyncio.to_thread(
                    record_video_output,
                    document,
                    project_id=project_id,
                    shot_id=shot_id,
                    task_id=tid,
                    output_url=str(url),
                    model_id=str((task.payload or {}).get("model_id") or ""),
                    media_path=path,
                    expected_previs_sha256=binding["previs_sha256"],
                    expected_storyboard_revision=binding["storyboard_revision"],
                    strict=True,
                    trusted_roots=_owner_output_roots(task.requested_by),
                )
                return new_doc, "written"
            except ProductionPipelineError as exc:
                if exc.code in _STALE_CODES:
                    return None, "rejected_stale"
                if exc.code not in _QC_CODES:
                    raise
                new_doc, _ = mark_video_failed(
                    document, project_id=project_id, shot_id=shot_id, task_id=tid, status="qc_failed",
                    error_type=exc.code, error_message=str(exc), qc_report=exc.details.get("qc_report"),
                )
                return new_doc, "qc_failed"
        status = "cancelled" if task.status == "cancelled" else "failed"
        new_doc, _ = mark_video_failed(
            document, project_id=project_id, shot_id=shot_id, task_id=tid, status=status,
            error_type=str(task.error_code or status), error_message=str(task.error_message or status),
        )
        return new_doc, status
    except ProductionPipelineError as exc:
        if exc.code in _STALE_CODES:
            return None, "rejected_stale"
        raise


async def _reconcile_inner(db: AsyncSession, task_id: int) -> str:
    for _ in range(CAS_RETRIES):
        # 行鎖：兩個 Worker 同時處理同一任務時，後到者直接略過（SQLite 無行鎖，靠下方版本 CAS 保證單一寫入）。
        task = await db.scalar(select(TaskRun).where(TaskRun.id == task_id).with_for_update(skip_locked=True))
        if task is None:
            await _safe_rollback(db)
            return "skipped"
        if task.status not in TERMINAL_TASK_STATUSES:
            await _safe_rollback(db)
            return "not_terminal"
        binding = production_binding(task)
        if binding is None:
            await _safe_rollback(db)
            return "not_production"
        if (task.payload or {}).get(PRODUCTION_KEY, {}).get("writeback"):
            await _safe_rollback(db)
            return "already_done"
        # S3 派發契約：task_id／billing_owner_id 若存在，必須與 TaskRun 本身一致（防竄改或錯綁）。
        if (
            task.drama_project_id != binding["project_id"]
            or binding.get("task_id") not in (None, production_task_id(task.id))
            or binding.get("billing_owner_id") not in (None, task.requested_by)
        ):
            _mark(task, "invalid_binding")
            await _commit(db)
            return "invalid_binding"
        row = await _load_document(db, binding["project_id"])
        if row is None:
            _mark(task, "orphaned")
            await _commit(db)
            return "orphaned"

        document, version = dict(row.document or {}), int(row.document_version)
        new_doc, outcome = await _compute_new_document(task, binding, document)
        if new_doc is not None and new_doc != decode_canvas_document(document):
            saved = await db.scalar(
                update(PrintfilmStudioCanvasDocument)
                .where(
                    PrintfilmStudioCanvasDocument.id == row.id,
                    PrintfilmStudioCanvasDocument.document_version == version,
                )
                .values(document=new_doc, document_version=version + 1, updated_by=task.requested_by)
                .returning(PrintfilmStudioCanvasDocument.id)
                .execution_options(synchronize_session=False)
            )
            if saved is None:
                await _safe_rollback(db)  # 文件被他人更新：重新載入後重試
                continue
        _mark(task, outcome)
        await _commit(db)
        return outcome
    raise RuntimeError("canvas document version conflict persisted across retries")


async def _bump_attempts(db: AsyncSession, task_id: int, error: BaseException | None = None) -> None:
    """例外時累計嘗試次數；超過上限標記 giveup（不再重試，保留日誌供人工處理）。"""
    try:
        task = await db.scalar(select(TaskRun).where(TaskRun.id == task_id))
        if task is None:
            return
        prod = (task.payload or {}).get(PRODUCTION_KEY) or {}
        attempts = int(prod.get("writeback_attempts") or 0) + 1
        reason = f"{type(error).__name__}: {error}"[:300] if error is not None else prod.get("writeback_error")
        if attempts >= MAX_ATTEMPTS:
            _mark(task, "giveup", writeback_attempts=attempts, writeback_error=reason)
            logger.error("production writeback gave up task_id=%s after %s attempts", task_id, attempts)
        else:
            payload = dict(task.payload or {})
            payload[PRODUCTION_KEY] = {**prod, "writeback_attempts": attempts, "writeback_error": reason}
            task.payload = payload
        await db.commit()
    except Exception:  # noqa: BLE001
        await _safe_rollback(db)
        logger.exception("production writeback attempt bookkeeping failed task_id=%s", task_id)


async def reconcile_one_production_video_task(db: AsyncSession, task_id: int) -> str:
    """處理單一任務；例外只計次並回傳 "error"，取消則回滾後原樣拋出。"""
    try:
        return await _reconcile_inner(db, int(task_id))
    except asyncio.CancelledError:
        await _safe_rollback(db)
        raise
    except Exception as exc:  # noqa: BLE001
        await _safe_rollback(db)
        logger.exception("production writeback failed task_id=%s", task_id)
        await _bump_attempts(db, int(task_id), exc)
        return "error"


async def reconcile_production_video_tasks(
    db: AsyncSession, task_id: int | None = None, *, limit: int = 5
) -> dict[int, str]:
    """回寫已進入終態、尚未處理的 production 影片任務；重複執行無副作用。

    task_id 指定時只處理該任務；否則掃描（每次最多 limit 筆，由 scheduler tick 週期呼叫）。
    """
    if task_id is not None:
        ids = [int(task_id)]
    else:
        stmt = (
            select(TaskRun.id)
            .where(
                TaskRun.domain == "studio",
                TaskRun.task_type == "tool_video",
                TaskRun.status.in_(TERMINAL_TASK_STATUSES),
                TaskRun.payload[PRODUCTION_KEY]["project_id"].as_integer().is_not(None),
                TaskRun.payload[PRODUCTION_KEY]["writeback"].as_string().is_(None),
            )
            .order_by(TaskRun.id)
            .limit(max(1, int(limit)))
        )
        ids = [int(i) for i in (await db.execute(stmt)).scalars().all()]
        await _safe_rollback(db)
    results: dict[int, str] = {}
    for tid in ids:
        results[tid] = await reconcile_one_production_video_task(db, tid)
    return results


async def _run_notified(task_id: int) -> None:
    try:
        async with AsyncSessionLocal() as db:
            await reconcile_production_video_tasks(db, task_id=task_id)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.exception("production writeback notification failed task_id=%s", task_id)


async def notify_production_task_finished(task: Any) -> None:
    """任務收尾後的通知：非 production 任務立即返回；其餘以背景 Task 處理，絕不阻塞或影響一般任務收尾／計費。

    背景處理失敗或事件遺失時，由 scheduler 週期補償（reconcile_production_video_tasks）接手。
    """
    try:
        if production_binding(task) is None:
            return
        job = asyncio.get_running_loop().create_task(_run_notified(int(task.id)))
        _background.add(job)
        job.add_done_callback(_background.discard)
    except Exception:  # noqa: BLE001
        logger.exception("production writeback notify scheduling failed")


async def drain_notifications() -> None:
    """等待所有背景回寫完成（測試與優雅關閉用）。"""
    while _background:
        await asyncio.gather(*list(_background), return_exceptions=True)
