"""Free commercial-use resource registry (TVCN free-video-resources) for code_video.

Read-only endpoint serving the registry JSON built by tools/freevr_build_registry.mjs.
Registry path override: FREEVR_REGISTRY env. No GPU, no network.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/free-resources", tags=["free-resources"])
REGISTRY_ENV = "FREEVR_REGISTRY"
DEFAULT_REGISTRY = Path("D:/AI/cache/freevr/registry.json")


def registry_path() -> Path:
    return Path(os.environ.get(REGISTRY_ENV, str(DEFAULT_REGISTRY)))


@router.get("/registry")
def get_registry() -> dict:
    path = registry_path()
    if not path.exists():
        raise HTTPException(status_code=404, detail="registry not built")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail="registry corrupted") from exc
