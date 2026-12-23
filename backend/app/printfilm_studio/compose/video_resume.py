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
from dataclasses import asdict, dataclass, field, replace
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
    # FP180-A2-FIX2 B2：冪等 key（同鏡續跑帶同 key 供 provider 去重／取消）。
    idempotency_key: Optional[str] = None


@dataclass
class ShotState:
    shot_id: str
    index: int
    status: str = STATUS_PENDING
    attempts: int = 0
    artifact: Optional[str] = None
    error: Optional[str] = None
    updated_at: float = 0.0
    # FP180-A2-FIX2 B2：在飞标记（提交前持久化；terminal 後清除；TIMEOUT 保留）。
    inflight_key: Optional[str] = None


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
            shot_id = item.get("shot_id")
            if not isinstance(shot_id, str) or not shot_id.strip():
                raise CheckpointError("shots 缺少有效 shot_id")
            status = item.get("status", STATUS_PENDING)
            if status not in (STATUS_PENDING, STATUS_RUNNING, STATUS_DONE, STATUS_FAILED):
                raise CheckpointError(f"shots[{shot_id}] 未知 status：{status!r}")
            attempts = item.get("attempts", 0)
            if isinstance(attempts, bool) or not isinstance(attempts, int):
                raise CheckpointError(f"shots[{shot_id}].attempts 必須為 int（拒 bool/其他型別）")
            if attempts < 0:
                raise CheckpointError(f"shots[{shot_id}].attempts 必須 >= 0")
            inflight_key = item.get("inflight_key")
            if inflight_key is not None and not isinstance(inflight_key, str):
                raise CheckpointError(f"shots[{shot_id}].inflight_key 必須為 str 或 None")
            try:
                shots.append(ShotState(
                    shot_id=shot_id,
                    index=int(item["index"]),
                    status=status,
                    attempts=attempts,
                    artifact=item.get("artifact"),
                    error=item.get("error"),
                    updated_at=float(item.get("updated_at", 0.0)),
                    inflight_key=inflight_key,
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
    # 不 join（daemon 線程可能仍在跑；避免逾時時阻塞）。
    try:
        return future.result(timeout=timeout_sec), None
    except FutureTimeout:
        return None, f"{ERROR_TIMEOUT}: exceeded {timeout_sec}s"
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _resolve_artifact(artifact: str,
                      base_dir: Optional[Path]) -> Optional[Path]:
    """FP180-A2-FIX2 B1：解析 artifact 路徑。

    絕對路徑直接使用；相對路徑以**明確 base 目錄**解析（不依賴 cwd）；
    base 目錄未提供時回 None（fail-closed——呼叫端記為失敗，绝不猜 cwd）。
    """
    path = Path(artifact)
    if path.is_absolute():
        return path
    if base_dir is None:
        return None
    return base_dir / path


def _verify_artifact(artifact: str,
                     base_dir: Optional[Path]) -> Optional[str]:
    """驗證 provider 回傳產物：必须為实体檔且 size>0。

    回傳 None＝有效；否則回傳穩定錯誤碼字串（ARTIFACT_*）。
    """
    if not isinstance(artifact, str) or not artifact.strip():
        return "ARTIFACT_MISSING: provider 回傳空路徑"
    resolved = _resolve_artifact(artifact, base_dir)
    if resolved is None:
        return ("ARTIFACT_BASE_REQUIRED: 相對路徑 artifact 需明確 "
                "artifact_base_dir（不依賴 cwd）")
    try:
        if not resolved.is_file():
            return f"ARTIFACT_MISSING: 產物不存在或非檔案：{resolved}"
        if resolved.stat().st_size <= 0:
            return f"ARTIFACT_EMPTY: 產物為 0 位元組：{resolved}"
    except OSError as exc:
        return f"ARTIFACT_UNREADABLE: {exc}"
    return None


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
    artifact_base_dir: Optional[str | Path] = None,
) -> JobCheckpoint:
    """執行/續跑工作流；每鏡結果即時持久化。

    - done 鏡頭：跳過（只引用 artifact；**实体档验证** is_file 且 size>0，
      相對路徑以 artifact_base_dir 解析，不依賴 cwd）。
    - pending/failed(attempts<max_attempts)：執行；running 視為未完成 → 重跑；
    failed(attempts>=max_attempts)：跳過（C1，保留失敗紀錄）；
    done 但 artifact 缺失：改判 pending 重跑（C2(a)），**attempts 不归零**
    （上限仍可达）。
    - B1：provider 回傳後立即驗实体檔；產物不存在/0 位元組/相對路徑無 base
      → 記 failed 並計入 attempts（max_attempts 上限對此路徑仍有效）。
    - B2：每鏡每次提交前持久化在飞标记（inflight_key）與冪等 key；
      TIMEOUT 計入 attempts（可達上限→C1 跳過，不再無限重新提交）；
      同鏡續跑在在飞标记未清除時**帶同 key** 供 provider 去重／取消。
    - should_abort() 為 True → 立即停止並保存，回傳目前檢查點。
    """
    if not shots:
        raise ValueError("shots 不可為空")
    if max_attempts < 1:
        raise ValueError("max_attempts 須 >= 1")
    base_dir = Path(artifact_base_dir) if artifact_base_dir is not None else None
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
    specs_by_id = {s.id: s for s in shots}

    for state in checkpoint.shots:
        if state.status == STATUS_DONE:
            if state.artifact and _verify_artifact(state.artifact, base_dir) is None:
                continue  # 僅引用，不重算（实体档已验证）
            if state.attempts >= max_attempts:
                # C2(a) 邊界：done 但 artifact 缺失且已達上限 → fail-closed，不重跑
                state.status = STATUS_FAILED
                state.error = "ATTEMPTS_AT_MAX: done 但 artifact 缺失且 attempts 已達上限，不重跑"
                state.updated_at = clock()
                save_checkpoint(path, checkpoint)
                continue
            # C2(a)：done 但 artifact 缺失 → 改判 pending 重新生成（attempts 不归零）
            state.status = STATUS_PENDING
            state.artifact = None
            state.error = "ARTIFACT_MISSING: done 但 artifact 缺失，將重新生成"
            state.updated_at = clock()
            save_checkpoint(path, checkpoint)
        elif state.status == STATUS_FAILED and state.attempts >= max_attempts:
            # C1：已達 max_attempts 的永久失敗 → 續跑不重跑（避免重複計費）
            continue
        if should_abort is not None and should_abort():
            save_checkpoint(path, checkpoint)
            return checkpoint

        if state.attempts >= max_attempts:
            # attempts 已達上限（如 done→缺檔重置後、或 running 中斷已達上限）：
            # fail-closed 不重跑，保留失敗紀錄（上限可达语义不变）。
            state.status = STATUS_FAILED
            state.error = ("ATTEMPTS_AT_MAX: attempts 已達上限，不重跑"
                           if state.error is None else state.error)
            state.updated_at = clock()
            save_checkpoint(path, checkpoint)
            continue

        base_spec = specs_by_id.get(state.shot_id) or ShotSpec(state.shot_id, state.index)
        last_error: Optional[str] = None
        for attempt in range(state.attempts + 1, max_attempts + 1):
            # B2：冪等 key——在飞标记未清除时沿用同 key（provider 去重／取消），
            # 否则用确定性新 key（job_id:shot_id:attempt，可重现）。
            key = state.inflight_key or f"{job_id}:{state.shot_id}:{attempt}"
            state.attempts = attempt
            state.status = STATUS_RUNNING
            state.error = None
            state.inflight_key = key
            state.updated_at = clock()
            save_checkpoint(path, checkpoint)  # 提交前持久化在飞标记
            spec = replace(base_spec, idempotency_key=key)
            artifact, error = _run_call_with_timeout(lambda s=spec: provider(s), timeout_sec)
            if error is not None and error.startswith(ERROR_TIMEOUT):
                # B2：TIMEOUT 計入 attempts（state.attempts 已递增）→ 可達上限；
                # 在飞标记保留（task 可能仍在 provider 运行，供续跑去重／取消）。
                last_error = error
                state.status = STATUS_FAILED
                state.error = last_error
                break  # 单次运行内不重试逾时（避免堆叠线程）
            if error is None:
                # B1：provider 回傳後立即驗实体檔；缺檔/0 位元組/無 base → 失敗計數。
                verify_error = _verify_artifact(str(artifact), base_dir)
                if verify_error is not None:
                    last_error = verify_error
                    state.status = STATUS_FAILED
                    state.error = verify_error
                    state.inflight_key = None
                    continue  # 计为一次失败尝试，重试至上限
                state.status = STATUS_DONE
                state.artifact = str(artifact)
                state.error = None
                state.inflight_key = None
                last_error = None
                break
            last_error = error
            state.status = STATUS_FAILED
            state.error = error
            state.inflight_key = None
        if state.status == STATUS_RUNNING:  # 安全网（正常路径不触发）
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
