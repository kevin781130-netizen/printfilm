"""FP180-A2：逐鏡切分、持久化檢查點、單鏡重試、程序中止後續跑（CPU 合約）。

設計要點：
- 每鏡獨立狀態（pending/running/done/failed）與 attempts/error；每鏡結束後原子保存檢查點。
- 續跑時 done 鏡頭**僅引用 artifact、不重算**（artifact 檔案存在時）；缺失則改判未完成重跑；
  running 視為中斷未完成 → 重跑；failed 已達 max_attempts → 跳過（不重跑/不重費）。
- 每鏡逾時（thread + result timeout）記錄 TIMEOUT，不靜默截斷；單鏡失敗可重試 max_attempts。
- 不內建 GPU/ComfyUI 細節；provider 為注入函式（假 provider 即可）。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

CHECKPOINT_VERSION = 1

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"

ERROR_TIMEOUT = "TIMEOUT"


class CheckpointError(ValueError):
    """檢查點缺失格式/版本/job_id 不符。"""


@dataclass(frozen=True)
class ShotSpec:
    id: str
    index: int


@dataclass
class ShotState:
    shot_id: str
    index: int
    status: str = STATUS_PENDING
    attempts: int = 0
    artifact: Optional[str] = None
    error: Optional[str] = None
    updated_at: float = 0.0


@dataclass
class JobCheckpoint:
    job_id: str
    shots: list[ShotState] = field(default_factory=list)
    version: int = CHECKPOINT_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "job_id": self.job_id,
                "shots": [asdict(s) for s in self.shots]}

    @classmethod
    def from_dict(cls, data: Any) -> "JobCheckpoint":
        if not isinstance(data, dict):
            raise CheckpointError("檢查點必須為 JSON object")
        if data.get("version") != CHECKPOINT_VERSION:
            raise CheckpointError(f"檢查點版本不支援：{data.get('version')!r}")
        job_id = data.get("job_id")
        if not isinstance(job_id, str) or not job_id.strip():
            raise CheckpointError("檢查點缺少 job_id")
        raw_shots = data.get("shots")
        if not isinstance(raw_shots, list):
            raise CheckpointError("檢查點缺少 shots 陣列")
        shots: list[ShotState] = []
        for item in raw_shots:
            if not isinstance(item, dict):
                raise CheckpointError("shots 元素必須為 object")
            try:
                shots.append(ShotState(
                    shot_id=str(item["shot_id"]),
                    index=int(item["index"]),
                    status=str(item.get("status", STATUS_PENDING)),
                    attempts=int(item.get("attempts", 0)),
                    artifact=item.get("artifact"),
                    error=item.get("error"),
                    updated_at=float(item.get("updated_at", 0.0)),
                ))
            except (KeyError, TypeError, ValueError) as exc:
                raise CheckpointError(f"檢查點 shots 格式錯誤：{exc}") from exc
        return cls(job_id=job_id, shots=shots)


def plan_shots(count: int, *, prefix: str = "shot") -> list[ShotSpec]:
    """逐鏡切分：0..count-1，id 為 prefix_<index>。"""
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("count 必須為 >=1 的整數")
    return [ShotSpec(f"{prefix}_{i}", i) for i in range(count)]


def save_checkpoint(path: str | Path, checkpoint: JobCheckpoint) -> None:
    """原子保存：tmp 寫完再 os.replace。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(checkpoint.to_dict(), ensure_ascii=False, sort_keys=True)
    fd, tmp = tempfile.mkstemp(prefix=".checkpoint-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_checkpoint(path: str | Path) -> Optional[JobCheckpoint]:
    """缺檔回 None；格式/版本錯誤丟 CheckpointError。"""
    target = Path(path)
    if not target.exists():
        return None
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise CheckpointError(f"無法讀取檢查點：{exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CheckpointError(f"檢查點不是合法 JSON：{exc}") from exc
    return JobCheckpoint.from_dict(data)


def _run_call_with_timeout(fn: Callable[[], str], timeout_sec: float) -> tuple[Optional[str], Optional[str]]:
    """回傳 (artifact, error)；逾時回 (None, TIMEOUT 錯誤)。

    執行器/執行緒為 **daemon**：provider 永不返回時也不會阻礙進程退出
   （concurrent.futures 預設非 daemon 執行緒於 interpreter exit 會 join）。
    """
    if timeout_sec <= 0:
        return None, f"{ERROR_TIMEOUT}: timeout 須 > 0"
    future: Future[str] = Future()

    def _worker() -> None:
        try:
            future.set_result(fn())
        except BaseException as exc:  # noqa: BLE001 - 原樣記錄 provider 錯誤
            future.set_exception(exc)

    thread = threading.Thread(target=_worker, name="fp180-a2-provider", daemon=True)
    thread.start()
    try:
        return future.result(timeout=timeout_sec), None
    except FutureTimeout:
        return None, f"{ERROR_TIMEOUT}: exceeded {timeout_sec}s"
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"
    finally:
        # 不 join（daemon 線程可能仍在跑；避免逾時時阻塞）
        pass


def run_job(
    *,
    job_id: str,
    shots: list[ShotSpec],
    provider: Callable[[ShotSpec], str],
    checkpoint_path: str | Path,
    timeout_sec: float = 120.0,
    max_attempts: int = 2,
    should_abort: Optional[Callable[[], bool]] = None,
    clock: Callable[[], float] = time.time,
) -> JobCheckpoint:
    """執行/續跑工作流；每鏡結果即時持久化。

    - done 鏡頭：跳過（只引用 artifact）。
    - pending/failed(attempts<max_attempts)：執行；running 視為未完成 → 重跑；
    failed(attempts>=max_attempts)：跳過（C1，保留失敗紀錄）；
    done 但 artifact 缺失：重置 pending 並重跑（C2(a)）。
    - 每鏡逾時 → failed/TIMEOUT（不重試逾時，避免堆積執行緒）。
    - should_abort() 為 True → 立即停止並保存，回傳目前檢查點。
    """
    if not shots:
        raise ValueError("shots 不可為空")
    if max_attempts < 1:
        raise ValueError("max_attempts 須 >= 1")
    path = Path(checkpoint_path)
    existing = load_checkpoint(path)
    if existing is not None:
        if existing.job_id != job_id:
            raise CheckpointError(f"檢查點 job_id 與當前不同：{existing.job_id} != {job_id}")
        checkpoint = existing
    else:
        checkpoint = JobCheckpoint(job_id=job_id)

    by_id = {s.shot_id: s for s in checkpoint.shots}
    for shot in shots:
        if shot.id not in by_id:
            state = ShotState(shot_id=shot.id, index=shot.index)
            checkpoint.shots.append(state)
            by_id[shot.id] = state
    checkpoint.shots.sort(key=lambda s: (s.index, s.shot_id))

    for state in checkpoint.shots:
        if state.status == STATUS_DONE:
            if state.artifact and Path(state.artifact).exists():
                continue  # 僅引用，不重算
            # C2(a)：done 但 artifact 檔案缺失 → 改判未完成，重新生成（不靜默引用）
            state.status = STATUS_PENDING
            state.artifact = None
            state.attempts = 0
            state.error = "ARTIFACT_MISSING: 續跑重新生成"
            state.updated_at = clock()
            save_checkpoint(path, checkpoint)
        elif state.status == STATUS_FAILED and state.attempts >= max_attempts:
            # C1：已達 max_attempts 的永久失敗 → 續跑不重跑（避免重複計費），保留失敗紀錄
            continue
        if should_abort is not None and should_abort():
            save_checkpoint(path, checkpoint)
            return checkpoint

        spec = ShotSpec(state.shot_id, state.index)
        last_error: Optional[str] = None
        for attempt in range(1, max_attempts + 1):
            state.attempts = attempt
            state.status = STATUS_RUNNING
            state.error = None
            state.updated_at = clock()
            artifact, error = _run_call_with_timeout(lambda s=spec: provider(s), timeout_sec)
            if error is not None and error.startswith(ERROR_TIMEOUT):
                last_error = error
                state.status = STATUS_FAILED
                state.error = last_error
                break  # 逾時不重試
            if error is None:
                state.status = STATUS_DONE
                state.artifact = str(artifact)
                state.error = None
                last_error = None
                break
            last_error = error
            state.status = STATUS_FAILED
            state.error = error
        if state.status != STATUS_DONE:
            state.status = STATUS_FAILED
            state.error = last_error or state.error or "unknown"
        state.updated_at = clock()
        save_checkpoint(path, checkpoint)

    if should_abort is not None and should_abort():
        save_checkpoint(path, checkpoint)
    return checkpoint


def summary(checkpoint: JobCheckpoint, *, max_attempts: Optional[int] = None) -> dict[str, Any]:
    done = [s for s in checkpoint.shots if s.status == STATUS_DONE]
    failed = [s for s in checkpoint.shots if s.status == STATUS_FAILED]
    result = {
        "job_id": checkpoint.job_id,
        "total": len(checkpoint.shots),
        "done": len(done),
        "failed": len(failed),
        "failed_shots": [{"shot_id": s.shot_id, "attempts": s.attempts, "error": s.error} for s in failed],
        "complete": len(failed) == 0 and len(done) == len(checkpoint.shots),
    }
    if max_attempts is not None:
        result["failed_at_max"] = [
            {"shot_id": s.shot_id, "attempts": s.attempts, "error": s.error}
            for s in failed if s.attempts >= max_attempts
        ]
    return result
