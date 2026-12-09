# Admin task runtime monitoring API (legacy /queues path for dashboard compat)
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, select

from app.config import get_settings
from app.database import get_db
from app.deps import get_current_admin
from app.models import User
from app.models_tasks import TaskRun
from app.schemas import AdminQueuesOut
from app.services.tasks.runtime import runtime_summary
from app.services.tasks.service import get_task_stats_admin
from app.services.tasks.queues import QUEUE_LABELS, QUEUE_TYPES, queue_capacity
from app.services.tasks.execution_policy import llm_task_condition

router = APIRouter()


@router.get("/queues", response_model=AdminQueuesOut,
    summary="查看任务队列概况",
    description="管理员查看统一任务平台的排队、租约、运行数量与各队列容量。此为兼容旧管理页面的入口；detail 为保留参数，任务明细请使用 /api/admin/tasks。",
    response_description="操作成功，返回结果详见响应结构",
)
async def admin_queues(
    detail: bool = Query(default=False, description="保留参数，任务中心请用 /admin/tasks"),
    _admin: User = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db),
) -> AdminQueuesOut:
    # 兼容旧路径：返回 task_runs 聚合统计，不再暴露历史 worker 控制项
    _ = detail
    settings = get_settings()
    stats = await get_task_stats_admin(db)
    runtime = runtime_summary()
    running_jobs = int(runtime.get("scheduler_running_jobs") or 0)
    max_concurrency = sum(queue_capacity(settings, queue) for queue in QUEUE_TYPES)
    queue_rows = (await db.execute(select(TaskRun.queue_type, TaskRun.status, func.count())
                                  .where(~llm_task_condition(TaskRun))
                                  .group_by(TaskRun.queue_type, TaskRun.status))).all()
    counts = {(queue, status): count for queue, status, count in queue_rows}
    pending = int(stats.get("pending_count") or 0)
    active = int(stats.get("active_count") or 0)
    return AdminQueuesOut.model_validate(
        {
            "ok": True,
            "redis_ok": False,
            "unacked": 0,
            "total_pending": pending,
            "active_count": active,
            "reserved_count": int(stats.get("leased_count") or 0),
            "queues": [
                {
                    "name": queue,
                    "label": QUEUE_LABELS[queue],
                    "pending": counts.get((queue, "pending"), 0),
                    "active": sum(counts.get((queue, state), 0) for state in ("leased", "running", "awaiting_poll")),
                    "max_concurrency": queue_capacity(settings, queue),
                    "sample": [],
                }
                for queue in QUEUE_TYPES
            ],
            "pending_tasks": [],
            "active_tasks": [],
            "reserved_tasks": [],
            "runtime": {"mode": "task_runtime", "running_jobs": running_jobs, "max_concurrency": max_concurrency},
            "fetched_at": datetime.now(UTC).isoformat(),
        }
    )


class ManualGpuLeaseReleaseIn(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    operation_id: str = Field(..., min_length=1, max_length=128)
    expected_task_id: str = Field(..., min_length=1, max_length=256)
    reason: str = Field(..., min_length=1, max_length=500)
    confirm: bool = Field(default=False)


@router.get(
    "/gpu-leases",
    summary="查看受保护 GPU 租约与人工恢复状态",
    description="管理员查询当前活跃 GPU 租约、上游 Task ID、Unknown 原因/持续时间、MANUAL_RECOVERY_REQUIRED 列表、启动恢复屏障状态与审计记录。",
)
async def admin_list_gpu_leases(
    audit_limit: int = Query(default=20, ge=1, le=100),
    _admin: User = Depends(get_current_admin),
) -> dict:
    from app.services.engine_hooks import engine_hooks_status
    from app.services.gpu_lease import get_gpu_lease_manager

    manager = get_gpu_lease_manager()
    snap = manager.snapshot()
    snap["recovery_readiness"] = manager.read_recovery_state()
    snap["engine_hooks"] = engine_hooks_status()
    snap["audit_records"] = manager.audit_records(limit=audit_limit)
    return snap


@router.post(
    "/gpu-leases/{lease_id}/reconcile",
    summary="对指定 GPU 租约执行上游状态核查",
    description="管理员在人工解除前，先透过正式上游接口检查引擎是否仍在执行，可选发送上游取消。",
)
async def admin_reconcile_gpu_lease(
    lease_id: str,
    request_cancel: bool = Query(default=False),
    _admin: User = Depends(get_current_admin),
) -> dict:
    from app.services.ark import get_ark
    from app.services.gpu_lease import get_gpu_lease_manager

    manager = get_gpu_lease_manager()
    target = next((item for item in manager.active_leases() if item.lease_id == lease_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail=f"Active GPU lease not found: {lease_id}")
    ark = get_ark()
    if target.engine == "localai-image":
        # ComfyUI 圖片租約不走影片 Provider：以 Engine Controller／ComfyUI 的獨立證據對帳，有證據才釋放
        outcome = await ark._reconcile_local_image_lease(manager, target)
        still_held = manager.lease_for_task(target.task_id)
        return {
            "lease_id": lease_id,
            "provider_task_id": target.task_id,
            "status": outcome["status"],
            "lifecycle_state": outcome["lifecycle_state"],
            "error": outcome.get("retention_reason"),
            "lease_retained": still_held is not None,
            "lease": still_held.diagnostic_dict() if still_held is not None else None,
        }
    if target.engine == "local-video":
        # 重啟後引擎已不在：Controller 的獨立證據可直接釋放；仍常駐則走下方原本的上游輪詢／取消
        released = await ark._reconcile_local_video_lease_by_controller(manager, target)
        if released is not None:
            return {
                "lease_id": lease_id,
                "provider_task_id": target.task_id,
                "status": released["status"],
                "lifecycle_state": released["lifecycle_state"],
                "error": None,
                "lease_retained": False,
                "lease": None,
            }
    if request_cancel:
        result = await ark.cancel_video_task(target.task_id)
    else:
        result = await ark.fetch_task_once(target.task_id)
    still_held = manager.lease_for_task(target.task_id)
    return {
        "lease_id": lease_id,
        "provider_task_id": target.task_id,
        "status": result.status,
        "lifecycle_state": result.lifecycle_state or result.status,
        "error": result.error,
        "lease_retained": still_held is not None,
        "lease": still_held.diagnostic_dict() if still_held is not None else None,
    }


@router.post(
    "/gpu-leases/{lease_id}/manual-release",
    summary="管理员确认安全解除 GPU 租约",
    description="仅限授权管理员确认后，由系统内部 EngineTerminationVerifier 独立查询引擎终止状态并核发不可伪造证据，通过两阶段 WAL 审计交易原子解除。",
)
async def admin_manual_release_gpu_lease(
    lease_id: str,
    body: ManualGpuLeaseReleaseIn,
    admin: User = Depends(get_current_admin),
) -> dict:
    from app.services.ark import get_ark
    from app.services.gpu_lease import GpuLeaseError, get_gpu_lease_manager

    if not body.confirm:
        raise HTTPException(status_code=400, detail="Manual GPU lease release requires confirm=true")
    manager = get_gpu_lease_manager()
    operator_id = f"admin:{admin.id}:{getattr(admin, 'email', '') or getattr(admin, 'username', '')}"
    target = next((item for item in manager.active_leases() if item.lease_id == lease_id), None)
    if target is None:
        raise HTTPException(status_code=409, detail=f"Active GPU lease not found: {lease_id}")
    if (
        target.device_id != body.device_id.strip()
        or target.operation_id != body.operation_id.strip()
        or target.task_id != body.expected_task_id.strip()
    ):
        raise HTTPException(
            status_code=409,
            detail="GPU lease identity mismatch (device_id / operation_id / expected_task_id)",
        )
    # System-internal independent engine termination verification: operator text is never trusted.
    try:
        verified_evidence = await get_ark().verify_engine_termination(target)
    except GpuLeaseError as exc:
        # Record rejected attempt and mark MANUAL_RECOVERY_REQUIRED fail-closed.
        try:
            await manager.manual_release_lease(
                lease_id=lease_id,
                operator_id=operator_id,
                reason=body.reason,
                termination_evidence=None,
                device_id=body.device_id,
                operation_id=body.operation_id,
                expected_task_id=body.expected_task_id,
                rejection_reason=str(exc),
            )
        except GpuLeaseError:
            pass
        raise HTTPException(status_code=409, detail=str(exc)) from None

    try:
        audit = await manager.manual_release_lease(
            lease_id=lease_id,
            operator_id=operator_id,
            reason=body.reason,
            termination_evidence=verified_evidence,
            device_id=body.device_id,
            operation_id=body.operation_id,
            expected_task_id=body.expected_task_id,
        )
    except GpuLeaseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"ok": True, "audit": audit}
