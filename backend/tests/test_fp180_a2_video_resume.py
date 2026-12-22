"""FP180-A2 CPU 合約測試：逐鏡切分、檢查點續跑（只引用完成鏡）、單鏡重試、逾時。"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.printfilm_studio.compose.video_resume import (
    ERROR_TIMEOUT,
    STATUS_DONE,
    STATUS_FAILED,
    JobCheckpoint,
    ShotState,
    CheckpointError,
    load_checkpoint,
    plan_shots,
    run_job,
    save_checkpoint,
    summary,
)


class FakeProvider:
    """行為：ok / fail_once / slow。僅記錄呼叫，不碰 GPU/ComfyUI。"""

    def __init__(self, actions: dict[str, str] | None = None):
        self.actions = actions or {}
        self.calls: list[str] = []
        self._failed: set[str] = set()

    def __call__(self, shot) -> str:
        self.calls.append(shot.id)
        action = self.actions.get(shot.id, "ok")
        if action == "fail_once":
            if shot.id in self._failed:
                return f"/out/{shot.id}.mp4"
            self._failed.add(shot.id)
            raise RuntimeError("boom")
        if action == "slow":
            time.sleep(1.2)
            return f"/out/{shot.id}.mp4"
        return f"/out/{shot.id}.mp4"


def _run(tmp_path: Path, name: str, shots, provider, **kwargs):
    return run_job(
        job_id="job-1",
        shots=shots,
        provider=provider,
        checkpoint_path=tmp_path / name,
        timeout_sec=kwargs.pop("timeout_sec", 5.0),
        max_attempts=kwargs.pop("max_attempts", 2),
        **kwargs,
    )


def test_plan_shots_indexes(tmp_path):
    shots = plan_shots(3, prefix="cut")
    assert [s.id for s in shots] == ["cut_0", "cut_1", "cut_2"]
    assert [s.index for s in shots] == [0, 1, 2]
    with pytest.raises(ValueError):
        plan_shots(0)


def test_abort_then_resume_skips_completed(tmp_path):
    shots = plan_shots(4)
    provider = FakeProvider({})
    ck = tmp_path / "ck.json"

    def abort_after_two():
        return len(provider.calls) >= 2

    first = _run(tmp_path, "ck.json", shots, provider, should_abort=abort_after_two)
    assert sum(1 for s in first.shots if s.status == STATUS_DONE) == 2
    calls_after_first = len(provider.calls)

    resumed = _run(tmp_path, "ck.json", shots, provider)
    # 完成鏡只引用，不重算；僅未完成鏡被執行
    assert len(provider.calls) == calls_after_first + 2
    assert all(s.status == STATUS_DONE for s in resumed.shots)
    assert summary(resumed)["complete"] is True
    # artifact 為真實產物路徑（非空殼）
    assert all(s.artifact and s.artifact.startswith("/out/") for s in resumed.shots)


def test_single_shot_retry_then_success(tmp_path):
    shots = plan_shots(3)
    provider = FakeProvider({"shot_1": "fail_once"})
    cp = _run(tmp_path, "ck.json", shots, provider, max_attempts=2)
    shot = cp.shots[1]
    assert shot.status == STATUS_DONE
    assert shot.attempts == 2
    assert shot.error is None
    assert summary(cp)["complete"] is True


def test_timeout_recorded_and_job_not_complete(tmp_path):
    shots = plan_shots(3)
    provider = FakeProvider({"shot_2": "slow"})
    cp = _run(tmp_path, "ck.json", shots, provider, timeout_sec=0.2)
    slow = cp.shots[2]
    assert slow.status == STATUS_FAILED
    assert slow.error.startswith(ERROR_TIMEOUT)
    # 其餘鏡仍處理
    assert cp.shots[0].status == STATUS_DONE
    assert cp.shots[1].status == STATUS_DONE
    s = summary(cp)
    assert s["complete"] is False
    assert any(f["shot_id"] == "shot_2" and f["error"].startswith(ERROR_TIMEOUT) for f in s["failed_shots"])


def test_resume_handwritten_checkpoint_does_not_recompute(tmp_path):
    shots = plan_shots(3)
    provider = FakeProvider({})
    ck = tmp_path / "ck.json"
    save_checkpoint(ck, JobCheckpoint(job_id="job-1", shots=[
        ShotState(shot_id="shot_0", index=0, status=STATUS_DONE, attempts=1, artifact="/old/shot_0.mp4"),
    ]))
    cp = run_job(job_id="job-1", shots=shots, provider=provider,
                 checkpoint_path=ck, timeout_sec=5.0, max_attempts=2)
    # 已完成鏡未重算
    assert provider.calls == ["shot_1", "shot_2"]
    assert cp.shots[0].artifact == "/old/shot_0.mp4"
    assert all(s.status == STATUS_DONE for s in cp.shots)


def test_corrupt_checkpoint_raises(tmp_path):
    ck = tmp_path / "bad.json"
    ck.write_text("{not json", encoding="utf-8")
    with pytest.raises(CheckpointError):
        load_checkpoint(ck)
    # job_id 不符也拒
    good = tmp_path / "good.json"
    save_checkpoint(good, JobCheckpoint(job_id="other", shots=[ShotState("shot_0", 0)]))
    with pytest.raises(CheckpointError):
        run_job(job_id="job-1", shots=plan_shots(1), provider=FakeProvider(),
                checkpoint_path=good, timeout_sec=1.0)
