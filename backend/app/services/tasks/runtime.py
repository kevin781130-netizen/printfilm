"""Lifecycle helpers for the in-process task runtime."""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack

from app.config import get_settings
from app.services.tasks.poller import (
    poller_status,
    poller_tick_age_sec,
    poller_tick_stale,
    restart_poller_loop,
    start_poller,
    stop_poller,
)
from app.services.tasks.scheduler import (
    restart_scheduler_loop,
    running_count,
    scheduler_status,
    scheduler_tick_age_sec,
    scheduler_tick_stale,
    scheduler_diagnostics,
    start_scheduler,
    stop_scheduler,
)

logger = logging.getLogger("app.tasks.runtime")

_watchdog_task: asyncio.Task | None = None
_watchdog_stop = asyncio.Event()
_watchdog_intentionally_stopped: bool = True
_STARTUP_RECOVERY_GENERATION_ID: str | None = None


def _current_startup_generation_id(explicit: str | None = None) -> str:
    """Resolve the startup recovery generation ID shared by all workers in one boot batch.

    Priority:
    1. Explicit argument (caller-supplied).
    2. FILMPRINT_RECOVERY_GENERATION_ID environment variable.
    3. Existing recovery state's generation_id (adopted from a peer worker that already
       wrote the authoritative state file — ensures multi-worker convergence without env var).
    4. Process-local fallback (last resort for single-worker or first-boot scenarios).
    """
    global _STARTUP_RECOVERY_GENERATION_ID
    if explicit and explicit.strip():
        return explicit.strip()
    import os

    env_gen = (os.environ.get("FILMPRINT_RECOVERY_GENERATION_ID") or "").strip()
    if env_gen:
        return env_gen
    # Adopt an existing generation ONLY when it belongs to this process or a live peer
    # worker from the same boot batch — never adopt stale READY/FAILED state left behind
    # by an exited process from a previous boot.
    try:
        from app.services.gpu_lease import get_gpu_lease_manager

        manager = get_gpu_lease_manager()
        existing = manager.read_recovery_state()
        if existing and manager._is_live_peer_recovery(existing, include_self=True):  # noqa: SLF001
            adopted = str(existing.get("generation_id") or "").strip()
            if adopted:
                return adopted
    except Exception:  # noqa: BLE001
        pass
    if not _STARTUP_RECOVERY_GENERATION_ID:
        import uuid

        _STARTUP_RECOVERY_GENERATION_ID = f"boot-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    return _STARTUP_RECOVERY_GENERATION_ID


async def run_startup_gpu_lease_recovery(
    *,
    min_reconcile_interval_sec: float = 5.0,
    generation_id: str | None = None,
    wait_timeout_sec: float = 15.0,
) -> list[dict]:
    """Run cross-process startup recovery barrier before accepting or scheduling GPU video jobs."""
    try:
        import os
        from app.services.ark import get_ark
        from app.services.gpu_lease import get_gpu_lease_manager

        explicit_gen = (
            (generation_id or "").strip()
            or (os.environ.get("FILMPRINT_RECOVERY_GENERATION_ID") or "").strip()
            or None
        )
        manager = get_gpu_lease_manager()
        manager.mark_startup_recovery_pending(generation_id=explicit_gen)
        # Reconcile stale disk residency against live engine controller (defaults to UNKNOWN if unreachable/unconfigured).
        hook_url = (os.environ.get("FILMPRINT_ENGINE_HOOK_URL") or "").strip()
        hook_token = (os.environ.get("FILMPRINT_ENGINE_HOOK_TOKEN") or "").strip()
        if hook_url:
            from app.services.engine_hooks import query_controller_residency

            await manager.reconcile_residency_with_controller(
                lambda dev: query_controller_residency(hook_url, device_id=dev, token=hook_token)
            )
        else:
            manager.invalidate_residency_after_restart()
        barrier = await get_ark().recover_local_video_leases_barrier(
            generation_id=explicit_gen,
            wait_timeout_sec=wait_timeout_sec,
            min_reconcile_interval_sec=min_reconcile_interval_sec,
        )
        outcomes = list(barrier.get("outcomes") or [])
        if not barrier.get("ready"):
            logger.error(
                "startup GPU lease recovery barrier not ready state=%s error=%s; new GPU video jobs remain blocked",
                barrier.get("state"),
                barrier.get("error", ""),
            )
            return outcomes
        if outcomes:
            logger.info(
                "startup GPU lease recovery completed role=%s generation=%s count=%s outcomes=%s",
                barrier.get("role"),
                barrier.get("generation_id"),
                len(outcomes),
                outcomes,
            )
        return outcomes
    except Exception:  # noqa: BLE001
        logger.exception("startup GPU lease recovery failed; GPU video jobs remain fail-closed blocked")
        return []


# 启动统一任务平台运行时（Worker 调度 + Selector 轮询 + 看门狗）。
async def start_task_runtime() -> None:
    await run_startup_gpu_lease_recovery()
    if not getattr(get_settings(), "task_runtime_enabled", True):
        logger.info("task runtime disabled for this API process")
        return
    # 逐个登记已启动组件；后续启动失败或取消时按依赖逆序清理。
    async with AsyncExitStack() as startup:
        await start_scheduler()
        startup.push_async_callback(stop_scheduler)
        await start_poller()
        startup.push_async_callback(stop_poller)
        await start_watchdog()
        startup.push_async_callback(stop_watchdog)
        startup.pop_all()


# 停止统一任务平台运行时。
async def stop_task_runtime() -> None:
    # 即使关闭某个组件失败，也必须继续释放其余后台协程。
    try:
        await stop_watchdog()
    finally:
        try:
            await stop_poller()
        finally:
            await stop_scheduler()


# 启动看门狗：调度/轮询循环退出或心跳过期时自动拉起。
async def start_watchdog() -> None:
    global _watchdog_task, _watchdog_intentionally_stopped
    if _watchdog_task and not _watchdog_task.done():
        return
    _watchdog_intentionally_stopped = False
    _watchdog_stop.clear()
    _watchdog_task = asyncio.create_task(_watchdog_loop(), name="task-runtime-watchdog")


# 停止看门狗。
async def stop_watchdog() -> None:
    global _watchdog_intentionally_stopped
    _watchdog_intentionally_stopped = True
    _watchdog_stop.set()
    if _watchdog_task and not _watchdog_task.done():
        _watchdog_task.cancel()
        try:
            await _watchdog_task
        except asyncio.CancelledError:
            pass


# 看门狗状态。
def watchdog_status() -> str:
    if _watchdog_intentionally_stopped:
        return "stopped"
    if _watchdog_task and not _watchdog_task.done():
        return "running"
    return "stopped"


# 周期检查调度器与 Selector 存活，必要时软重启。
async def _watchdog_loop() -> None:
    while not _watchdog_stop.is_set():
        try:
            await _watchdog_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("task runtime watchdog failed")
        interval = max(2.0, float(get_settings().task_runtime_watchdog_interval_sec))
        await asyncio.sleep(interval)


# 单次看门狗检查。
async def _watchdog_once() -> None:
    if scheduler_status() != "running" or scheduler_tick_stale():
        reason = "dead" if scheduler_status() != "running" else "tick_stale"
        await restart_scheduler_loop(reason=f"watchdog:{reason}")
    if poller_status() != "running" or poller_tick_stale():
        reason = "dead" if poller_status() != "running" else "tick_stale"
        await restart_poller_loop(reason=f"watchdog:{reason}")


# 返回任务平台运行时摘要（槽位 + 循环存活 + 心跳年龄）。
def runtime_summary() -> dict[str, int | str | float | bool]:
    if not getattr(get_settings(), "task_runtime_enabled", True):
        return {
            "enabled": False,
            "healthy": True,
            "scheduler": "disabled",
            "poller": "disabled",
            "watchdog": "disabled",
            "scheduler_running_jobs": 0,
            "scheduler_tick_age_sec": 0.0,
            "scheduler_success_age_sec": 0.0,
            "scheduler_consecutive_failures": 0,
            "poller_tick_age_sec": 0.0,
        }
    sched = scheduler_status()
    poll = poller_status()
    dog = watchdog_status()
    diagnostics = scheduler_diagnostics()
    healthy = (
        sched == "running"
        and poll == "running"
        and dog == "running"
        and not scheduler_tick_stale()
        and not poller_tick_stale()
        and diagnostics["scheduler_consecutive_failures"] == 0
    )
    return {
        "enabled": True,
        "healthy": healthy,
        "scheduler": sched,
        "scheduler_running_jobs": running_count(),
        "scheduler_tick_age_sec": round(scheduler_tick_age_sec(), 1),
        "poller": poll,
        "poller_tick_age_sec": round(poller_tick_age_sec(), 1),
        "watchdog": dog,
        **diagnostics,
    }
