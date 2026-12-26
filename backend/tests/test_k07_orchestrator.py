"""K07-C 測試｜Generation Orchestrator（純 CPU、注入 Fake executor/clock、零第三方）。

覆蓋（工單需求 3）：全 18 欄位、非法狀態轉移、Priority、GPU 單併發、VRAM 超額拒止、
Retry＋Fallback、Timeout、Cancel、Cost Tracking 含 None。**絕不啟動真 GPU／實連外部服務**
（L5 GATED NOT RUN）。
"""
from __future__ import annotations

import pytest

from app.services.generation_orchestrator import (
    TERMINAL_STATUSES,
    GenerationJob,
    GenerationOrchestrator,
    JobStatus,
    OrchestratorError,
)


def _job(job_id="j1", provider="p1", **kw):
    return GenerationJob(job_id=job_id, project_id="proj1", shot_id="shot1",
                         provider=provider, model="m1", **kw)


def _ok(cost=0.25, outputs=("a.mp4",)):
    return {"status": "succeeded", "cost": cost, "output_assets": list(outputs), "error": None}


def _fail(retryable=True, code="BOOM"):
    return {"status": "failed", "cost": None, "output_assets": [],
            "error": {"code": code, "message": "fake failure", "retryable": retryable}}


# ============================================================ 18 欄位

def test_all_18_fields_present_and_exact():
    job = _job(
        model_version="v2", input_assets=["in1.wav"], prompt="p", negative_prompt="np",
        seed=42, parameters={"temperature": 0.7}, cost=1.5,
        output_assets=["out1.mp4"], error=None)
    d = job.__dict__
    assert set(d) == {"job_id", "project_id", "shot_id", "provider", "model", "model_version",
                      "input_assets", "prompt", "negative_prompt", "seed", "parameters",
                      "status", "progress", "retry_count", "cost", "output_assets",
                      "error", "timestamps"}, "欄位集合必須恰為工單 18 欄位"
    assert job.job_id == "j1" and job.project_id == "proj1" and job.shot_id == "shot1"
    assert job.provider == "p1" and job.model == "m1" and job.model_version == "v2"
    assert job.input_assets == ["in1.wav"] and job.prompt == "p" and job.negative_prompt == "np"
    assert job.seed == 42 and job.parameters == {"temperature": 0.7}
    assert job.status == JobStatus.QUEUED and job.progress == 0.0 and job.retry_count == 0
    assert job.cost == 1.5 and job.output_assets == ["out1.mp4"] and job.error is None
    assert isinstance(job.timestamps, dict)


def test_cost_defaults_none_and_validation():
    assert _job().cost is None                      # 缺資料預設 None（不編造）
    with pytest.raises(ValueError):
        _job(progress=1.5)
    with pytest.raises(ValueError):
        _job(progress=-0.1)
    with pytest.raises(ValueError):
        _job(retry_count=-1)
    j = _job()
    j.set_progress(0.5)
    assert j.progress == 0.5
    with pytest.raises(ValueError):
        j.set_progress(2.0)


# ============================================================ 嚴格狀態機

def test_state_machine_valid_transitions():
    j = _job()
    j.transition(JobStatus.RUNNING)
    assert j.status == JobStatus.RUNNING and "started_at" in j.timestamps
    j.transition(JobStatus.SUCCEEDED)
    assert j.status == JobStatus.SUCCEEDED and "finished_at" in j.timestamps


def test_state_machine_terminal_irreversible():
    for terminal in sorted(TERMINAL_STATUSES, key=lambda s: s.value):
        j = _job()
        j.transition(JobStatus.RUNNING)
        j.transition(terminal)
        for target in JobStatus:
            with pytest.raises(ValueError):
                j.transition(target)


def test_state_machine_invalid_transitions():
    j = _job()
    with pytest.raises(ValueError):          # queued 不可直達終態
        j.transition(JobStatus.SUCCEEDED)
    j.transition(JobStatus.RUNNING)
    j.transition(JobStatus.QUEUED)           # retry requeue 合法
    assert j.status == JobStatus.QUEUED
    with pytest.raises(ValueError):          # queued 不可直達 succeeded
        j.transition(JobStatus.SUCCEEDED)
    j.transition(JobStatus.CANCELLED)        # queued → cancelled 合法
    with pytest.raises(ValueError):          # 終態不可逆
        j.transition(JobStatus.RUNNING)


# ============================================================ Priority Queue

def test_priority_order_and_fifo_within_priority():
    o = GenerationOrchestrator()
    low, high, mid = _job("low"), _job("high"), _job("mid")
    o.enqueue(low, priority=0)
    o.enqueue(high, priority=5)
    o.enqueue(mid, priority=2)
    assert o.pending_count() == 3
    assert o.begin_next().job_id == "high"     # 高優先先出
    o.complete(o.get_job("high"), _ok())
    assert o.begin_next().job_id == "mid"
    o.complete(o.get_job("mid"), _ok())
    assert o.begin_next().job_id == "low"
    # 同優先 FIFO
    o2 = GenerationOrchestrator()
    a, b = _job("a"), _job("b")
    o2.enqueue(a, priority=1)
    o2.enqueue(b, priority=1)
    assert o2.begin_next().job_id == "a"       # 先入先出


# ============================================================ GPU 單併發

def test_gpu_single_concurrency_mutex():
    o = GenerationOrchestrator(max_gpu_concurrency=1)
    o.enqueue(_job("a"), priority=1)
    o.enqueue(_job("b"), priority=0)
    first = o.begin_next()
    assert first.job_id == "a" and o.running_count() == 1
    assert o.begin_next() is None              # GPU 已滿→拒再派發
    o.complete(first, _ok())
    second = o.begin_next()
    assert second.job_id == "b"                # 释放后可派下一个
    assert o.running_count() == 1


# ============================================================ VRAM Admission

def test_vram_admission_fail_closed():
    o = GenerationOrchestrator(vram_limit_mb=32768)
    job = _job("big")
    with pytest.raises(OrchestratorError) as exc:
        o.enqueue(job, estimated_vram_mb=32769)
    assert exc.value.code == "VRAM_EXCEEDED"
    assert o.pending_count() == 0 and o.get_job("big") is None   # fail-closed：未入列
    o.enqueue(_job("edge"), estimated_vram_mb=32768)             # 边界（≤限额）通过
    assert o.pending_count() == 1
    assert GenerationOrchestrator.DEFAULT_VRAM_LIMIT_MB == 32768


# ============================================================ Retry + Fallback

def test_retry_requeue_and_success():
    attempts = []

    def executor(job):
        attempts.append(job.job_id)
        return _ok() if len(attempts) > 1 else _fail(retryable=True)

    o = GenerationOrchestrator(executor=executor, max_retries=3)
    o.enqueue(_job("r1"), priority=2)
    job = o.process_next()
    assert job.status == JobStatus.QUEUED and job.retry_count == 1   # requeue（retry_count+1）
    job = o.process_next()
    assert job.status == JobStatus.SUCCEEDED and job.retry_count == 1
    assert len(attempts) == 2


def test_retry_exhausted_and_fallback():
    fb_calls = []

    def fallback(job):
        fb_calls.append(job.job_id)
        return "fb-llm"

    o = GenerationOrchestrator(executor=lambda j: _fail(retryable=False, code="HARD"),
                               max_retries=1, fallback_provider=fallback)
    o.enqueue(_job("f1"), priority=3)
    job = o.process_next()
    assert job.status == JobStatus.FAILED and job.error["code"] == "HARD"
    assert fb_calls == ["f1"]
    assert o.pending_count() == 1                       # fallback clone 入列
    clone = o.begin_next()
    assert clone.provider == "fb-llm" and clone.job_id == "f1-fb"


def test_retry_cap_respected():
    attempts = []

    def executor(job):
        attempts.append(1)
        return _fail(retryable=True)

    o = GenerationOrchestrator(executor=executor, max_retries=1)
    o.enqueue(_job("cap"))
    o.process_next()   # 第 1 次失败→requeue（retry_count=1）
    job = o.process_next()   # 第 2 次失败→retry_count 已达上限→FAILED 终态
    assert job.status == JobStatus.FAILED and job.retry_count == 1
    assert len(attempts) == 2 and o.pending_count() == 0


# ============================================================ Timeout

def test_timeout_sweep_releases_slot():
    clock = [0.0]
    o = GenerationOrchestrator(clock=lambda: clock[0])
    o.enqueue(_job("slow"), priority=1)
    o.enqueue(_job("next"), priority=0)
    running = o.begin_next()
    assert running.job_id == "slow"
    clock[0] = 100.0
    nxt = o.begin_next(timeout_sec=5.0)      # 掃描：slow 超時→TIMED_OUT，释放 slot
    assert running.status == JobStatus.TIMED_OUT and running.error["code"] == "TIMEOUT"
    assert nxt.job_id == "next"
    assert o.running_count() == 1


# ============================================================ Cancellation

def test_cancel_queued_and_running():
    o = GenerationOrchestrator()
    o.enqueue(_job("q1"), priority=1)
    o.enqueue(_job("q2"), priority=0)
    assert o.cancel("q1") is True
    assert o.get_job("q1").status == JobStatus.CANCELLED
    running = o.begin_next()
    assert running.job_id == "q2"            # cancelled 的 q1 被 lazy-skip
    assert o.cancel("q2") is True
    assert o.get_job("q2").status == JobStatus.CANCELLED
    assert o.running_count() == 0
    assert o.cancel("q1") is False           # 終態不可再改
    assert o.begin_next() is None            # 队列已空


# ============================================================ Cost Tracking

def test_cost_tracking_honest():
    o = GenerationOrchestrator(executor=lambda j: _ok(cost=0.25))
    o.enqueue(_job("c1"))
    o.process_next()
    assert o.known_cost_total == pytest.approx(0.25)
    assert o.unknown_cost_job_count == 0
    o2 = GenerationOrchestrator(executor=lambda j: _ok(cost=None))
    o2.enqueue(_job("c2"))
    o2.process_next()
    assert o2.get_job("c2").cost is None                      # 不编造
    assert o2.known_cost_total == 0.0 and o2.unknown_cost_job_count == 1
    o3 = GenerationOrchestrator(executor=lambda j: _fail(retryable=False))
    o3.enqueue(_job("c3"))
    o3.process_next()
    stats = o3.cost_stats()
    assert stats["known_cost_total"] == 0.0 and stats["unknown_cost_job_count"] == 1


# ============================================================ 其他守衛

def test_enqueue_guards():
    o = GenerationOrchestrator()
    o.enqueue(_job("dup"))
    with pytest.raises(OrchestratorError) as exc:
        o.enqueue(_job("dup"))
    assert exc.value.code == "DUPLICATE_JOB"
    running = _job("rstate")
    running.transition(JobStatus.RUNNING)
    with pytest.raises(OrchestratorError) as exc2:
        o.enqueue(running)
    assert exc2.value.code == "INVALID_STATE"
    with pytest.raises(OrchestratorError) as exc3:
        GenerationOrchestrator().process_next()      # executor 未注入
    assert exc3.value.code == "EXECUTOR_NOT_CONFIGURED"