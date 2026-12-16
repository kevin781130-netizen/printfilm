"""S3：正式影片派發服務（REST 與 MCP 共用，唯一入口）。

流程（單一交易，由呼叫端提交；任何錯誤由呼叫端回滾，Pending 與 TaskRun 不會單獨留下）：
  專案存取驗證 → 確認 Project Owner → 鎖定 Canvas 文件 → 驗證 Shot／Previs SHA256／分鏡修訂
  → prepare_video_generation（能力檢查）→ 既有 enqueue_generation 建立 TaskRun（帶 payload.production）
  → mark_video_pending → 文件版本 CAS → 審計事件。

計費歸屬（已確認的架構決策，不信任前端傳入）：
  * Billing Owner = DramaProject.user_id（Project Owner）。既有計費流程以 TaskRun.requested_by 的個人錢包
    為準，故以 Project Owner 作為建立任務的使用者；沿用既有預算檢查／預扣／結算，不另建計費引擎。
  * Operator = 已認證且通過專案權限驗證的使用者，記錄於 payload.production.operator_user_id 與審計事件。
  * Admin 僅是管理角色：既不自動取得專案權限，也不會成為計費主體（計費主體恆為專案所有者）。
  * 無法確認 Project Owner（不存在或已停用）時拒絕派發。
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models_drama import DramaProject
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.models_tasks import TaskRun
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    VIDEO_TASK_ACTIVE,
    get_dispatchable_shots,
    mark_video_pending,
    prepare_video_generation,
    validate_shot_id,
)
from app.services import storage
from app.services.production_writeback import build_production_payload, production_task_id
from app.services.tasks.service import append_task_event

logger = logging.getLogger("app.printfilm_studio.production_dispatch")

# ProductionPipelineError.code → HTTP 狀態：過期綁定／互斥為 409，其餘輸入問題為 422，找不到為 404。
_STATUS_BY_CODE = {
    "SHOT_NOT_FOUND": 404,
    "STALE_VIDEO_TASK": 409,
    "STALE_UPSTREAM_ASSET": 409,
    "STALE_PREVIS": 409,
    "SHOT_TASK_IN_FLIGHT": 409,
    "ASSET_REVISION_MISMATCH": 409,
}


class ProductionDispatchError(Exception):
    """派發被拒絕：code 為穩定機器碼，status 為對應 HTTP 狀態（MCP 轉為 JSON-RPC 錯誤）。"""

    def __init__(self, code: str, message: str, status: int = 422):
        self.code, self.status, self.message = code, status, message
        super().__init__(f"{code}: {message}")


def _from_pipeline(exc: ProductionPipelineError) -> ProductionDispatchError:
    return ProductionDispatchError(exc.code, str(exc).split(": ", 1)[-1], _STATUS_BY_CODE.get(exc.code, 422))


async def _project_and_owner(
    db: AsyncSession, project_id: int, operator: User, *, lock: bool = True
) -> tuple[DramaProject, User]:
    """載入專案（lock=True 時以行鎖序列化同專案派發）、驗證 Operator 專案權限、確認 Project Owner。"""
    from fastapi import HTTPException

    from app.printfilm_studio import ensure_enabled
    from app.printfilm_studio.sharing import require_canvas_access

    ensure_enabled()
    stmt = select(DramaProject).where(DramaProject.id == int(project_id)).execution_options(populate_existing=True)
    project = await db.scalar(stmt.with_for_update() if lock else stmt)
    if project is None:
        raise ProductionDispatchError("PROJECT_NOT_FOUND", "project does not exist", 404)
    try:
        await require_canvas_access(db, project, operator.id)
    except HTTPException:
        raise ProductionDispatchError("PERMISSION_DENIED", "operator has no access to this project", 403) from None
    owner = await db.get(User, int(project.user_id)) if project.user_id is not None else None
    if owner is None or getattr(owner, "closed_at", None) is not None:
        raise ProductionDispatchError("BILLING_OWNER_UNRESOLVED", "project owner cannot be confirmed; dispatch rejected", 409)
    return project, owner


def _verified_previs_file(shot: dict[str, Any], shot_id: str) -> Path:
    """Previs 必須存在、未過期、檔案雜湊與登記一致，且位於可發布的 static 目錄內。"""
    previs = shot.get("previs")
    if not isinstance(previs, dict) or not previs.get("sha256") or previs.get("stale"):
        raise ProductionDispatchError("PREVIS_REQUIRED", f"shot {shot_id!r} requires a current previs before video generation", 422)
    path = Path(str(previs.get("artifact_path") or ""))
    try:
        resolved, root = path.resolve(), storage.STATIC_ROOT.resolve()
    except OSError:
        raise ProductionDispatchError("PREVIS_ARTIFACT_MISMATCH", "previs artifact path is invalid", 422) from None
    if not resolved.is_file() or hashlib.sha256(resolved.read_bytes()).hexdigest() != previs["sha256"]:
        raise ProductionDispatchError("PREVIS_ARTIFACT_MISMATCH", f"previs artifact of shot {shot_id!r} is missing or altered", 409)
    if root not in resolved.parents:
        raise ProductionDispatchError("PREVIS_ARTIFACT_MISMATCH", "previs artifact is outside the publishable static root", 422)
    return resolved


async def dispatch_production_video(
    db: AsyncSession,
    *,
    operator: User,
    project_id: int,
    shot_id: str,
    model_id: str,
    expected_previs_sha256: str,
    expected_storyboard_revision: int,
    resolution: str = "480p",
    aspect_ratio: str = "16:9",
    generate_audio: bool = False,
    client_request_id: str | None = None,
    retry_of: str | None = None,
) -> dict[str, Any]:
    """派發單一 Shot 的影片生成（不提交交易）；成功回傳任務識別與歸屬。

    client_request_id：同一專案內相同請求識別碼的重送回放既有任務，不再建立 TaskRun／不重複計費。
    retry_of：正式重試（S4）。須為該 Shot 目前已終止且可重試的任務；以新 task_id 重新派發。
    """
    from app.services.studio_generation import enqueue_generation

    if not expected_previs_sha256 or expected_storyboard_revision is None:
        raise ProductionDispatchError("INCOMPLETE_BINDING", "expected_previs_sha256 and expected_storyboard_revision are required", 422)
    try:
        sid = validate_shot_id(shot_id)
    except ProductionPipelineError as exc:
        raise _from_pipeline(exc) from None

    project, owner = await _project_and_owner(db, project_id, operator)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument)
        .where(PrintfilmStudioCanvasDocument.project_id == project.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ProductionDispatchError("CANVAS_NOT_FOUND", "project has no production canvas", 404)
    document, version = dict(row.document or {}), int(row.document_version)
    shot = ((document.get("production") or {}).get("shots") or {}).get(sid)
    if not isinstance(shot, dict):
        raise ProductionDispatchError("SHOT_NOT_FOUND", f"shot {sid!r} does not exist", 404)
    # 審批與派發閘門：只允許派發 approval_status == 'approved' 且 execution_mode != 'skip' 的鏡頭。
    if shot.get("approval_status") != "approved":
        raise ProductionDispatchError(
            "SHOT_NOT_APPROVED",
            f"shot {sid!r} is not approved (approval_status={shot.get('approval_status')!r}); 僅可派發已核准鏡頭",
            403,
        )
    if shot.get("execution_mode") == "skip":
        raise ProductionDispatchError(
            "SHOT_SKIPPED",
            f"shot {sid!r} is marked execution_mode='skip'; 跳過鏡頭不得派發影片生成",
            422,
        )
    request_key = (client_request_id or "").strip()[:128] or None
    if request_key:
        replay = await db.scalar(
            select(TaskRun).where(
                TaskRun.drama_project_id == project.id, TaskRun.domain == "studio", TaskRun.task_type == "tool_video",
                TaskRun.client_request_id == request_key,
            )
        )
        if replay is not None:
            prod = (replay.payload or {}).get("production") or {}
            if prod.get("shot_id") != sid:
                raise ProductionDispatchError("REQUEST_ID_CONFLICT", "client_request_id was used for another shot", 409)
            return {
                "task_id": prod.get("task_id"), "platform_task_id": int(replay.id), "status": replay.status, "replayed": True,
                "project_id": project.id, "shot_id": sid, "previs_sha256": prod.get("previs_sha256"),
                "storyboard_revision": prod.get("storyboard_revision"), "billing_owner_id": prod.get("billing_owner_id"),
                "operator_user_id": prod.get("operator_user_id"), "document_version": version,
            }
    attempt = 1
    if retry_of:
        from app.printfilm_studio.production_lifecycle import apply_retry_preconditions

        document, attempt = await apply_retry_preconditions(db, document, project_id=project.id, shot_id=sid, retry_of=retry_of)
        shot = document["production"]["shots"][sid]
    current = shot.get("video_task")
    if isinstance(current, dict) and current.get("status") in VIDEO_TASK_ACTIVE:
        raise ProductionDispatchError(
            "SHOT_TASK_IN_FLIGHT", f"shot {sid!r} already has an active video task {current.get('task_id')!r}", 409
        )
    previs_file = _verified_previs_file(shot, sid)
    previs_sha = shot["previs"]["sha256"]
    if expected_previs_sha256 != previs_sha:
        raise ProductionDispatchError("STALE_VIDEO_TASK", f"previs of shot {sid!r} changed (stale expected SHA256)", 409)
    if int(expected_storyboard_revision) != int(shot["revision"]):
        raise ProductionDispatchError("STALE_VIDEO_TASK", f"storyboard revision of shot {sid!r} changed", 409)

    try:
        plan = prepare_video_generation(
            document, project_id=project.id, shot_id=sid, model_id=model_id,
            resolution=resolution, aspect_ratio=aspect_ratio, generate_audio=generate_audio,
        )
    except ProductionPipelineError as exc:
        raise _from_pipeline(exc) from None
    params = plan["parameters"]

    production = build_production_payload(
        project_id=project.id, shot_id=sid, previs_sha256=previs_sha, storyboard_revision=int(shot["revision"])
    )
    production.update({"billing_owner_id": int(owner.id), "operator_user_id": int(operator.id), "attempt": attempt})
    if retry_of:
        production["retry_of"] = retry_of
    try:
        # 既有 Studio 生成入口（I2V：Previs 作為首幀）；以 Project Owner 作為既有個人錢包流程的主體。
        queued = await enqueue_generation(
            db, owner, tool_id="v2v", prompt=str(params["prompt"]),
            params={
                "model_id": model_id, "duration": str(params["duration"]), "resolution": params["resolution"],
                "ratio": params["aspect_ratio"], "generate_audio": bool(params.get("generate_audio", False)),
                "production": production,
            },
            files=[previs_file], drama_project_id=project.id,
        )
    except ValueError as exc:
        message = str(exc)
        raise ProductionDispatchError(
            "INSUFFICIENT_BALANCE" if "余额" in message else getattr(exc, "code", "DISPATCH_REJECTED"), message,
            402 if "余额" in message else 422
        ) from None

    task = await db.get(TaskRun, int(queued["platform_task_id"]))
    tid = production_task_id(task.id)
    production["task_id"] = tid
    task.payload = {**(task.payload or {}), "production": production}
    task.cancelable = True  # S4：production 影片任務支援正式取消（沿用既有 cancel_requested 流程）
    if request_key:
        task.client_request_id = request_key
    try:
        new_doc, record = mark_video_pending(
            document, project_id=project.id, shot_id=sid, task_id=tid,
            expected_previs_sha256=previs_sha, expected_storyboard_revision=int(shot["revision"]),
        )
    except ProductionPipelineError as exc:
        raise _from_pipeline(exc) from None
    saved = await db.scalar(
        update(PrintfilmStudioCanvasDocument)
        .where(PrintfilmStudioCanvasDocument.id == row.id, PrintfilmStudioCanvasDocument.document_version == version)
        .values(document=new_doc, document_version=version + 1, updated_by=operator.id)
        .returning(PrintfilmStudioCanvasDocument.id)
        .execution_options(synchronize_session=False)
    )
    if saved is None:
        raise ProductionDispatchError("CANVAS_VERSION_CONFLICT", "canvas changed concurrently; retry", 409)
    await append_task_event(
        db, task.id, event_type="production.dispatched", status=task.status,
        message="Production 影片任务已派发",
        payload={
            "project_id": project.id, "shot_id": sid, "task_id": tid, "billing_owner_id": int(owner.id),
            "operator_user_id": int(operator.id), "billing_subject": "project_owner",
            "previs_sha256": previs_sha, "storyboard_revision": int(shot["revision"]), "model_id": model_id,
            "attempt": attempt, "retry_of": retry_of,
        },
    )
    await db.flush()
    return {
        "task_id": tid, "platform_task_id": int(task.id), "run_id": queued["run_id"], "status": record["status"],
        "project_id": project.id, "shot_id": sid, "previs_sha256": previs_sha,
        "storyboard_revision": int(shot["revision"]), "billing_owner_id": int(owner.id),
        "operator_user_id": int(operator.id), "document_version": version + 1, "attempt": attempt, "retry_of": retry_of,
    }
