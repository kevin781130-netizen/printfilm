"""KNIFE 01-D Event 門面：統一 ``emit`` / ``subscribe``。

底層沿用 ``app.services.progress``（Redis pub/sub + 本機 asyncio.Queue），不新建匯流排。
為避免污染既有專案 SSE（``api/projects.py`` 會把該 channel 的所有 payload 轉給前端），
Director Core 事件走保留 channel key ``-project_id``，且 payload 不含頂層 ``event`` 欄位。
測試可注入 :class:`InMemoryEventBackend`。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import defaultdict
from typing import Any, Optional, Protocol


class EventBackend(Protocol):
    async def publish(self, project_id: int, payload: dict[str, Any]) -> None: ...
    def subscribe(self, project_id: int) -> asyncio.Queue: ...
    def unsubscribe(self, project_id: int, q: asyncio.Queue) -> None: ...


class InMemoryEventBackend:
    """測試用；語意與 progress 的本機 queue 相同，但不碰 Redis、不重播最新一筆。"""

    def __init__(self) -> None:
        self._queues: dict[int, list[asyncio.Queue]] = defaultdict(list)

    async def publish(self, project_id: int, payload: dict[str, Any]) -> None:
        for q in list(self._queues[project_id]):
            q.put_nowait(payload)

    def subscribe(self, project_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._queues[project_id].append(q)
        return q

    def unsubscribe(self, project_id: int, q: asyncio.Queue) -> None:
        if q in self._queues[project_id]:
            self._queues[project_id].remove(q)


def _reserved_key(project_id: int) -> int:
    return -abs(int(project_id)) if project_id else 0


class ProgressEventBackend:
    """包裝 ``services.progress``（既有 Redis progress）。"""

    async def publish(self, project_id: int, payload: dict[str, Any]) -> None:
        from app.services import progress

        await progress.publish_progress(_reserved_key(project_id), payload)

    def subscribe(self, project_id: int) -> asyncio.Queue:
        from app.services import progress

        return progress.subscribe(_reserved_key(project_id))

    def unsubscribe(self, project_id: int, q: asyncio.Queue) -> None:
        from app.services import progress

        progress.unsubscribe(_reserved_key(project_id), q)


_backend: EventBackend = ProgressEventBackend()


def set_backend(backend: Optional[EventBackend]) -> EventBackend:
    """注入 backend（None＝還原預設）。回傳舊的，方便測試還原。"""
    global _backend
    old = _backend
    _backend = backend if backend is not None else ProgressEventBackend()
    return old


def get_backend() -> EventBackend:
    return _backend


def make_event(project_id: int, event_type: str, data: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    if not event_type or not isinstance(event_type, str):
        raise ValueError("event_type must be a non-empty string")
    return {
        "kind": "director_core",
        "type": event_type,
        "event_id": uuid.uuid4().hex,
        "project_id": project_id,
        "ts": time.time(),
        "data": dict(data or {}),
    }


async def emit(
    project_id: int,
    event_type: str,
    data: Optional[dict[str, Any]] = None,
    *,
    backend: Optional[EventBackend] = None,
) -> dict[str, Any]:
    """發出事件並回傳事件本體。backend 發佈失敗不影響呼叫端（記錄後吞掉）。"""
    event = make_event(project_id, event_type, data)
    try:
        await (backend or _backend).publish(project_id, event)
    except Exception:  # noqa: BLE001 - 事件為旁路，不得拖垮命令
        import logging

        logging.getLogger(__name__).warning("director_core emit failed: %s", event_type, exc_info=True)
    return event


def subscribe(project_id: int, *, backend: Optional[EventBackend] = None) -> asyncio.Queue:
    return (backend or _backend).subscribe(project_id)


def unsubscribe(project_id: int, q: asyncio.Queue, *, backend: Optional[EventBackend] = None) -> None:
    (backend or _backend).unsubscribe(project_id, q)
