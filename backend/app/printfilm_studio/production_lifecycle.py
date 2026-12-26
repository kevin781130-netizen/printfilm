"""S4：Production 影片任務生命週期（取消／重試／狀態／重試資格／失敗分類）。REST 與 MCP 共用的唯一服務。

設計原則：
  * 取消只「請求」：沿用既有 cancel_task_for_user → scheduler `_run_cancel_request` → ark.cancel_video_task
    → 上游終止確認 → `_mark_cancelled`；GPU Lease 只在上游確認終止後才由既有機制釋放。Shot 的 cancelled 狀態由 S2
    在任務真正終止後寫回，本服務不會把「已送出取消請求」冒充成「上游已終止」。
  * 重試＝以新 task_id 重新走 S3 正式派發（`retry_of`），沿用 Project Owner 計費／預算檢查；舊任務與舊 Artifact 原樣保留。
  * 不新增排程器或計費邏輯；Operator 必須具專案權限，Billing Owner 由專案所有權推導（見 production_dispatch）。
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.models_tasks import TaskRun
from app.printfilm_studio.production_dispatch import (
    ProductionDispatchError,
    _project_and_owner,
    dispatch_production_video,
)
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    VIDEO_TASK_ACTIVE,
    mark_video_failed,
    validate_shot_id,
)
from app.services.production_writeback import PRODUCTION_KEY, production_task_id
from app.services.tasks.service import append_task_event

TASK_TERMINAL = ("succeeded", "failed", "cancelled")
RETRYABLE_SHOT_STATUSES = frozenset({"failed", "qc_failed", "cancelled"})

# 錯誤分類：transient＝重送同一請求通常可成功；permanent＝請求本身不合法，原樣重試只會再失敗。
_PERMANENT_TYPES = frozenset({"ValueError", "MediaValidationError", "ValidationError", "PermissionError", "KeyError", "TypeError"})
_TRANSIENT_TYPES = frozenset({
    "HTTPStatusError", "ReadTimeout", "ConnectTimeout", "PoolTimeout", "TimeoutError", "ConnectError", "ConnectionError",
    "ConnectionRefusedError", "ConnectionResetError", "RemoteProtocolError", "OperationalError", "InterfaceError",
    "DBAPIError", "poll_timeout", "WorkerLost", "GpuLeaseError", "CancelledError",
})
_QC_TYPES = frozenset({"VIDEO_QC_FAILED", "VIDEO_QC_NOT_PASSED", "ARTIFACT_MISSING", "PREVIS_REQUIRED", "PREVIS_ARTIFACT_MISMATCH"})


def classify_failure(error_type: str | None, error_message: str | None, *, shot_status: str | None = None) -> dict[str, Any]:
    """把失敗原因分類為可重試／不可重試；auto_retry 恆為 False（成本與計費歸屬需人工確認，不自動重派）。"""
    etype, msg = str(error_type or ""), str(error_message or "")
    low = msg.lower()
    category, retryable = "unknown", True
    if shot_status == "qc_failed" or etype in _QC_TYPES:
        category = "qc_failed"
    elif shot_status == "cancelled":
        category = "cancelled"
    elif re.search(r"\b429\b", msg) or "too many requests" in low or "rate limit" in low:
        category = "rate_limited"
    elif re.search(r"\b5\d\d\b", msg) and ("server error" in low or "http" in low or "status" in low or etype == "HTTPStatusError"):
        category = "provider_5xx"
    elif "余额" in msg:
        category = "billing"
    elif etype in {"ReadTimeout", "ConnectTimeout", "PoolTimeout", "TimeoutError", "poll_timeout"} or "timeout" in low or "超时" in msg:
        category = "upstream_timeout"
    elif etype == "WorkerLost" or "worker" in low:
        category = "worker_lost"
    elif etype == "GpuLeaseError" or "gpu lease" in low or "lease" in low:
        category = "gpu_lease"
    elif etype in _TRANSIENT_TYPES:
        category = "transient"
    elif etype in _PERMANENT_TYPES:
        category, retryable = "permanent", False
    return {"category": category, "retryable": retryable, "auto_retry": False, "error_type": etype, "error_message": msg[:500]}


def _upstream_state(task: TaskRun) -> dict[str, Any]:
    """上游是否已終止：本地影片以 GPU Lease 為真實依據；其他 Provider 無法獨立驗證（verified=False）。"""
    from app.services.local_video_provider import LOCAL_VIDEO_TASK_PREFIX

    provider_id = str(task.provider_task_id or "").strip()
    if not provider_id:
        # 尚無 Provider 任務編號（提交階段失敗）：若 GPU 仍被影片租約保留（提交結果不明、待人工／系統驗證終止），
        # 無法證明上游沒有接單，保守視為「未確認終止」，避免重派造成重複佔用 GPU 與重複計費
        from app.services.gpu_lease import get_gpu_lease_manager

        held = [lease for lease in get_gpu_lease_manager().active_leases() if str(getattr(lease, "capability", "") or "") == "video"]
        if held:
            return {"provider_task_id": None, "submitted": False, "terminated": False, "verified": True,
                    "lease_state": getattr(held[0], "recovery_status", None) or getattr(held[0], "upstream_state", None)}
        return {"provider_task_id": None, "submitted": False, "terminated": True, "verified": True}
    if provider_id.startswith(LOCAL_VIDEO_TASK_PREFIX):
        from app.services.gpu_lease import get_gpu_lease_manager

        lease = get_gpu_lease_manager().lease_for_task(provider_id)
        return {"provider_task_id": provider_id, "submitted": True, "terminated": lease is None, "verified": True,
                "lease_state": getattr(lease, "upstream_state", None) if lease is not None else None}
    return {"provider_task_id": provider_id, "submitted": True, "terminated": task.status in TASK_TERMINAL, "verified": False}


def _prod(task: TaskRun | None) -> dict[str, Any]:
    prod = ((task.payload or {}).get(PRODUCTION_KEY) if task is not None else None) or {}
    return prod if isinstance(prod, dict) else {}


def _evaluate_retry(task: TaskRun | None, shot_task: dict[str, Any] | None) -> dict[str, Any]:
    """重試資格：回傳 {eligible, code, mode, message}；不修改任何資料。"""

    def verdict(eligible: bool, code: str, message: str, mode: str | None = None) -> dict[str, Any]:
        return {"eligible": eligible, "code": code, "mode": mode, "message": message}

    if not isinstance(shot_task, dict):
        return verdict(False, "NO_PREVIOUS_TASK", "shot has no video task; use the dispatch endpoint")
    status = shot_task.get("status")
    if task is None:
        return verdict(False, "TASK_NOT_FOUND", "task run for the shot's video task does not exist")
    prod = _prod(task)
    if status in VIDEO_TASK_ACTIVE:
        if task.status in TASK_TERMINAL and prod.get("writeback") == "giveup":
            return verdict(True, "WRITEBACK_GIVEUP", "write-back gave up; shot will be marked failed and redispatched", "recover_giveup")
        if task.status in TASK_TERMINAL and not prod.get("writeback"):
            return verdict(False, "WRITEBACK_PENDING", "task finished; automatic write-back is still pending")
        return verdict(False, "SHOT_TASK_IN_FLIGHT", "the shot's video task is still active")
    if status not in RETRYABLE_SHOT_STATUSES:
        return verdict(False, "NOT_RETRYABLE_STATE", f"task state {status!r} cannot be retried (completed/stale: use dispatch)")
    if task.status not in TASK_TERMINAL:
        return verdict(False, "TASK_NOT_TERMINATED", f"task run is {task.status!r}; wait until it terminates")
    upstream = _upstream_state(task)
    if not upstream["terminated"]:
        return verdict(False, "UPSTREAM_STILL_RUNNING", "upstream engine task has not been confirmed terminated; retry refused")
    failure = classify_failure(shot_task.get("error_type"), shot_task.get("error_message"), shot_status=status)
    if not failure["retryable"]:
        return verdict(False, "NOT_RETRYABLE_ERROR", f"non-retryable failure ({failure['category']}); adjust the request and dispatch anew")
    return verdict(True, "OK", "retry allowed", "redispatch")


async def _locate(db: AsyncSession, operator: User, project_id: int, shot_id: str, *, lock: bool):
    """驗證權限並取得 (project, owner, canvas_row, shot, task)。"""
    try:
        sid = validate_shot_id(shot_id)
    except ProductionPipelineError as exc:
        raise ProductionDispatchError(exc.code, str(exc), 422) from None
    project, owner = await _project_and_owner(db, project_id, operator, lock=lock)
    stmt = select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id).execution_options(populate_existing=True)
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise ProductionDispatchError("CANVAS_NOT_FOUND", "project has no production canvas", 404)
    shot = ((row.document or {}).get("production") or {}).get("shots", {}).get(sid)
    if not isinstance(shot, dict):
        raise ProductionDispatchError("SHOT_NOT_FOUND", f"shot {sid!r} does not exist", 404)
    shot_task = shot.get("video_task") if isinstance(shot.get("video_task"), dict) else None
    task = None
    if shot_task and str(shot_task.get("task_id") or "").startswith("task-"):
        try:
            task = await db.scalar(
                select(TaskRun).where(TaskRun.id == int(str(shot_task["task_id"])[5:]), TaskRun.drama_project_id == project.id)
                .execution_options(populate_existing=True)
            )
        except ValueError:
            task = None
    return project, owner, row, sid, shot, task


def _same_task(shot_task: dict[str, Any] | None, task_id: str | None) -> None:
    if task_id and (not shot_task or shot_task.get("task_id") != task_id):
        raise ProductionDispatchError("STALE_VIDEO_TASK", f"{task_id!r} is not the current video task of the shot", 409)


async def get_task_status(db: AsyncSession, *, operator: User, project_id: int, shot_id: str, task_id: str | None = None) -> dict[str, Any]:
    """Shot 目前影片任務的狀態、失敗原因與重試資格（唯讀，需專案存取權）。"""
    _, owner, row, sid, shot, task = await _locate(db, operator, project_id, shot_id, lock=False)
    shot_task = shot.get("video_task") if isinstance(shot.get("video_task"), dict) else None
    _same_task(shot_task, task_id)
    out: dict[str, Any] = {
        "project_id": int(project_id), "shot_id": sid, "document_version": int(row.document_version),
        "shot_task": shot_task, "task": None, "failure": None, "upstream": None,
        "retry": _evaluate_retry(task, shot_task),
    }
    if task is not None:
        prod = _prod(task)
        out["task"] = {
            "task_id": production_task_id(task.id), "platform_task_id": int(task.id), "status": task.status,
            "provider_status": task.provider_status, "cancel_requested": bool(task.cancel_requested),
            "error_code": task.error_code, "error_message": task.error_message, "attempt": prod.get("attempt", 1),
            "retry_of": prod.get("retry_of"), "billing_owner_id": prod.get("billing_owner_id"),
            "operator_user_id": prod.get("operator_user_id"), "writeback": prod.get("writeback"),
            "writeback_attempts": int(prod.get("writeback_attempts") or 0), "writeback_error": prod.get("writeback_error"),
        }
        out["upstream"] = _upstream_state(task)
    failed_status = (shot_task or {}).get("status") in RETRYABLE_SHOT_STATUSES
    if failed_status:
        out["failure"] = classify_failure((shot_task or {}).get("error_type"), (shot_task or {}).get("error_message"),
                                          shot_status=(shot_task or {}).get("status"))
    elif task is not None and task.status == "failed":
        out["failure"] = classify_failure(task.error_code, task.error_message)
    if (shot_task or {}).get("qc_report"):
        out["qc_report"] = shot_task["qc_report"]
    return out


async def get_retry_eligibility(db: AsyncSession, *, operator: User, project_id: int, shot_id: str) -> dict[str, Any]:
    """重試資格（唯讀）。"""
    status = await get_task_status(db, operator=operator, project_id=project_id, shot_id=shot_id)
    return {"project_id": status["project_id"], "shot_id": status["shot_id"], "task_id": (status["shot_task"] or {}).get("task_id"), **status["retry"]}


async def cancel_production_video(
    db: AsyncSession, *, operator: User, project_id: int, shot_id: str, task_id: str | None = None
) -> dict[str, Any]:
    """請求取消 Shot 目前進行中的影片任務；重複送達冪等。實際終止由既有 scheduler 流程確認後才寫回 Shot。"""
    from app.services.tasks.service import cancel_task_for_user

    project, owner, _row, sid, shot, task = await _locate(db, operator, project_id, shot_id, lock=True)
    shot_task = shot.get("video_task") if isinstance(shot.get("video_task"), dict) else None
    _same_task(shot_task, task_id)
    if shot_task is None or task is None:
        raise ProductionDispatchError("NO_ACTIVE_TASK", f"shot {sid!r} has no video task to cancel", 409)
    locked = await db.scalar(select(TaskRun).where(TaskRun.id == task.id).with_for_update().execution_options(populate_existing=True))
    task = locked or task
    base = {"project_id": project.id, "shot_id": sid, "task_id": production_task_id(task.id), "platform_task_id": int(task.id),
            "billing_owner_id": int(owner.id), "operator_user_id": int(operator.id)}
    if task.status in TASK_TERMINAL:
        return {**base, "result": "already_terminal", "status": task.status, "shot_task_status": shot_task.get("status")}
    if task.status == "cancel_requested" or task.cancel_requested:
        return {**base, "result": "already_requested", "status": task.status, "shot_task_status": shot_task.get("status")}
    from app.services.local_video_provider import LOCAL_VIDEO_TASK_PREFIX

    provider_id = str(task.provider_task_id or "").strip()
    if provider_id and not provider_id.startswith(LOCAL_VIDEO_TASK_PREFIX):
        raise ProductionDispatchError(
            "UPSTREAM_CANCEL_UNSUPPORTED", "this upstream provider cannot confirm cancellation; refusing to claim termination", 409
        )
    task.cancelable = True
    await append_task_event(
        db, task.id, event_type="production.cancel_requested", status=task.status, message="Production 影片任务取消请求",
        payload={"project_id": project.id, "shot_id": sid, "operator_user_id": int(operator.id), "billing_owner_id": int(owner.id)},
    )
    await db.flush()
    try:
        # 既有取消入口（請求者＝Project Owner 才是 TaskRun.requested_by；Operator 權限已於上方驗證）。
        await cancel_task_for_user(db, owner, task.id)
    except ValueError as exc:
        raise ProductionDispatchError("CANCEL_REJECTED", str(exc), 409) from None
    return {**base, "result": "cancel_requested", "status": "cancel_requested", "shot_task_status": shot_task.get("status"),
            "upstream_termination": "pending_confirmation" if provider_id else "not_submitted"}


async def apply_retry_preconditions(
    db: AsyncSession, document: dict[str, Any], *, project_id: int, shot_id: str, retry_of: str
) -> tuple[dict[str, Any], int]:
    """派發前的重試檢查（由 dispatch 在專案鎖內呼叫）：舊任務須為該 Shot 目前任務、已終止、上游已確認終止且可重試。

    回傳 (可能已把 giveup 的 Shot 標為 failed 的文件, 新嘗試次數)。
    """
    shot = document["production"]["shots"][shot_id]
    shot_task = shot.get("video_task") if isinstance(shot.get("video_task"), dict) else None
    if not shot_task or shot_task.get("task_id") != retry_of:
        raise ProductionDispatchError("STALE_VIDEO_TASK", f"{retry_of!r} is not the current video task of shot {shot_id!r}", 409)
    task = None
    if retry_of.startswith("task-"):
        try:
            task = await db.scalar(
                select(TaskRun).where(TaskRun.id == int(retry_of[5:]), TaskRun.drama_project_id == project_id)
                .with_for_update().execution_options(populate_existing=True)
            )
        except ValueError:
            task = None
    verdict = _evaluate_retry(task, shot_task)
    if not verdict["eligible"]:
        raise ProductionDispatchError(verdict["code"], verdict["message"], 409)
    if verdict["mode"] == "recover_giveup":
        document, _ = mark_video_failed(
            document, project_id=project_id, shot_id=shot_id, task_id=retry_of, status="failed",
            error_type="WRITEBACK_GIVEUP", error_message=str(_prod(task).get("writeback_error") or "automatic write-back gave up")[:400],
        )
    return document, int(_prod(task).get("attempt") or 1) + 1


async def retry_production_video(
    db: AsyncSession,
    *,
    operator: User,
    project_id: int,
    shot_id: str,
    model_id: str,
    expected_previs_sha256: str,
    expected_storyboard_revision: int,
    retry_of: str | None = None,
    resolution: str = "480p",
    aspect_ratio: str = "16:9",
    generate_audio: bool = False,
    client_request_id: str | None = None,
    expected_first_frame_sha256: str | None = None,
    expected_script_revision: int | None = None,
    expected_script_sha256: str | None = None,
) -> dict[str, Any]:
    """正式重試：新 task_id、沿用 S3 派發流程（Owner 錢包／預算、Previs SHA／修訂驗證、單鏡互斥、同一交易）。"""
    _, _, _, sid, shot, _task = await _locate(db, operator, project_id, shot_id, lock=False)
    current = (shot.get("video_task") or {}).get("task_id") if isinstance(shot.get("video_task"), dict) else None
    previous = retry_of or current
    if not previous:
        raise ProductionDispatchError("NO_PREVIOUS_TASK", f"shot {sid!r} has no previous video task; use the dispatch endpoint", 409)
    return await dispatch_production_video(
        db, operator=operator, project_id=project_id, shot_id=sid, model_id=model_id,
        expected_previs_sha256=expected_previs_sha256, expected_storyboard_revision=expected_storyboard_revision,
        resolution=resolution, aspect_ratio=aspect_ratio, generate_audio=generate_audio,
        client_request_id=client_request_id, retry_of=previous,
        # G3-S5b：有首幀的鏡頭 retry 與 dispatch 走同一閘門／重驗（S3）；無首幀＝None＝行為不變。
        expected_first_frame_sha256=expected_first_frame_sha256,
        # K02-S2：劇本來源綁定與 dispatch 同閘門（已追蹤鏡頭不帶＝422，不得以舊綁定重放）。
        expected_script_revision=expected_script_revision, expected_script_sha256=expected_script_sha256,
    )
