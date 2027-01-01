"""W4723 Blender GLB 匯入端點（最小切片、只 CPU）。

POST /api/scene3d/import（multipart）：收 GLB/gltf/fbx/obj 上傳 →
scene3d_exchange.validate_3d_asset_file() 安全驗證 → import_and_pin_3d_asset()
经 AssetRegistry（行程内記憶體單例）註冊並 pin。

main.py 接線（两行、本切片未提交 main.py——他人 WIP 共存中）：
    from app.api import scene3d_import
    app.include_router(scene3d_import.router, prefix="/api")

上傳根：FILMPRINT_3D_UPLOAD_ROOT 環境變數，預設 backend/data/3d_uploads/。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.encoders import jsonable_encoder

from app.services.asset_registry import AssetRegistry
from app.services.scene3d_exchange import (
    DEFAULT_MAX_ASSET_BYTES,
    SUPPORTED_3D_EXTENSIONS,
    Scene3DExchangeError,
    import_and_pin_3d_asset,
    validate_3d_asset_file,
)

router = APIRouter(prefix="/scene3d", tags=["scene3d"])

# 行程内單例：pin 於服務生命周期内有效（K03 AssetRegistry 為記憶體實作）。
_REGISTRY = AssetRegistry()

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CHUNK = 1024 * 1024


def _upload_root() -> Path:
    env = os.environ.get("FILMPRINT_3D_UPLOAD_ROOT", "").strip()
    root = Path(env) if env else Path(__file__).resolve().parents[2] / "data" / "3d_uploads"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _reject(exc: Scene3DExchangeError) -> HTTPException:
    return HTTPException(status_code=422, detail={
        "code": exc.code, "message": str(exc), "details": exc.details,
    })


@router.post("/import")
async def import_scene3d_asset(
    file: UploadFile = File(...),
    asset_id: str = Form(...),
    project_id: str = Form("0"),
    holder: str = Form("scene3d_import"),
) -> dict[str, Any]:
    """上傳 3D 資產档 → 驗證 → 註冊並 pin。錯誤一律 422＋穩定錯誤码。"""
    if not _ID_RE.match(asset_id or ""):
        raise HTTPException(status_code=422, detail={"code": "INVALID_ASSET_ID",
                                                       "message": "asset_id must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}"})
    if not _ID_RE.match(holder or ""):
        raise HTTPException(status_code=422, detail={"code": "INVALID_HOLDER",
                                                       "message": "holder must match the asset_id pattern"})
    raw_name = Path(file.filename or "").name  # 剥路徑，防 traversal
    ext = Path(raw_name).suffix.lower()
    if ext not in SUPPORTED_3D_EXTENSIONS:
        raise HTTPException(status_code=422, detail={
            "code": "UNSUPPORTED_3D_FORMAT",
            "message": f"unsupported extension: {ext or '<none>'}",
            "details": {"supported": list(SUPPORTED_3D_EXTENSIONS)},
        })
    root = _upload_root()
    target = root / f"{asset_id}{ext}"
    written = 0
    try:
        with target.open("wb") as fh:
            while True:
                chunk = await file.read(_CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > DEFAULT_MAX_ASSET_BYTES:
                    raise Scene3DExchangeError("ASSET_TOO_LARGE",
                                               f"upload exceeds {DEFAULT_MAX_ASSET_BYTES} bytes")
                fh.write(chunk)
    except Scene3DExchangeError as exc:
        target.unlink(missing_ok=True)
        raise _reject(exc) from exc
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail={"code": "WRITE_FAILED", "message": str(exc)[:200]}) from exc
    try:
        result = import_and_pin_3d_asset(
            _REGISTRY,
            asset_id=asset_id,
            project_id=project_id,
            file_path=target,
            allowed_root=root,
            holder=holder,
            # provenance 不传：AssetRegistry 会走 validate_license_spec（需 license_id 等完整规格），
            # 最小切片不带 license 元数据；上传来源记录在服务器日志与响应中。
        )
    except Scene3DExchangeError as exc:
        raise _reject(exc) from exc
    return jsonable_encoder({
        "ok": True,
        "asset_id": asset_id,
        "validation": result["validation"],
        "pin": result["pin"],
        "asset": result["asset"],
    })
