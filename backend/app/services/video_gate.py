"""Video gate: single-card strict mutex for GPU-heavy tasks (TTS/ASR/Video).

Ported from ShuZhidaoyan's `runtime_limits.py` AdaptiveGate/VideoGate.
All local GPU loads (ComfyUI video, IndexTTS voice, Whisper ASR inference)
must acquire this gate before model inference.  max_concurrency=1 guaranteed.

實作要點（同步、thread-safe、fail-closed）：
- 以 ``threading.Condition`` 取代失效的 ``asyncio.Condition``，避免跨執行緒／事件迴圈混用。
- ``acquire(timeout=...)`` 真的阻塞等待；逾時回 ``False``（fail-closed），釋放後回 ``True``。
- ``release()`` 只操作 ``GateState`` 既有欄位，零 AttributeError，並喚醒排隊者。
- ``slot()`` 為 context manager：逾時／取消 fail-closed，例外時必定釋放名額。
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Iterator, Optional


# 等待期間的取消輪詢間隔（秒）
_CANCEL_POLL_SEC = 0.05


class GateProfile:
    """Immutable profile for gate configuration."""

    __slots__ = ("initial", "maximum", "minimum", "grow_by", "grow_every")

    def __init__(self, initial: int, maximum: int, minimum: int,
                 grow_by: int, grow_every: int) -> None:
        self.initial = initial
        self.maximum = maximum
        self.minimum = minimum
        self.grow_by = grow_by
        self.grow_every = grow_every


@dataclass
class GateState:
    """Runtime state of a gate — single dataclass, no __slots__."""

    max_concurrency: int
    idle: bool = True
    active_task: Optional[str] = None
    queue: "Deque[dict]" = field(default_factory=deque, repr=False)
    _queue_depth: int = 0
    _current: int = 1


def _default_task_label() -> str:
    """預設任務標籤：目前執行緒名稱 + ident（保證非 None）。"""
    thread = threading.current_thread()
    return f"{thread.name}:{thread.ident}"


class AdaptiveGate:
    """Thread-safe strict mutex for GPU-heavy tasks.

    In FILMPRINT usage:  max_concurrency=1 (single RTX 5090),
    grow_by/grow_every ignored — kept at 1 forever.
    """

    def __init__(self, name: str, profile: GateProfile) -> None:
        self.name = name
        self.profile = profile
        # RLock + Condition：acquire/release/get_status 皆可安全重入
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        # Reset to profile values
        self._state = GateState(max_concurrency=profile.initial)
        self._closed = False

    # ── 內部狀態維護 ───────────────────────────────────────────────────────
    def _queue_push(self, entry: dict) -> None:
        self._state.queue.append(entry)
        self._state._queue_depth = len(self._state.queue)

    def _queue_remove(self, entry: dict) -> None:
        try:
            self._state.queue.remove(entry)
        except ValueError:  # pragma: no cover - 理論上不會發生
            pass
        self._state._queue_depth = len(self._state.queue)

    # ── 公開 API ───────────────────────────────────────────────────────────
    def acquire(self, timeout: Optional[float] = None, task: Optional[str] = None,
                cancel_check: Optional[Callable[[], bool]] = None) -> bool:
        """Acquire the gate.

        Args:
            timeout: seconds to wait.  None = block forever.
            task: 選用的任務標籤；None = 以目前執行緒推導（保證非 None）。
            cancel_check: 等待期間定期檢查；回 True 立即取消並拋 RuntimeError。

        Returns:
            True if acquired, False if timed out（fail-closed，呼叫端不得放行）。
        """
        label = str(task) if task is not None else _default_task_label()
        deadline: Optional[float] = None
        if timeout is not None:
            deadline = time.monotonic() + max(0.0, float(timeout))

        with self._condition:
            while True:
                if cancel_check is not None and cancel_check():
                    raise RuntimeError("任務已取消")
                if self._closed:
                    return False
                if self._state.idle:
                    # 取得鎖的最後一刻再檢查一次取消，避免 release() 喚醒後
                    # cancel_check 已翻轉卻誤取得名額（fail-closed）。
                    if cancel_check is not None and cancel_check():
                        raise RuntimeError("任務已取消")
                    self._state.idle = False
                    self._state.active_task = label
                    self._state._queue_depth = len(self._state.queue)
                    return True

                wait_for = _CANCEL_POLL_SEC
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    wait_for = min(wait_for, remaining)

                # token 保證每一筆佇列項目唯一，可安全移除
                entry = {"task": label, "token": object()}
                self._queue_push(entry)
                try:
                    self._condition.wait(wait_for)
                finally:
                    self._queue_remove(entry)

    def release(self) -> None:
        """Release the gate and wake queued waiters.

        只操作 ``GateState`` 既有欄位（不再引用不存在的 ``_queue`` / ``_queue_depth``），
        且不清空佇列 —— 釋放後由排隊者逐一取得。
        """
        with self._condition:
            self._state.idle = True
            self._state.active_task = None
            self._state._queue_depth = len(self._state.queue)
            # 喚醒所有等待者，由條件變數仲裁唯一持有者
            self._condition.notify_all()

    @contextlib.contextmanager
    def slot(self, cancel_check: Optional[Callable[[], bool]] = None,
             task: Optional[str] = None,
             timeout: Optional[float] = None) -> Iterator[None]:
        """Context manager slot.

        Usage:
            with gate.slot() as acquire:
                # do GPU-heavy work
            # released automatically

        Args:
            cancel_check: If provided, called repeatedly during acquire;
                if True, raises RuntimeError("任務已取消").
            task: 選用的任務標籤。
            timeout: 等待上限（秒）；逾時 fail-closed 拋 RuntimeError。
        """
        acquired = self.acquire(timeout=timeout, task=task, cancel_check=cancel_check)
        if not acquired:
            raise RuntimeError("無法取得 video_gate 名額")
        # 取得名額後、進入工作區前，最後檢查一次取消（release() 喚醒
        # 等待者時 cancel_check 可能已翻轉，必須 fail-closed 拒絕進入）。
        if cancel_check is not None:
            cancel_check()
        try:
            yield
        finally:
            # 例外／取消路徑也必定釋放名額
            self.release()

    def get_status(self) -> dict:
        """Return structured JSON-compatible status."""
        with self._condition:
            queued = [str(entry.get("task", "")) for entry in self._state.queue]
            active = self._state.active_task
            return {
                "name": self.name,
                "max_concurrency": self.profile.initial,
                "idle": bool(self._state.idle),
                "active_task": active,
                "current_task": active,
                "queue_depth": len(queued),
                "queued_tasks": queued,
                "queued_task_count": len(queued),
            }


class VideoGate(AdaptiveGate):
    """單卡 video gate（max_concurrency 固定為 1 的嚴格互斥）。"""

    def __init__(self, name: str = "video_gate") -> None:
        super().__init__(name, GateProfile(initial=1, maximum=1, minimum=1, grow_by=1, grow_every=1))


# Convenience: single global video gate instance
# Profile: initial=1, maximum=1, minimum=1, grow_by=1, grow_every=1
# → video_gate 永遠為 1（單卡嚴格互斥）
video_gate = AdaptiveGate("video_gate", GateProfile(initial=1, maximum=1, minimum=1, grow_by=1, grow_every=1))


def get_video_gate_status() -> dict:
    """供後端 API 與前端右上角狀態列直接讀取的結構化 JSON。"""
    return video_gate.get_status()
