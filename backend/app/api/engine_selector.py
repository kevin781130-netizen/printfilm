"""動畫引擎 selector 路由。

- GET /engines：唯讀，回報可用引擎／版本與穩定錯誤碼；不執行 selector、不回傳任何本機路徑。
- POST /render：導演台派發端點；經 run_selector 呼叫 Node CLI shim，回 {ok, code, fallback} 契約。
  輸出路徑、引擎根、指令、逾時全由伺服器固定；回應不含 runner 訊息或本機路徑。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.deps import get_current_user
from app.services import engine_selector_client as client
from app.services.storage import STATIC_ROOT

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/engine-selector", tags=["engine-selector"])

TIMEOUT_ENV = "FILMPRINT_ENGINE_TIMEOUT_SEC"
_MAX_INPUT_BYTES = 64 * 1024
_MAX_PREVIEW_BYTES = 256 * 1024 * 1024
_MANIFEST_FILES = {"remotion": "remotion/manifest.json", "motion_canvas": "motioncanvas/manifest.json"}


def _motion_project_ready(root: str) -> bool:
    project = Path(os.environ.get("FILMPRINT_MOTION_CANVAS_PROJECT_ROOT", "").strip() or root)
    return all((project / name).is_file() for name in (
        "montage/build.mjs", "montage/lib.mjs", "src/main.ts",
    ))


def _has_motion_visual(value: Any) -> bool:
    # The configured montage schema supports title/bars/dot, with no visual override.
    if isinstance(value, dict):
        return (
            bool(value.get("visual"))
            or value.get("kind") in ("aureole-lamp", "prism-light", "pulse-grid")
            or any(_has_motion_visual(child) for child in value.values())
        )
    if isinstance(value, list):
        return any(_has_motion_visual(child) for child in value)
    return False


@router.get("/engines", summary="可用動畫引擎與版本（唯讀 manifest）")
async def list_available_engines(_user=Depends(get_current_user)) -> dict:
    root = os.environ.get(client.ROOT_ENV, "").strip() or None
    configured = client.command_from_env() is not None
    engines = client.list_engines(root)
    for engine in engines:
        if engine["id"] == "motion_canvas":
            engine["available"] = bool(configured and root and engine["available"] and _motion_project_ready(root))
    return {"selector_configured": configured,
            "engines": engines, "error_codes": list(client.ERROR_CODES)}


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
    except FileNotFoundError:
        if engine_id != "motion_canvas":
            return None
        entry = next(item for item in client.list_engines(root) if item["id"] == engine_id)
        if not entry["available"]:
            return None
        return {"schema_version": 1, "engine": {
            "id": engine_id, "version": entry["version"],
            "cli": {"binary": "node", "render": "montage/build.mjs",
                    "params": ["--input", "--output", "--fps", "--width", "--height", "--duration"]},
            "input_contract": ["scene_id", "props_json", "fps", "width", "height", "duration_sec"],
            "output_contract": ["rendered_path", "codec", "width", "height", "fps", "frame_count", "duration_sec", "sha256"],
            "capabilities": ["programmatic_montage_render"],
        }}
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _publish_preview(out: dict, cwd: Path, output_path: Path, motion_root: Path) -> str | None:
    """Publish only the server-owned render location, with an atomic final name."""
    try:
        reported = Path(out["output_contract"]["rendered_path"])
        if ".." in reported.parts:
            return None
        source = (cwd / reported).resolve(strict=True)
        if out["engine_id"] == "motion_canvas":
            parts = source.relative_to(motion_root).parts
            if len(parts) != 3 or not parts[0].startswith("motion-canvas-") or parts[1:] != ("rendered", "master.mp4"):
                return None
        elif source != cwd / output_path:
            return None
        if not source.is_file() or not 0 < source.stat().st_size <= _MAX_PREVIEW_BYTES:
            return None

        static = STATIC_ROOT.resolve()
        target = static / "generated" / "code_video"
        if target.resolve() != target:
            return None
        target.mkdir(parents=True, exist_ok=True)
        name = f"{uuid.uuid4().hex}.mp4"
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=target, suffix=".part", delete=False) as pending:
                temp = Path(pending.name)
                with source.open("rb") as rendered:
                    shutil.copyfileobj(rendered, pending)
            temp.replace(target / name)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return f"/static/generated/code_video/{name}"
    except (KeyError, TypeError, OSError, RuntimeError, ValueError):
        return None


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
    if body.engine_id == "motion_canvas":
        if not _motion_project_ready(root):
            return _failure("ENGINE_UNAVAILABLE")
        props = body.input.get("props_json")
        if isinstance(props, str):
            try:
                props = json.loads(props)
            except (ValueError, RecursionError):
                return _failure("INPUT_INVALID")
        if _has_motion_visual(body.input) or _has_motion_visual(props):
            return _failure("INPUT_INVALID")
    output_path = Path("out") / f"{uuid.uuid4().hex}.mp4"
    command = [*base, "--output-path", output_path.as_posix()]
    try:
        configured = os.environ.get(f"FILMPRINT_{body.engine_id.upper()}_PROJECT_ROOT", "").strip()
        cwd = Path(configured or root).resolve(strict=True)
        if not cwd.is_dir():
            return _failure("ENGINE_UNAVAILABLE")
        motion_root = cwd / "out"
        if motion_root.resolve() != motion_root:
            return _failure("ENGINE_UNAVAILABLE")
        if body.engine_id == "motion_canvas":
            motion_root.mkdir(exist_ok=True)
            motion_root = motion_root / output_path.stem
            motion_root.mkdir()
            command.extend(("--output-root", str(motion_root)))
        elif configured and body.input.get("scene_id") == "ScienceExplainer":
            manifest["engine"]["cli"]["entry"] = "src/index.jsx"
        out = client.run_selector(manifest, body.input, command=command, timeout_sec=_timeout_sec(), cwd=str(cwd))
    except client.EngineSelectorError as exc:
        logger.warning("engine dispatch failed: engine=%s code=%s kind=%s", body.engine_id, exc.code, exc.kind)
        return _failure(exc.code, exc.fallback)
    except Exception:  # noqa: BLE001 - contract: never surface raw errors
        logger.exception("engine dispatch crashed: engine=%s", body.engine_id)
        return _failure("ENGINE_UNAVAILABLE")
    url = _publish_preview(out, cwd, output_path, motion_root)
    contract = out["output_contract"]
    reported = Path(contract["rendered_path"])
    if reported.is_absolute() or ".." in reported.parts:
        contract = {**contract, "rendered_path": url or ""}
    result = {"ok": True, "code": None, "fallback": None, **out, "output_contract": contract}
    if url:
        result["preview_url"] = url
    return result


@router.post("/render", summary="導演台：經 selector 派發動畫引擎渲染（回 {ok, code, fallback}）")
async def render_with_engine(body: RenderRequest, _user=Depends(get_current_user)) -> dict:
    return await run_in_threadpool(_dispatch, body)


# W4371：逐鏡工作流（/engine-selector/shots/...）掛在同一個 selector 路由下，main.py 不用改。
from app.api.code_video_shots import shots_router as _shots_router  # noqa: E402

router.include_router(_shots_router)
