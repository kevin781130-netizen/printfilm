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


# ---------- FP180-A2-FIX2 追加测试（B1/B2/边界；只追加零弱化既有 9 支） ----------
class PhantomProvider:
    """provider 回傳**不存在**的路徑（B1 负向）。記錄每次收到的冪等 key。"""

    def __init__(self, phantom: str = "/nonexistent/phantom.mp4"):
        self.phantom = phantom
        self.calls: list[str] = []
        self.keys: list = []

    def __call__(self, shot) -> str:
        self.calls.append(shot.id)
        self.keys.append(shot.idempotency_key)
        return self.phantom


class HangingProvider:
    """永不返回（B2 逾時）。記錄冪等 key。"""

    def __init__(self):
        self.calls: list[str] = []
        self.keys: list = []

    def __call__(self, shot) -> str:
        self.calls.append(shot.id)
        self.keys.append(shot.idempotency_key)
        time.sleep(30)  # daemon 線程；run_job timeout 後進程仍可退出
        return "/out/x.mp4"


class OkFileProvider:
    """写实体档成功（验证用）。"""

    def __init__(self, out_dir: Path):
        self.out_dir = out_dir
        self.calls: list[str] = []

    def __call__(self, shot) -> str:
        self.calls.append(shot.id)
        artifact = self.out_dir / f"{shot.id}.mp4"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(b"real-bytes")
        return str(artifact)


# ---------- B1：phantom artifact 不得標 done；attempts 計數；上限可达 ----------

def test_b1_phantom_artifact_not_done_and_counts_attempts(tmp_path):
    shots = plan_shots(1)
    # Windows 盘符绝对路径且不存在 → ARTIFACT_MISSING（POSIX 风格路径在
    # Windows 为相对语义，引擎以 ARTIFACT_BASE_REQUIRED fail-closed，见另测）
    provider = PhantomProvider(phantom=str(tmp_path / "phantom_missing.mp4"))
    cp = run_job(job_id="job-1", shots=shots, provider=provider,
                 checkpoint_path=tmp_path / "ck.json",
                 timeout_sec=5.0, max_attempts=2)
    state = cp.shots[0]
    assert state.status == STATUS_FAILED          # 缺檔不得標 done
    assert "ARTIFACT_MISSING" in (state.error or "")
    assert state.attempts == 2                    # 计满 attempts
    assert summary(cp)["complete"] is False


def test_b1_phantom_artifact_cap_reachable_across_resumes(tmp_path):
    # QA 实测缺陷路径：每次续跑不得重置 attempts（否则 max_attempts 失效）
    shots = plan_shots(1)
    provider = PhantomProvider(phantom=str(tmp_path / "phantom_missing.mp4"))
    ck = tmp_path / "ck.json"
    calls_history = []
    for _ in range(4):
        cp = run_job(job_id="job-1", shots=shots, provider=provider,
                     checkpoint_path=ck, timeout_sec=5.0, max_attempts=2)
        calls_history.append(len(provider.calls))
    assert cp.shots[0].status == STATUS_FAILED
    assert cp.shots[0].attempts == 2              # 停在上限，不無限归零
    # 首轮即耗满 max_attempts（2 次呼叫）；后续续跑全部跳过（不无限重置）
    assert calls_history == [2, 2, 2, 2]


def test_b1_relative_artifact_without_base_fail_closed(tmp_path):
    class RelativeProvider:
        def __init__(self):
            self.calls = 0

        def __call__(self, shot):
            self.calls += 1
            return "relative/out.mp4"  # 相对路径、无 base → fail-closed

    provider = RelativeProvider()
    cp = run_job(job_id="job-1", shots=plan_shots(1), provider=provider,
                 checkpoint_path=tmp_path / "ck.json",
                 timeout_sec=5.0, max_attempts=1)
    assert cp.shots[0].status == STATUS_FAILED
    assert "ARTIFACT_BASE_REQUIRED" in (cp.shots[0].error or "")
    assert provider.calls == 1


def test_b1_relative_artifact_with_base_resolved(tmp_path):
    base = tmp_path / "artifacts"
    base.mkdir()
    (base / "shot_0.mp4").write_bytes(b"real")

    class RelativeOkProvider:
        def __init__(self):
            self.calls = 0

        def __call__(self, shot):
            self.calls += 1
            return "shot_0.mp4"  # 相对路径，以 artifact_base_dir 解析

    cp = run_job(job_id="job-1", shots=plan_shots(1),
                 provider=RelativeOkProvider(),
                 checkpoint_path=tmp_path / "ck.json",
                 timeout_sec=5.0, max_attempts=1,
                 artifact_base_dir=base)
    assert cp.shots[0].status == STATUS_DONE
    assert cp.shots[0].artifact == "shot_0.mp4"  # 原始回传保留


def test_b1_zero_byte_and_directory_artifacts_invalid(tmp_path):
    base = tmp_path / "artifacts"
    base.mkdir()
    (base / "empty.mp4").write_bytes(b"")
    (base / "adir").mkdir()

    for name, expect in (("empty.mp4", "ARTIFACT_EMPTY"),
                         ("adir", "ARTIFACT_MISSING")):
        class OneShot:
            def __init__(self):
                self.n = 0

            def __call__(self, shot):
                self.n += 1
                return str(base / name)

        p = OneShot()
        cp = run_job(job_id="job-1", shots=plan_shots(1), provider=p,
                     checkpoint_path=tmp_path / f"ck_{name}.json",
                     timeout_sec=5.0, max_attempts=1,
                     artifact_base_dir=base)
        assert cp.shots[0].status == STATUS_FAILED
        assert expect in (cp.shots[0].error or "")


def test_b1_done_artifact_strict_verify_on_resume(tmp_path):
    # done 镜的 artifact 为 0 位元组 → 续跑不得引用，改判重跑（严格验证）
    out = tmp_path / "out"
    out.mkdir()
    zero = out / "shot_0.mp4"
    zero.write_bytes(b"")
    ck = tmp_path / "ck.json"
    save_checkpoint(ck, JobCheckpoint(job_id="job-1", shots=[
        ShotState(shot_id="shot_0", index=0, status=STATUS_DONE, attempts=1,
                  artifact=str(zero)),
        ShotState(shot_id="shot_1", index=1, status=STATUS_DONE, attempts=1,
                  artifact=str(out / "shot_1.mp4")),
    ]))
    good = out / "shot_1.mp4"
    good.write_bytes(b"real")
    provider = OkFileProvider(out)
    cp = run_job(job_id="job-1", shots=plan_shots(2), provider=provider,
                 checkpoint_path=ck, timeout_sec=5.0, max_attempts=2)
    assert provider.calls == ["shot_0"]           # 0 位元组镜重跑、正常镜引用
    assert cp.shots[0].status == STATUS_DONE
    assert cp.shots[0].attempts == 2              # attempts 不归零（1→2）


# ---------- B2：TIMEOUT 计入 attempts＋冪等 key＋在飞标记；不无限重提交 ----------

def test_b2_timeout_counts_attempts_and_cap_reachable(tmp_path):
    shots = plan_shots(1)
    provider = HangingProvider()
    ck = tmp_path / "ck.json"
    calls_history = []
    for _ in range(4):
        cp = run_job(job_id="job-1", shots=shots, provider=provider,
                     checkpoint_path=ck, timeout_sec=0.3, max_attempts=2)
        calls_history.append(len(provider.calls))
    state = cp.shots[0]
    assert state.status == STATUS_FAILED
    assert state.error.startswith(ERROR_TIMEOUT)
    assert state.attempts == 2                    # TIMEOUT 计入且可达上限
    assert calls_history == [1, 2, 2, 2]          # 第 3/4 次续跑不再提交


def test_b2_resume_carries_same_idempotency_key_while_inflight(tmp_path):
    provider = HangingProvider()
    ck = tmp_path / "ck.json"
    shots = plan_shots(1)
    run_job(job_id="job-1", shots=shots, provider=provider,
            checkpoint_path=ck, timeout_sec=0.3, max_attempts=3)
    # 在飞标记持久化（TIMEOUT 後保留，供 provider 去重／取消）
    persisted = load_checkpoint(ck)
    assert persisted.shots[0].inflight_key is not None
    first_key = persisted.shots[0].inflight_key
    assert first_key == "job-1:shot_0:1"
    run_job(job_id="job-1", shots=shots, provider=provider,
            checkpoint_path=ck, timeout_sec=0.3, max_attempts=3)
    persisted2 = load_checkpoint(ck)
    # 同镜续跑带同 key（在飞未清除）
    assert persisted2.shots[0].inflight_key == first_key
    assert provider.keys[1] == first_key          # provider 收到同 key（可去重/取消）
    assert persisted2.shots[0].attempts == 2


def test_b2_inflight_cleared_on_terminal_done(tmp_path):
    out = tmp_path / "out"
    provider = OkFileProvider(out)
    ck = tmp_path / "ck.json"
    cp = run_job(job_id="job-1", shots=plan_shots(1), provider=provider,
                 checkpoint_path=ck, timeout_sec=5.0, max_attempts=2)
    persisted = load_checkpoint(ck)
    assert persisted.shots[0].inflight_key is None  # terminal done 清除在飞标记
    assert cp.shots[0].status == STATUS_DONE
    # 成功後重跑带全新确定性 key（不再沿用旧 in-flight key）
    run_job(job_id="job-1", shots=plan_shots(1), provider=PhantomProvider(),
            checkpoint_path=ck, timeout_sec=5.0, max_attempts=2)


# ---------- 边界：attempts==max-1 重跑；==max 与 >max 不重跑 ----------

def _failing_provider():
    class Failing:
        def __init__(self):
            self.calls = 0

        def __call__(self, shot):
            self.calls += 1
            raise RuntimeError("always-fail")
    return Failing()


def test_boundary_attempts_max_minus_1_reruns(tmp_path):
    # max=3：failed attempts=2（==max-1）→ 重跑 1 次至 attempts=3
    ck = tmp_path / "ck.json"
    save_checkpoint(ck, JobCheckpoint(job_id="job-1", shots=[
        ShotState(shot_id="shot_0", index=0, status=STATUS_FAILED, attempts=2,
                  error="boom"),
    ]))
    provider = _failing_provider()
    cp = run_job(job_id="job-1", shots=plan_shots(1), provider=provider,
                 checkpoint_path=ck, timeout_sec=5.0, max_attempts=3)
    assert provider.calls == 1                    # 重跑一次
    assert cp.shots[0].attempts == 3
    assert cp.shots[0].status == STATUS_FAILED
    assert [f["shot_id"] for f in summary(cp, max_attempts=3)["failed_at_max"]] == ["shot_0"]


def test_boundary_attempts_at_max_not_rerun(tmp_path):
    ck = tmp_path / "ck.json"
    save_checkpoint(ck, JobCheckpoint(job_id="job-1", shots=[
        ShotState(shot_id="shot_0", index=0, status=STATUS_FAILED, attempts=3,
                  error="boom"),
    ]))
    provider = _failing_provider()
    cp = run_job(job_id="job-1", shots=plan_shots(1), provider=provider,
                 checkpoint_path=ck, timeout_sec=5.0, max_attempts=3)
    assert provider.calls == 0                    # ==max 不重跑
    assert cp.shots[0].attempts == 3
    assert cp.shots[0].error == "boom"            # 失败纪录保留


def test_boundary_attempts_above_max_not_rerun(tmp_path):
    ck = tmp_path / "ck.json"
    save_checkpoint(ck, JobCheckpoint(job_id="job-1", shots=[
        ShotState(shot_id="shot_0", index=0, status=STATUS_FAILED, attempts=8,
                  error="boom"),
    ]))
    provider = _failing_provider()
    cp = run_job(job_id="job-1", shots=plan_shots(1), provider=provider,
                 checkpoint_path=ck, timeout_sec=5.0, max_attempts=3)
    assert provider.calls == 0                    # >max 不重跑
    assert cp.shots[0].attempts == 8


# ---- N1：from_dict 欄位驗證（只追加） ----
def _checkpoint_with(**fields):
    return JobCheckpoint(job_id="job-1", shots=[ShotState(shot_id="shot_0", index=0, **fields)])


def test_from_dict_rejects_negative_attempts():
    with pytest.raises(CheckpointError):
        JobCheckpoint.from_dict(_checkpoint_with(attempts=-50).to_dict())


def test_from_dict_rejects_bool_attempts():
    with pytest.raises(CheckpointError):
        JobCheckpoint.from_dict(_checkpoint_with(attempts=True).to_dict())


def test_from_dict_rejects_bad_inflight_key():
    for bad in (["k"], 5, 1.5):
        with pytest.raises(CheckpointError):
            JobCheckpoint.from_dict(_checkpoint_with(inflight_key=bad).to_dict())


def test_from_dict_rejects_unknown_status():
    with pytest.raises(CheckpointError):
        JobCheckpoint.from_dict(_checkpoint_with(status="weird").to_dict())


def test_from_dict_accepts_valid_inflight_key_and_zero_attempts():
    loaded = JobCheckpoint.from_dict(_checkpoint_with(attempts=0, inflight_key=None).to_dict())
    assert loaded.shots[0].attempts == 0
    assert loaded.shots[0].inflight_key is None
    loaded2 = JobCheckpoint.from_dict(_checkpoint_with(attempts=2, inflight_key="job-1:shot_0:2").to_dict())
    assert loaded2.shots[0].inflight_key == "job-1:shot_0:2"


def test_run_job_rejects_negative_attempts_before_provider(tmp_path):
    ck = tmp_path / "ck.json"
    save_checkpoint(ck, JobCheckpoint(job_id="job-1", shots=[
        ShotState(shot_id="shot_0", index=0, status=STATUS_PENDING, attempts=-50),
    ]))
    provider = _failing_provider()
    with pytest.raises(CheckpointError):
        run_job(job_id="job-1", shots=plan_shots(1), provider=provider,
                checkpoint_path=ck, timeout_sec=1.0, max_attempts=3)
    assert provider.calls == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])