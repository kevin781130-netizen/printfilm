"""KNIFE 01-D Project Context 門面（唯讀）。

只組裝既有 ``services.project_memory.build_memory_context``，不改原函式、不寫入。
builder 與 session 都可注入，測試不需要資料庫。
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Iterable, Optional

ContextBuilder = Callable[..., Awaitable[dict[str, Any]]]


async def get_project_context(
    project_id: int,
    *,
    db: Any = None,
    builder: Optional[ContextBuilder] = None,
    up_to_episode_no: Optional[int] = None,
    character_keys: Optional[Iterable[str]] = None,
) -> dict[str, Any]:
    """回傳 ``{"project_id", "memory": <build_memory_context 結果>}``。

    ``db`` 省略時自行開一個只讀用的 ``AsyncSessionLocal`` session 並在結束後關閉（不 commit）。
    """
    if builder is None:
        from app.services.project_memory import build_memory_context as builder  # type: ignore[assignment]

    kwargs = {"up_to_episode_no": up_to_episode_no, "character_keys": character_keys}
    if db is not None:
        memory = await builder(db, project_id, **kwargs)
    else:
        from app.database import AsyncSessionLocal

        async with AsyncSessionLocal() as session:
            memory = await builder(session, project_id, **kwargs)
            await session.rollback()  # 唯讀：不留任何交易
    return {"project_id": project_id, "memory": memory}
