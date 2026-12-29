"""動畫引擎 selector 路由。

- GET /engines：唯讀，回報可用引擎／版本與穩定錯誤碼；不執行 selector、不回傳任何本機路徑。
- POST /render：導演台派發端點；經 run_selector 呼叫 Node CLI shim，回 {ok, code, fallback} 契約。
  輸出路徑、引擎根、指令、逾時全由伺服器固定；回應不含 runner 訊息或本機路徑。
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.deps import get_current_user
from app.services import engine_selector_client as client

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/engine-selector", tags=["engine-selector"])

TIMEOUT_ENV = "FILMPRINT_ENGINE_TIMEOUT_SEC"
_MAX_INPUT_BYTES = 64 * 1024
_MANIFEST_FILES = {"remotion": "remotion/manifest.json", "motion_canvas": "motioncanvas/manifest.json"}


@router.get("/engines", summary="可用動畫引擎與版本（唯讀 manifest）")
async def list_available_engines(_user=Depends(get_current_user)) -> dict:
    root = os.environ.get(client.ROOT_ENV, "").strip() or None
    return {"selector_configured": client.command_from_env() is not None,
            "engines": client.list_engines(root), "error_codes": list(client.ERROR_CODES)}


class RenderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    engine_id: str = Field(min_length=1, max_length=32)
    input: dict[str, Any]

    @field_validator("input")
    @classmethod
    def _bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > _MAX_INPUT_BYTES:
            raise ValueError("input too large")
        return value


def _failure(code: str, fallback: str | None = None) -> dict:
    return {"ok": False, "code": code, "fallback": fallback}


def _timeout_sec() -> float:
    try:
        value = float(os.environ.get(TIMEOUT_ENV, "").strip() or 600)
    except ValueError:
        return 600.0
    return min(3600.0, max(1.0, value)) if value == value else 600.0


def _load_manifest(root: str, engine_id: str) -> dict | None:
    try:
        data = json.loads((Path(root) / "engines" / _MANIFEST_FILES[engine_id]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _dispatch(body: RenderRequest) -> dict:
    if body.engine_id not in client.KNOWN_ENGINES:
        return _failure("ENGINE_NOT_REGISTERED")
    base = client.command_from_env()
    root = os.environ.get(client.ROOT_ENV, "").strip()
    if base is None or not root or not Path(root).is_dir():
        return _failure("ENGINE_UNAVAILABLE")
    manifest = _load_manifest(root, body.engine_id)
    if manifest is None:
        return _failure("ENGINE_UNAVAILABLE")
    command = [*base, "--output-path", f"out/{uuid.uuid4().hex}.mp4"]
    try:
        out = client.run_selector(manifest, body.input, command=command, timeout_sec=_timeout_sec(), cwd=root)
    except client.EngineSelectorError as exc:
        logger.warning("engine dispatch failed: engine=%s code=%s kind=%s", body.engine_id, exc.code, exc.kind)
        return _failure(exc.code, exc.fallback)
    except Exception:  # noqa: BLE001 - contract: never surface raw errors
        logger.exception("engine dispatch crashed: engine=%s", body.engine_id)
        return _failure("ENGINE_UNAVAILABLE")
    return {"ok": True, "code": None, "fallback": None, **out}


@router.post("/render", summary="導演台：經 selector 派發動畫引擎渲染（回 {ok, code, fallback}）")
async def render_with_engine(body: RenderRequest, _user=Depends(get_current_user)) -> dict:
    return await run_in_threadpool(_dispatch, body)
