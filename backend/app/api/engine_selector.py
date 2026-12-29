"""動畫引擎 selector 唯讀路由：回報可用引擎／版本與穩定錯誤碼；不執行 selector、不渲染、不回傳任何本機路徑。"""
from __future__ import annotations

import os

from fastapi import APIRouter, Depends

from app.deps import get_current_user
from app.services import engine_selector_client as client

router = APIRouter(prefix="/engine-selector", tags=["engine-selector"])


@router.get("/engines", summary="可用動畫引擎與版本（唯讀 manifest）")
async def list_available_engines(_user=Depends(get_current_user)) -> dict:
    root = os.environ.get(client.ROOT_ENV, "").strip() or None
    return {"selector_configured": client.command_from_env() is not None,
            "engines": client.list_engines(root), "error_codes": list(client.ERROR_CODES)}
