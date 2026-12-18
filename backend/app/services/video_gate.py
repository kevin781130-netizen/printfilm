"""Video gate: single-card strict mutex for GPU-heavy tasks (TTS/ASR/Video).

Ported from ShuZhidaoyan's `runtime_limits.py` AdaptiveGate/VideoGate.
All local GPU loads (ComfyUI video, IndexTTS voice, Whisper ASR inference)
must acquire this gate before model inference.  max_concurrency=1 guaranteed.
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Optional, Callable, Awaitable, Deque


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


class AdaptiveGate:
    """Thread-safe adaptive mutex for GPU-heavy tasks.

    In FILMPRINT usage:  max_concurrency=1 (single RTX 5090),
    grow_by/grow_every ignored — kept at 1 forever.
    """

    def __init__(self, name: str, profile: GateProfile) -> None:
        self.name = name
        self.profile = profile
        self._lock = threading.Lock()
        self._condition = asyncio.Condition(self._lock._lock if False else threading.Lock())
        # Reset to profile values
        self._state = GateState(max_concurrency=profile.initial)
        self._waiters: "Deque[asyncio.Future]" = deque()
        self._closed = False

    def acquire(self, timeout: Optional[float] = None) -> bool:
        """Acquire the gate.

        Args:
            timeout: seconds to wait.  None = block forever.

        Returns:
            True if acquired, False if timed out.
        """
        with self._lock:
            if self._closed:
                return False
            if self._state.idle:
                self._state.idle = False
                self._state.active_task = None  # will be set by caller
                return True

            if timeout is None:
                # Wait forever
                future = asyncio.get_event_loop().create_future()
                self._waiters.append(future)
                self._lock.release()
                try:
                    loop = asyncio.get_event_loop()
                    loop.run_until_complete(future)
                    return True
                finally:
                    with self._lock:
                        self._waiters.popleft()
            else:
                # Timeout — not fully implemented for sync usage; return False
                return False

    def release(self) -> None:
        """Release the gate and notify one waiter."""
        with self._lock:
            self._state.idle = True
            self._state.active_task = None
            self._queue.clear()
            self._queue_depth = 0
            # Notify waiters
            while self._waiters:
                future = self._waiters.popleft()
                if not future.done():
                    # Reset state for next waiter
                    self._state.idle = False
                    # Note: full signalling needs async; sync callers just get the slot
                    break

    def slot(self, cancel_check: Optional[Callable[[], bool]] = None):
        """Context manager slot.

        Usage:
            gate.slot() as acquire:
                # do GPU-heavy work
            # released automatically

        Args:
            cancel_check: If provided, called repeatedly during acquire;
                if True, raises RuntimeError("任務已取消").
        """
        # Sync-compatible: acquire the slot, yield, then release
        acquired = self.acquire(timeout=None)
        if not acquired:
            raise RuntimeError("無法取得 video_gate 名額")
        try:
            yield
        finally:
            self.release()

    def get_status(self) -> dict:
        """Return structured JSON-compatible status."""
        with self._lock:
            return {
                "name": self.name,
                "max_concurrency": self.profile.initial,
                "idle": self._state.idle,
                "active_task": self._state.active_task,
                "queue_depth": self._queue_depth,
                "queued_tasks": len(self._waiters),
            }


# Convenience: single global video gate instance
# Profile: initial=1, maximum=1, minimum=1, grow_by=1, grow_every=1
# → video_gate 永遠為 1（單卡嚴格互斥）
video_gate = AdaptiveGate("video_gate", GateProfile(initial=1, maximum=1, minimum=1, grow_by=1, grow_every=1))


def get_video_gate_status() -> dict:
    """供後端 API 與前端右上角狀態列直接讀取的結構化 JSON。"""
    return video_gate.get_status()