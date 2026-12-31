"""模型選項／切換 API：前端導演台列出並切換 LLM / Image / Video / TTS / Upscale / Music。

僅專案擁有者可讀寫；不回傳任何金鑰或本機路徑。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.director_core import _require_drama_project_access
from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.services.model_options import ModelCatalog, ModelOptionsError, SelectionStore

router = APIRouter(prefix="/projects", tags=["model-options"])

_CATALOG = ModelCatalog()


def _selection_root() -> Path:
    env = os.environ.get("FILMPRINT_MODEL_SELECTION_DIR")
    return Path(env) if env else Path(os.environ.get("FILMPRINT_DATA_DIR", "data")) / "model_selection"


def get_store() -> SelectionStore:
    return SelectionStore(_selection_root(), _CATALOG)


async def get_owned_project_id(
    project_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> int:
    # W4350：仿 W4123——同時收 projects 表與 drama_projects（同 user／admin），
    # Project 查不到時 fallback 查 drama_projects；model-selection PUT 同樣走此依賴。
    await _require_drama_project_access(user, db, project_id)
    return project_id


class ModelSelectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selection: dict[str, str | list[str]] = Field(min_length=1, max_length=6,
                                                  description="能力 → 選項 id（單值）或 id 清單（複選，主模型在前）")
    revision: int = Field(ge=0, strict=True, validation_alias=AliasChoices("revision", "expected_revision"))


def _http(exc: ModelOptionsError) -> HTTPException:
    status = {
        "REVISION_CONFLICT": 409,
        "SELECTION_STORAGE_UNAVAILABLE": 503,
        "SELECTION_FILE_CORRUPT": 500,
    }.get(exc.code, 422)
    return HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)})


@router.get("/{project_id}/model-options", summary="列出六大能力的可用模型與目前選擇")
def list_model_options(project_id: int = Depends(get_owned_project_id), store: SelectionStore = Depends(get_store)) -> dict[str, Any]:
    try:
        return store.overview(project_id)
    except ModelOptionsError as exc:
        raise _http(exc) from exc


@router.put("/{project_id}/model-selection", summary="切換專案的模型選擇（單值或複選清單；寫入前逐項驗證，SAPI 永遠拒絕）")
def set_model_selection(body: ModelSelectionBody, project_id: int = Depends(get_owned_project_id), store: SelectionStore = Depends(get_store)) -> dict[str, Any]:
    try:
        state = store.set(project_id, body.selection, expected_revision=body.revision)
        return store.overview(project_id, state=state)
    except ModelOptionsError as exc:
        raise _http(exc) from exc
