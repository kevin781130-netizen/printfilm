"""本機生成選項（LoRA、Seed、Steps、Workflow）的任務範圍傳遞。

既有圖片流程（studio → ark → ProviderAdapter）只傳遞 prompt／size／參考圖；本機 Workflow 才需要的
選項以 ContextVar 在同一個 TaskRun 執行範圍內傳下去，避免改動雲端供應商的請求格式。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

_OPTION_KEYS = ("lora_selections", "seed", "steps", "cfg", "width", "height", "workflow_id", "megapixels")
local_generation_options: ContextVar[dict[str, Any] | None] = ContextVar("filmprint_local_generation_options", default=None)


def pick_local_options(params: dict[str, Any] | None) -> dict[str, Any]:
    """只取本機 Workflow 認得的鍵；空值不帶。"""
    source = params or {}
    return {key: source[key] for key in _OPTION_KEYS if source.get(key) not in (None, "", [])}


@contextmanager
def generation_options(params: dict[str, Any] | None) -> Iterator[dict[str, Any]]:
    """在 with 區塊內設定本機生成選項；離開時還原。"""
    values = pick_local_options(params)
    token = local_generation_options.set(values)
    try:
        yield values
    finally:
        local_generation_options.reset(token)


def current_generation_options() -> dict[str, Any]:
    return dict(local_generation_options.get() or {})
