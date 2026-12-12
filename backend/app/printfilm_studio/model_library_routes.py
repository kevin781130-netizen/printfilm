"""Authenticated read-only API for explicitly configured local model packs."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.printfilm_studio import ensure_enabled
from app.printfilm_studio.model_library_catalog import public_model_library_catalog
from app.services.model_pack_discovery import scan_model_pack_roots

router = APIRouter(prefix="/printfilm-studio", tags=["printfilm-studio-model-library"])


@router.get(
    "/model-library",
    summary="读取本机模型资产目录",
    description="仅扫描 MODEL_PACK_ROOTS 明确配置的目录；只读模型包清单与元件，不加载或执行模型。",
)
async def read_model_library(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    ensure_enabled()
    settings = get_settings()
    roots = list(settings.model_pack_roots or [])
    scan = await asyncio.to_thread(scan_model_pack_roots, roots)
    catalog = public_model_library_catalog(scan, discovery_enabled=bool(roots))
    # 本機 ComfyUI 路由的 LoRA 與 Workflow（依引擎能力，不靠模型包宣告）
    from app.services.comfyui.dispatch import comfyui_lora_catalog
    local = await comfyui_lora_catalog(db)
    catalog["loras"] = [*catalog["loras"], *local["loras"]]
    catalog["workflows"] = local["workflows"]
    return catalog


@router.get("/model-library/recommend-image")
async def recommend_image(resolution: str = Query(max_length=16), ratio: str = Query(max_length=16),
                          count: int = Query(ge=1, le=16), reference: bool = False,
                          user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    from app.services.auto_image import choose
    ensure_enabled()
    try:
        return await choose(db, "i2i" if reference else "t2i",
                            {"resolution": resolution, "ratio": ratio, "pack": str(count)}, int(reference))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
