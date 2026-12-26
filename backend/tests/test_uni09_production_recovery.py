"""UNI-09 S4：Production 影片任務 取消／重試／失敗恢復（SQLite + 真實 PostgreSQL 16 完整鏈）。

沿用 UNI-08 的環境：REST → TaskRun → 既有 executor／scheduler／poller → 本地影片 Provider（可控上游 + GPU Lease）→
S2 自動 QC → Canvas 回寫。REQUIRE_E2E_INFRA=1（CI）時缺 PG／ffmpeg 直接失敗。
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.models import UsageEvent
from app.models_tasks import TaskEvent, TaskRun
from app.printfilm_studio.production_lifecycle import classify_failure
from app.services import production_writeback as pw
from app.services import storage
from tests.test_uni08_production_dispatch import SHOT, D, d  # noqa: F401  (d 為參數化 fixture：sqlite / postgres)
from tests.uni07_support import make_corrupt_mp4

BASE = "/api/printfilm-studio/projects"


def _u(d: D, leaf: str, shot: str = SHOT) -> str:
    return f"{BASE}/{d.pid}/production/shots/{shot}/{leaf}"


async def _cancel(d: D, user: int | None = None, **body) -> httpx.Response:
    return await d.client.post(_u(d, "cancel"), headers=d.hdr(user or d.operator), json=body)


async def _retry(d: D, user: int | None = None, **over) -> httpx.Response:
    body = {"model_id": "wan2.1-t2v", **await d.binding(), **over}
    return await d.client.post(_u(d, "retry"), headers=d.hdr(user or d.operator), json=body)


async def _status(d: D, user: int | None = None) -> dict:
    res = await d.client.get(_u(d, "task"), headers=d.hdr(user or d.operator))
    assert res.status_code == 200, res.text
    return res.json()


async def _submit(d: D, user: int | None = None) -> tuple[int, str, str]:
    """派發 + 既有 executor 提交到上游（進入 awaiting_poll）；回傳 (platform_id, task_id, provider_task_id)。"""
    from app.services.tasks import executor

    res = await d.post(user or d.operator)
    assert res.status_code == 202, res.text
    pid = res.json()["platform_task_id"]
    await executor.execute_task_run(pid)
    task = await d.task(pid)
    assert task.status == "awaiting_poll" and task.provider_task_id.startswith("local-video:"), (task.status, task.error_message)
    return pid, res.json()["task_id"], task.provider_task_id


async def _cancel_cycle(d: D) -> None:
    """既有 scheduler 的取消路徑 + 完成後的 S2 回寫通知。"""
    from app.services.tasks import scheduler

    await scheduler._claim_cancel_requests()
    jobs = list(scheduler._cancel_jobs.values())
    if jobs:
        await asyncio.gather(*jobs)
    await pw.drain_notifications()


async def _make_due(d: D, platform_id: int) -> None:
    async with d.factory() as db:
        task = await db.get(TaskRun, platform_id)
        task.next_action_at = datetime.now(UTC) - timedelta(seconds=1)
        await db.commit()


async def _finish_upstream(d: D, job: str, status: str = "completed") -> None:
    d.server.tasks[job] = {"id": job, "status": status, "video_url": f"/outputs/{job}.mp4", "error": "engine crashed"}


async def _poll(d: D, platform_id: int) -> None:
    from app.services import studio_generation as generation

    await generation.poll_generation_video(platform_id)
    await pw.drain_notifications()


async def _shot(d: D) -> dict:
    return (await d.load())[0]["production"]["shots"][SHOT]


def _cancel_posts(d: D) -> int:
    return sum(1 for m, u in d.server.requests if m == "POST" and u.endswith("/cancel"))


# ---- S4-A 取消 ----------------------------------------------------------------------------------

async def test_pending_cancel_finalizes_and_frees_the_shot(d):
    res = await d.post(d.operator)
    pid, tid = res.json()["platform_task_id"], res.json()["task_id"]
    out = await _cancel(d)
    assert out.status_code == 200 and out.json()["result"] == "cancel_requested" and out.json()["upstream_termination"] == "not_submitted"
    # 只是「請求」：TaskRun 為 cancel_requested，Shot 仍視為進行中（不得提前宣稱終止）
    assert (await d.task(pid)).status == "cancel_requested" and (await _shot(d))["video_task"]["status"] == "pending"
    await _cancel_cycle(d)
    assert (await d.task(pid)).status == "cancelled"
    shot = await _shot(d)
    assert shot["video_task"]["status"] == "cancelled" and shot["video_task"]["task_id"] == tid and not shot.get("video")
    assert not [m for m, u in d.server.requests if u.endswith("/videos/generations")]  # 未提交前取消：不打上游
    assert (await d.post(d.operator)).status_code == 202  # 取消後 Shot 可再派發


async def test_executing_cancel_forwards_to_upstream_and_releases_lease_after_confirmation(d):
    pid, tid, provider = await _submit(d)
    assert d.manager.lease_for_task(provider) is not None  # 上游執行中，GPU Lease 由該任務持有
    out = await _cancel(d)
    assert out.json()["result"] == "cancel_requested" and out.json()["upstream_termination"] == "pending_confirmation"
    assert d.manager.lease_for_task(provider) is not None  # 僅送出請求：租約尚未釋放
    await _cancel_cycle(d)
    assert _cancel_posts(d) == 1  # 取消確實轉發到上游 Provider
    assert (await d.task(pid)).status == "cancelled" and d.server.tasks["job-1"]["status"] == "cancelled"
    assert d.manager.lease_for_task(provider) is None and d.manager.active_lease("gpu:0") is None  # 上游確認終止後才釋放
    shot = await _shot(d)
    assert shot["video_task"]["status"] == "cancelled" and not shot.get("video")
    status = await _status(d)
    assert status["task"]["status"] == "cancelled" and status["upstream"]["terminated"] is True and status["retry"]["eligible"] is True


async def test_real_scheduler_claim_then_cancel_does_not_wait_for_stale_lease(d):
    """走真實 scheduler 領取（任務帶 10 分鐘租約）後取消：交棒給 poller 的殘留租約不得讓取消空等。"""
    from app.services.tasks import scheduler

    res = await d.post(d.operator)
    pid = res.json()["platform_task_id"]
    await scheduler._tick()
    await asyncio.gather(*list(scheduler._running_jobs.values()))
    task = await d.task(pid)
    assert task.status == "awaiting_poll" and task.lease_until is not None
    await _cancel(d)
    await _cancel_cycle(d)
    assert (await d.task(pid)).status == "cancelled" and _cancel_posts(d) == 1
    assert d.manager.active_lease("gpu:0") is None


async def test_upstream_not_confirmed_keeps_lease_and_blocks_redispatch_until_terminated(d):
    pid, tid, provider = await _submit(d)
    d.server.cancel_behavior = lambda raw_id, task: httpx.Response(503, text="engine busy")  # 上游取消 API 失敗
    await _cancel(d)
    await _cancel_cycle(d)
    task = await d.task(pid)
    assert task.status == "cancel_requested"  # 不把本地取消請求誤認為上游已終止
    assert d.manager.lease_for_task(provider) is not None
    assert (await _shot(d))["video_task"]["status"] == "pending"
    # 仍在執行／終止中的上游：不得重複派發、重試入口也拒絕
    dup = await d.post(d.owner)
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "SHOT_TASK_IN_FLIGHT"
    assert (await _retry(d)).status_code == 409
    assert (await d.counts())["tasks"] == 1
    # 上游恢復並確認取消後才真正終止
    d.server.cancel_behavior = None
    await _make_due(d, pid)
    await _cancel_cycle(d)
    assert (await d.task(pid)).status == "cancelled" and d.manager.lease_for_task(provider) is None
    assert (await _shot(d))["video_task"]["status"] == "cancelled"


async def test_duplicate_cancel_is_idempotent(d):
    pid, _tid, _provider = await _submit(d)
    first = await _cancel(d)
    second = await _cancel(d, user=d.owner)
    assert first.json()["result"] == "cancel_requested" and second.json()["result"] == "already_requested"
    await _cancel_cycle(d)
    third = await _cancel(d)
    assert third.json()["result"] == "already_terminal" and third.json()["status"] == "cancelled"
    assert _cancel_posts(d) == 1 and (await d.counts())["tasks"] == 1
    async with d.factory() as db:
        events = (await db.scalars(select(TaskEvent).where(TaskEvent.task_id == pid, TaskEvent.event_type == "production.cancel_requested"))).all()
        assert len(events) == 1 and events[0].payload["operator_user_id"] == d.operator


async def test_late_result_after_cancel_is_rejected_and_artifact_preserved(d):
    pid, tid, _provider = await _submit(d)
    await _cancel(d)
    await _cancel_cycle(d)
    doc_before, v_before = await d.load()
    # 上游「晚到」完成：poller 不會再處理已取消任務
    await _finish_upstream(d, "job-1")
    await _poll(d, pid)
    assert (await d.task(pid)).status == "cancelled" and (await d.load()) == (doc_before, v_before)
    # 即使有人強行把 TaskRun 改成 succeeded 並重送，S2 仍因 Shot 狀態為 cancelled 而拒收
    artifact = d.static / "generated" / f"p{d.pid}" / "late.mp4"  # 產物位於專案媒體目錄（FP-HARDEN-PATHS）
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(d.server.video_bytes)
    async with d.factory() as db:
        task = await db.get(TaskRun, pid)
        task.status, task.result_payload = "succeeded", {"urls": [f"/static/generated/p{d.pid}/late.mp4"]}
        prod = {k: v for k, v in task.payload["production"].items() if k != "writeback"}
        task.payload = {**task.payload, "production": prod}
        await db.commit()
    async with d.factory() as db:
        assert (await pw.reconcile_production_video_tasks(db, task_id=pid))[pid] == "rejected_stale"
    shot = await _shot(d)
    assert not shot.get("video") and shot["video_task"]["status"] == "cancelled" and artifact.is_file()  # Artifact 保留，Canvas 不變


async def test_cancel_permissions_and_unsupported_upstream(d):
    pid, _tid, _provider = await _submit(d)
    denied = await _cancel(d, user=d.outsider)
    assert denied.status_code == 403 and denied.json()["detail"]["code"] == "PERMISSION_DENIED"
    assert (await _cancel(d, user=d.admin)).status_code == 403  # Admin 非專案成員：不是一般使用者
    assert (await d.task(pid)).status == "awaiting_poll"
    stale = await _cancel(d, task_id="task-999999")
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "STALE_VIDEO_TASK"
    async with d.factory() as db:  # 非本地 Provider：無法確認上游終止 → 明確拒絕，不宣稱已取消
        task = await db.get(TaskRun, pid)
        task.provider_task_id = "remote-ark-123"
        await db.commit()
    remote = await _cancel(d)
    assert remote.status_code == 409 and remote.json()["detail"]["code"] == "UPSTREAM_CANCEL_UNSUPPORTED"
    assert (await d.task(pid)).status == "awaiting_poll"


# ---- S4-B 重試 ----------------------------------------------------------------------------------

async def _fail_via_upstream(d: D) -> tuple[int, str, str]:
    pid, tid, provider = await _submit(d)
    await _finish_upstream(d, "job-1", "failed")
    await _poll(d, pid)
    assert (await d.task(pid)).status == "failed" and (await _shot(d))["video_task"]["status"] == "failed"
    return pid, tid, provider


async def _complete_retry(d: D, job: str, platform_id: int) -> None:
    from app.services.tasks import executor

    await executor.execute_task_run(platform_id)
    await _finish_upstream(d, job)
    await _poll(d, platform_id)


async def test_failed_retry_uses_new_task_id_and_recovers_through_s2(d):
    old_pid, old_tid, _ = await _fail_via_upstream(d)
    status = await _status(d)
    assert status["failure"]["category"] == "unknown" and status["failure"]["retryable"] is True
    assert status["retry"] == {"eligible": True, "code": "OK", "mode": "redispatch", "message": "retry allowed"}
    res = await _retry(d)
    assert res.status_code == 202, res.text
    out = res.json()
    assert out["task_id"] != old_tid and out["retry_of"] == old_tid and out["attempt"] == 2
    assert out["billing_owner_id"] == d.owner and out["operator_user_id"] == d.operator
    shot = await _shot(d)
    assert shot["video_task"]["task_id"] == out["task_id"] and shot["video_task"]["status"] == "pending"
    assert [h["task_id"] for h in shot["video_task_history"]] == [old_tid]
    await _complete_retry(d, "job-2", out["platform_task_id"])  # 沿用 S2 自動 QC 與回寫
    shot = await _shot(d)
    assert shot["video"]["task_id"] == out["task_id"] and shot["video"]["qc_status"] == "PASS" and shot["video_task"]["status"] == "completed"
    new_task = await d.task(out["platform_task_id"])
    assert new_task.requested_by == new_task.billing_payer_user_id == d.owner and new_task.payload["production"]["operator_user_id"] == d.operator


async def test_qc_failed_retry_preserves_old_artifact_and_old_task_cannot_overwrite(d):
    good_bytes = d.server.video_bytes
    d.server.video_bytes = b"not a video" * 200  # 第一次上游回傳壞檔
    pid, tid, _ = await _submit(d)
    await _finish_upstream(d, "job-1")
    await _poll(d, pid)
    shot = await _shot(d)
    assert shot["video_task"]["status"] == "qc_failed" and not shot.get("video")
    old_url = (await d.task(pid)).result_payload["urls"][0]
    old_file = storage.local_path_from_url(old_url)
    assert old_file.is_file()
    status = await _status(d)
    assert status["failure"]["category"] == "qc_failed" and status["failure"]["retryable"] and status["retry"]["eligible"]
    d.server.video_bytes = good_bytes
    res = await _retry(d)
    assert res.status_code == 202
    await _complete_retry(d, "job-2", res.json()["platform_task_id"])
    shot = await _shot(d)
    assert shot["video"]["task_id"] == res.json()["task_id"] and shot["video"]["qc_status"] == "PASS"
    assert old_file.is_file() and old_url != shot["video"]["output_url"]  # 舊 Artifact 未被覆寫
    # 舊任務（已被取代）即使重送回寫，也不得覆蓋新任務
    doc_before, v = await d.load()
    async with d.factory() as db:
        old = await db.get(TaskRun, pid)
        old.payload = {**old.payload, "production": {k: x for k, x in old.payload["production"].items() if k != "writeback"}}
        await db.commit()
    async with d.factory() as db:
        assert (await pw.reconcile_production_video_tasks(db, task_id=pid))[pid] in {"rejected_stale", "qc_failed"}
    after, v2 = await d.load()
    assert after["production"]["shots"][SHOT]["video"]["task_id"] == res.json()["task_id"] and v2 == v


async def test_cancelled_retry(d):
    pid, tid, _ = await _submit(d)
    await _cancel(d)
    await _cancel_cycle(d)
    res = await _retry(d, user=d.owner)
    assert res.status_code == 202 and res.json()["retry_of"] == tid and res.json()["task_id"] != tid
    await _complete_retry(d, "job-2", res.json()["platform_task_id"])
    assert (await _shot(d))["video"]["task_id"] == res.json()["task_id"]


async def test_retry_refused_while_in_flight_or_upstream_still_running(d):
    pid, tid, provider = await _submit(d)
    assert (await _retry(d)).status_code == 409  # 進行中
    # 任務逾時被標失敗，但上游引擎仍在執行（GPU Lease 仍在）：不得重派，避免重複佔用 GPU 與重複計費
    async with d.factory() as db:
        task = await db.get(TaskRun, pid)
        task.status, task.error_code, task.error_message = "failed", "poll_timeout", "视频轮询超时"
        await db.commit()
    async with d.factory() as db:
        await pw.reconcile_production_video_tasks(db, task_id=pid)
    assert (await _shot(d))["video_task"]["status"] == "failed" and d.manager.lease_for_task(provider) is not None
    res = await _retry(d)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "UPSTREAM_STILL_RUNNING"
    elig = await d.client.get(_u(d, "retry-eligibility"), headers=d.hdr(d.operator))
    assert elig.json()["eligible"] is False and elig.json()["code"] == "UPSTREAM_STILL_RUNNING"
    assert (await _status(d))["failure"]["category"] == "upstream_timeout"
    assert (await d.counts())["tasks"] == 1


async def test_retry_validation_wallet_and_idempotent_request_id(d, monkeypatch):
    from app.config import get_settings

    await _fail_via_upstream(d)
    # 過期 Previs SHA／修訂：拒絕且不留殘影
    for over in ({"expected_previs_sha256": "0" * 64}, {"expected_storyboard_revision": 9}):
        bad = await _retry(d, **over)
        assert bad.status_code == 409 and bad.json()["detail"]["code"] == "STALE_VIDEO_TASK"
    assert (await _retry(d, user=d.outsider)).status_code == 403
    assert (await d.counts())["tasks"] == 1
    # Project Owner 錢包：Owner 餘額不足 → 402（Operator 餘額再多也不行）；既有預算檢查
    monkeypatch.setattr(get_settings(), "billing_enabled", True)

    async def _estimate(db, task):
        return 500

    monkeypatch.setattr("app.services.billing.settlement.estimate_task_fen", _estimate)
    from app.models import User

    async with d.factory() as db:
        (await db.get(User, d.owner)).balance_fen = 0
        await db.commit()
    broke = await _retry(d)
    assert broke.status_code == 402 and broke.json()["detail"]["code"] == "INSUFFICIENT_BALANCE" and (await d.counts())["tasks"] == 1
    async with d.factory() as db:
        (await db.get(User, d.owner)).balance_fen = 100000
        await db.commit()
    first = await _retry(d, client_request_id="retry-key-1")
    assert first.status_code == 202
    again = await _retry(d, client_request_id="retry-key-1")  # 重送同一請求：回放，不重複建立任務／計費
    assert again.status_code == 202 and again.json()["replayed"] is True and again.json()["task_id"] == first.json()["task_id"]
    assert (await d.counts()) == {"tasks": 2, "tool_runs": 2}
    async with d.factory() as db:
        assert await db.scalar(select(UsageEvent.id).where(UsageEvent.user_id.in_([d.owner, d.operator])).limit(1)) is None
    conflict = await d.client.post(_u(d, "retry", "shot-02"), headers=d.hdr(d.operator), json={"model_id": "wan2.1-t2v", **await d.binding(), "client_request_id": "retry-key-1"})
    assert conflict.status_code in {404, 409}  # 同請求識別碼不可跨 Shot 重用（shot-02 不存在時為 404）


async def test_concurrent_duplicate_retry_creates_a_single_task(d):
    await _fail_via_upstream(d)
    a, b = await asyncio.gather(_retry(d, client_request_id="dup"), _retry(d, user=d.owner, client_request_id="dup"))
    assert {a.status_code, b.status_code} <= {202, 409}
    assert 202 in {a.status_code, b.status_code} and (await d.counts())["tasks"] == 2


# ---- S4-C 失敗恢復 ------------------------------------------------------------------------------

@pytest.mark.parametrize("status_code,category", [(503, "provider_5xx"), (429, "rate_limited")])
async def test_provider_error_at_submission_is_classified_and_retry_waits_for_gpu_release(d, status_code, category):
    from app.services.tasks import executor

    res = await d.post(d.operator)
    pid = res.json()["platform_task_id"]
    d.server.submit_behavior = lambda: httpx.Response(status_code, text="upstream unavailable")
    await executor.execute_task_run(pid)
    await pw.drain_notifications()
    assert (await d.task(pid)).status == "failed"
    shot = await _shot(d)
    assert shot["video_task"]["status"] == "failed" and shot["video_task"]["error_message"]
    status = await _status(d)
    assert status["task"]["attempt"] == 1 and status["failure"]["retryable"] is True
    # 既有 GPU Lease 對「提交結果不明」保守保留：無法證明上游未接單 → 不得重派（避免重複佔用 GPU／重複計費）
    lease = d.manager.active_lease("gpu:0")
    assert lease is not None and status["upstream"]["terminated"] is False
    assert status["retry"]["eligible"] is False and status["retry"]["code"] == "UPSTREAM_STILL_RUNNING"
    blocked = await _retry(d)
    assert blocked.status_code == 409 and (await d.counts())["tasks"] == 1
    # 租約經既有機制釋放（確認終止）後，才可由正式入口重試
    await d.manager.release_lease(lease.lease_id, status="failed", reason="verified_not_accepted")
    assert d.manager.active_lease("gpu:0") is None and (await _status(d))["retry"]["eligible"] is True
    d.server.submit_behavior = None
    retry = await _retry(d)
    assert retry.status_code == 202
    await _complete_retry(d, "job-1", retry.json()["platform_task_id"])
    assert (await _shot(d))["video"]["qc_status"] == "PASS"


def test_failure_classification_matrix():
    cases = [
        ("HTTPStatusError", "Server error '503 Service Unavailable' for url", "provider_5xx", True),
        ("HTTPStatusError", "Client error '429 Too Many Requests'", "rate_limited", True),
        ("ReadTimeout", "", "upstream_timeout", True),
        ("poll_timeout", "视频轮询超时，预扣已退回", "upstream_timeout", True),
        ("WorkerLost", "worker exited", "worker_lost", True),
        ("GpuLeaseError", "lease conflict", "gpu_lease", True),
        ("OperationalError", "connection to server was lost", "transient", True),
        ("ValueError", "model: wan9 不存在", "permanent", False),
        ("MediaValidationError", "duration invalid", "permanent", False),
        ("ValueError", "余额不足：需要 ¥5.00", "billing", True),
        ("VIDEO_QC_FAILED", "first frame cannot decode", "qc_failed", True),
    ]
    for etype, msg, category, retryable in cases:
        got = classify_failure(etype, msg)
        assert (got["category"], got["retryable"], got["auto_retry"]) == (category, retryable, False), (etype, msg, got)


async def test_permanent_error_is_not_retryable_through_retry_entry(d):
    pid, _tid, _ = await _submit(d)
    await _finish_upstream(d, "job-1", "failed")
    async with d.factory() as db:  # 模擬請求本身不合法造成的失敗
        task = await db.get(TaskRun, pid)
        task.status, task.error_code, task.error_message = "failed", "ValueError", "model: wan9 不存在"
        await db.commit()
    async with d.factory() as db:
        await pw.reconcile_production_video_tasks(db, task_id=pid)
    # 上游任務結束，租約釋放後才討論重試資格
    await d.gateway.fetch_task_once((await d.task(pid)).provider_task_id)
    res = await _retry(d)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "NOT_RETRYABLE_ERROR"
    assert (await _status(d))["failure"] == {**(await _status(d))["failure"], "category": "permanent", "retryable": False}


async def test_restart_recovery_preserves_in_flight_upstream_and_completes(d):
    from app.services.gpu_lease import GpuLeaseManager
    from app.services.tasks import scheduler

    pid, tid, provider = await _submit(d)
    state_file = d.manager._state_file if hasattr(d.manager, "_state_file") else d.tmp / "gpu_leases.json"
    # 「服務重啟」：丟棄所有進程內排程狀態，租約管理器自持久化檔重新載入
    scheduler._running_jobs.clear(); scheduler._cancel_jobs.clear(); scheduler._running_queues.clear()
    reborn = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
    import app.services.gpu_lease as gl
    import app.services.ark as ark_mod

    gl.get_gpu_lease_manager = lambda: reborn  # noqa: E731  (測試結束由 fixture 的 monkeypatch 還原)
    ark_mod.get_gpu_lease_manager = lambda: reborn  # noqa: E731
    assert reborn.lease_for_task(provider) is not None  # 在途上游任務的 GPU 所有權跨重啟保留
    dup = await d.post(d.owner)
    assert dup.status_code == 409  # 重啟後仍不得重複派發
    await _finish_upstream(d, "job-1")
    await _poll(d, pid)
    assert (await d.task(pid)).status == "succeeded" and (await _shot(d))["video"]["task_id"] == tid
    assert reborn.lease_for_task(provider) is None


async def test_restart_recovery_of_cancellation(d):
    from app.services.gpu_lease import GpuLeaseManager
    from app.services.tasks import scheduler

    pid, tid, provider = await _submit(d)
    await _cancel(d)  # 取消請求已持久化後服務重啟
    scheduler._running_jobs.clear(); scheduler._cancel_jobs.clear(); scheduler._running_queues.clear()
    state_file = d.manager._state_file if hasattr(d.manager, "_state_file") else d.tmp / "gpu_leases.json"
    reborn = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
    import app.services.ark as ark_mod
    import app.services.gpu_lease as gl

    gl.get_gpu_lease_manager = lambda: reborn  # noqa: E731
    ark_mod.get_gpu_lease_manager = lambda: reborn  # noqa: E731
    await _cancel_cycle(d)
    assert (await d.task(pid)).status == "cancelled" and reborn.lease_for_task(provider) is None
    assert (await _shot(d))["video_task"]["status"] == "cancelled"


async def test_postgres_transaction_failure_on_retry_rolls_back_and_state_remains_recoverable(d, monkeypatch):
    from app.printfilm_studio import production_dispatch as pd

    await _fail_via_upstream(d)
    doc_before, v_before = await d.load()
    with monkeypatch.context() as m:
        async def _boom(*a, **k):
            raise RuntimeError("event append failed after canvas UPDATE")

        m.setattr(pd, "append_task_event", _boom)
        res = await _retry(d)
    assert res.status_code == 500
    assert await d.counts() == {"tasks": 1, "tool_runs": 1}  # 無孤兒任務
    doc_after, v_after = await d.load()
    assert (doc_after, v_after) == (doc_before, v_before)  # 文件更新（含 giveup／新 Pending）整體回滾
    assert (await _retry(d)).status_code == 202  # 之後仍可正常重試


async def test_canvas_cas_conflict_is_counted_then_recovered(d, monkeypatch):
    pid, tid, _ = await _submit(d)
    await _finish_upstream(d, "job-1")
    real = pw._compute_new_document
    bumped = {"n": 0}

    async def _conflicting(task, binding, document):
        out = await real(task, binding, document)
        if bumped["n"] == 0:
            bumped["n"] += 1
            await d.store((await d.load())[0])  # 另一個寫入者先更新文件版本 → 本次 CAS 必然衝突
        return out

    monkeypatch.setattr(pw, "_compute_new_document", _conflicting)
    monkeypatch.setattr(pw, "CAS_RETRIES", 1)
    from app.services import studio_generation as generation

    await generation.poll_generation_video(pid)
    await pw.drain_notifications()
    task = await d.task(pid)
    assert task.payload["production"]["writeback_attempts"] == 1 and "conflict" in task.payload["production"]["writeback_error"]
    assert not (await _shot(d)).get("video")  # 衝突時不寫入
    async with d.factory() as db:
        assert (await pw.reconcile_production_video_tasks(db))[pid] == "written"  # 補償完成，且只寫入一次
    assert (await _shot(d))["video"]["task_id"] == tid


async def test_giveup_then_manual_retry_recovers(d, monkeypatch):
    pid, tid, _ = await _submit(d)
    await _finish_upstream(d, "job-1")
    monkeypatch.setattr(pw, "MAX_ATTEMPTS", 2)

    async def _broken(*a, **k):
        raise RuntimeError("canvas storage unavailable")

    with monkeypatch.context() as m:
        m.setattr(pw, "_compute_new_document", _broken)
        from app.services import studio_generation as generation

        await generation.poll_generation_video(pid)
        await pw.drain_notifications()
        async with d.factory() as db:
            await pw.reconcile_production_video_tasks(db)
    task = await d.task(pid)
    assert task.status == "succeeded" and task.payload["production"]["writeback"] == "giveup"
    assert task.payload["production"]["writeback_attempts"] == 2 and "canvas storage unavailable" in task.payload["production"]["writeback_error"]
    assert (await _shot(d))["video_task"]["status"] == "pending"  # 卡在進行中：自動補償已放棄
    status = await _status(d)
    assert status["task"]["writeback"] == "giveup" and status["retry"]["code"] == "WRITEBACK_GIVEUP" and status["retry"]["eligible"]
    res = await _retry(d)  # 人工透過正式入口恢復
    assert res.status_code == 202 and res.json()["retry_of"] == tid
    shot = await _shot(d)
    assert shot["video_task_history"][-1]["task_id"] == tid and shot["video_task_history"][-1]["error_type"] == "WRITEBACK_GIVEUP"
    await _complete_retry(d, "job-2", res.json()["platform_task_id"])
    assert (await _shot(d))["video"]["task_id"] == res.json()["task_id"]
    async with d.factory() as db:  # giveup 的舊任務不會被重新處理
        assert (await pw.reconcile_production_video_tasks(db)).get(pid) is None


async def test_reconcile_after_recovery_never_double_writes(d):
    pid, tid, _ = await _submit(d)
    await _finish_upstream(d, "job-1")
    await _poll(d, pid)
    doc, v = await d.load()
    for _ in range(3):
        async with d.factory() as db:
            await pw.reconcile_production_video_tasks(db)
    assert await d.load() == (doc, v) and (await d.counts())["tasks"] == 1


# ---- MCP 共用同一組服務 --------------------------------------------------------------------------

async def test_mcp_cancel_retry_and_status_share_the_same_services(d):
    async with d.factory() as db:
        from app.printfilm_studio.sharing import CanvasMember

        db.add(CanvasMember(project_id=d.pid, user_id=d.admin))
        await db.commit()

    async def call(tool: str, args: dict, *, user: int | None = None, allow_write: bool = True, project_id: int | None = None):
        qs = f"?allow_write={'true' if allow_write else 'false'}&project_id={project_id or d.pid}"
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
        return await d.client.post(f"/api/admin/mcp{qs}", headers=d.hdr(user or d.admin), json=body)

    pid, tid, _ = await _submit(d)
    base = {"project_id": d.pid, "shot_id": SHOT}
    st = await call("production_get_task_status", base, allow_write=False)
    assert st.status_code == 200 and st.json()["result"]["structuredContent"]["task"]["status"] == "awaiting_poll"
    assert (await call("production_cancel_video", base, allow_write=False)).status_code == 403
    assert (await call("production_cancel_video", base, project_id=d.other_pid)).status_code == 403
    out = await call("production_cancel_video", base)
    assert out.status_code == 200 and out.json()["result"]["structuredContent"]["result"] == "cancel_requested"
    assert out.json()["result"]["structuredContent"]["operator_user_id"] == d.admin  # Admin 為 Operator，非計費主體
    again = await call("production_cancel_video", base)
    assert again.json()["result"]["structuredContent"]["result"] == "already_requested"
    await _cancel_cycle(d)
    b = await d.binding()
    retry = await call("production_retry_video", {**base, "model_id": "wan2.1-t2v", **b})
    assert retry.status_code == 200, retry.text
    data = retry.json()["result"]["structuredContent"]
    assert data["retry_of"] == tid and data["billing_owner_id"] == d.owner and data["operator_user_id"] == d.admin
    dup = await call("production_retry_video", {**base, "model_id": "wan2.1-t2v", **b})
    assert dup.status_code == 400 and "SHOT_TASK_IN_FLIGHT" in str(dup.json())
    outsider_cancel = await call("production_cancel_video", base, user=d.outsider)
    assert outsider_cancel.status_code == 403
