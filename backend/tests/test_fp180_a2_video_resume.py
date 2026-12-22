"""FP180-A2 CPU 合約測試：逐鏡切分、檢查點續跑（只引用完成鏡）、單鏡重試、逾時、C1/C2 修補。"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from app.printfilm_studio.compose.video_resume import (
    ERROR_TIMEOUT,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_PENDING,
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
    """行為：ok / fail_once / slow。寫入實體 artifact 檔（供 done 存在性檢查），不碰 GPU/ComfyUI。"""

    def __init__(self, actions: dict[str, str] | None = None, out_dir: Path | None = None):
        self.actions = actions or {}
        self.out_dir = out_dir or Path("out")
        self.calls: list[str] = []
        self._failed: set[str] = set()

    def __call__(self, shot) -> str:
        self.calls.append(shot.id)
        action = self.actions.get(shot.id, "ok")
        if action == "fail_once":
            if shot.id in self._failed:
                artifact = self.out_dir / f"{shot.id}.mp4"
                artifact.parent.mkdir(parents=True, exist_ok=True)
                artifact.write_bytes(b"fake")
                return str(artifact)
            self._failed.add(shot.id)
            raise RuntimeError("boom")
        if action == "slow":
            time.sleep(1.2)
        artifact = self.out_dir / f"{shot.id}.mp4"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(b"fake")
        return str(artifact)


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
    provider = FakeProvider({}, out_dir=tmp_path / "out")
    ck = tmp_path / "ck.json"

    def abort_after_two():
        return len(provider.calls) >= 2

    first = _run(tmp_path, "ck.json", shots, provider, should_abort=abort_after_two)
    assert sum(1 for s in first.shots if s.status == STATUS_DONE) == 2
    calls_after_first = len(provider.calls)

    resumed = _run(tmp_path, "ck.json", shots, provider)
    # 完成鏡只引用（artifact 存在）、僅未完成鏡被執行
    assert len(provider.calls) == calls_after_first + 2
    assert all(s.status == STATUS_DONE for s in resumed.shots)
    assert summary(resumed)["complete"] is True
    assert all(s.artifact and Path(s.artifact).exists() for s in resumed.shots)


def test_single_shot_retry_then_success(tmp_path):
    shots = plan_shots(3)
    provider = FakeProvider({"shot_1": "fail_once"}, out_dir=tmp_path / "out")
    cp = _run(tmp_path, "ck.json", shots, provider, max_attempts=2)
    shot = cp.shots[1]
    assert shot.status == STATUS_DONE
    assert shot.attempts == 2
    assert shot.error is None
    assert summary(cp)["complete"] is True


def test_timeout_recorded_and_job_not_complete(tmp_path):
    shots = plan_shots(3)
    provider = FakeProvider({"shot_2": "slow"}, out_dir=tmp_path / "out")
    cp = _run(tmp_path, "ck.json", shots, provider, timeout_sec=0.2)
    slow = cp.shots[2]
    assert slow.status == STATUS_FAILED
    assert slow.error.startswith(ERROR_TIMEOUT)
    assert cp.shots[0].status == STATUS_DONE
    assert cp.shots[1].status == STATUS_DONE
    s = summary(cp)
    assert s["complete"] is False
    assert any(f["shot_id"] == "shot_2" and f["error"].startswith(ERROR_TIMEOUT) for f in s["failed_shots"])


def test_resume_handwritten_checkpoint_does_not_recompute(tmp_path):
    shots = plan_shots(3)
    provider = FakeProvider({}, out_dir=tmp_path / "out")
    ck = tmp_path / "ck.json"
    old = tmp_path / "old" / "shot_0.mp4"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"x")
    save_checkpoint(ck, JobCheckpoint(job_id="job-1", shots=[
        ShotState(shot_id="shot_0", index=0, status=STATUS_DONE, attempts=1, artifact=str(old)),
    ]))
    cp = run_job(job_id="job-1", shots=shots, provider=provider,
                 checkpoint_path=ck, timeout_sec=5.0, max_attempts=2)
    assert provider.calls == ["shot_1", "shot_2"]
    assert cp.shots[0].artifact == str(old)
    assert all(s.status == STATUS_DONE for s in cp.shots)


def test_corrupt_checkpoint_raises(tmp_path):
    ck = tmp_path / "bad.json"
    ck.write_text("{not json", encoding="utf-8")
    with pytest.raises(CheckpointError):
        load_checkpoint(ck)
    good = tmp_path / "good.json"
    save_checkpoint(good, JobCheckpoint(job_id="other", shots=[ShotState("shot_0", 0)]))
    with pytest.raises(CheckpointError):
        run_job(job_id="job-1", shots=plan_shots(1), provider=FakeProvider(),
                checkpoint_path=good, timeout_sec=1.0)


def test_exhausted_failure_not_rerun_on_resume(tmp_path):
    """C1：failed 且 attempts==max 的鏡，續跑不重跑，保留失敗紀錄並標示。"""
    shots = plan_shots(3)
    provider = FakeProvider({}, out_dir=tmp_path / "out")
    ck = tmp_path / "ck.json"
    save_checkpoint(ck, JobCheckpoint(job_id="job-1", shots=[
        ShotState(shot_id="shot_1", index=1, status=STATUS_FAILED, attempts=2, error="boom"),
        ShotState(shot_id="shot_0", index=0, status=STATUS_PENDING, attempts=0),
        ShotState(shot_id="shot_2", index=2, status=STATUS_PENDING, attempts=0),
    ]))
    cp = run_job(job_id="job-1", shots=shots, provider=provider,
                 checkpoint_path=ck, timeout_sec=5.0, max_attempts=2)
    assert "shot_1" not in provider.calls
    assert set(provider.calls) == {"shot_0", "shot_2"}
    assert cp.shots[1].status == STATUS_FAILED
    assert cp.shots[1].attempts == 2
    assert cp.shots[1].error == "boom"
    s = summary(cp, max_attempts=2)
    assert [f["shot_id"] for f in s["failed_at_max"]] == ["shot_1"]


def test_done_with_missing_artifact_is_rerun(tmp_path):
    """C2(a)：done 但 artifact 缺失 → 改判未完成重跑，不再引用。"""
    shots = plan_shots(2)
    provider = FakeProvider({}, out_dir=tmp_path / "out")
    ck = tmp_path / "ck.json"
    save_checkpoint(ck, JobCheckpoint(job_id="job-1", shots=[
        ShotState(shot_id="shot_0", index=0, status=STATUS_DONE, attempts=1,
                  artifact="/nonexistent/shot_0.mp4"),
        ShotState(shot_id="shot_1", index=1, status=STATUS_PENDING, attempts=0),
    ]))
    cp = run_job(job_id="job-1", shots=shots, provider=provider,
                 checkpoint_path=ck, timeout_sec=5.0, max_attempts=2)
    assert "shot_0" in provider.calls
    assert cp.shots[0].status == STATUS_DONE
    assert cp.shots[0].artifact == str(provider.out_dir / "shot_0.mp4")
    assert summary(cp)["complete"] is True


def test_timeout_daemon_thread_does_not_block_exit(tmp_path):
    """C2(b)：provider 永不返回時，daemon 執行緒不阻塞進程退出（子程序驗證）。"""
    backend = Path(__file__).resolve().parents[1]
    script = textwrap.dedent(
        f"""
        import time
        from app.printfilm_studio.compose.video_resume import run_job, plan_shots

        def slow(shot):
            time.sleep(30)
            return "/out/x.mp4"

        cp = run_job(job_id="j", shots=plan_shots(1), provider=slow,
                     checkpoint_path={str(tmp_path / "exit.json")!r},
                     timeout_sec=0.5, max_attempts=2)
        print("STATUS", cp.shots[0].status)
        """
    )
    env = {**os.environ, "PYTHONPATH": str(backend), "PYTHONDONTWRITEBYTECODE": "1"}
    started = time.time()
    proc = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True,
                          text=True, timeout=10, env=env)
    elapsed = time.time() - started
    assert proc.returncode == 0, proc.stderr
    assert "STATUS failed" in proc.stdout
    assert elapsed < 8  # 非 daemon 會卡到 30s
