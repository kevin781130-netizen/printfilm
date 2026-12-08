"""Engine Controller 的管理端點：引擎規格讀寫、受控目錄瀏覽、模型檔案驗證。

全部端點都要求 Bearer Token；Controller 未設定 Token 時管理端點一律停用（403），
避免任何未驗證的程序改寫啟動命令。啟動命令只由受信任的 Runtime Driver 組成，
所有路徑都必須位於允許目錄（--browse-root）內。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Body, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from app.services.engines.manifest import EngineManifest, parse_manifest
from app.services.engines.paths import AllowedRoots, PathAccessError, check_component, list_directory
from app.services.engines.profile import EngineProfile, engine_slot_for
from app.services.engines.runtimes import RuntimeConfigError, builtin_runtime_drivers

if TYPE_CHECKING:
    from app.services.engine_controller import LocalEngineController

_SYSTEM_TOP_DIRS = {"windows", "users", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information"}
_PATH_FLAGS = ("--diffusion-model", "--llm", "--vae", "--audio-vae", "--lora-model-dir", "--model", "-m", "--clip_l", "--t5xxl")


def derive_browse_roots(specs: dict[str, Any]) -> list[str]:
    """未明確設定允許目錄時，以既有啟動命令中模型路徑的最上層資料夾為預設（排除系統資料夾）。"""
    roots: list[str] = []
    for spec in specs.values():
        command = list(getattr(spec, "command", ()) or ())
        candidates = [command[0]] if command else []
        candidates += [command[i + 1] for i, token in enumerate(command[:-1]) if token in _PATH_FLAGS]
        for raw in candidates:
            path = Path(raw)
            if not path.is_absolute() or len(path.parts) < 3:
                continue
            top = Path(path.parts[0]) / path.parts[1]
            if path.parts[1].casefold() in _SYSTEM_TOP_DIRS:
                continue
            if str(top) not in roots:
                roots.append(str(top))
    return roots


def _drivers() -> dict[str, Any]:
    return {driver.kind: driver for driver in builtin_runtime_drivers()}


def _parse_body(payload: dict[str, Any]) -> tuple[EngineManifest, EngineProfile]:
    try:
        manifest = parse_manifest(payload.get("manifest"), source="request")
        profile = EngineProfile.model_validate(payload.get("profile") or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_PAYLOAD", "message": str(exc)[:300]}) from None
    if (profile.manifest_id, profile.manifest_version) != (manifest.manifest_id, manifest.manifest_version):
        raise HTTPException(status_code=400, detail={"code": "MANIFEST_MISMATCH", "message": "Profile 與 Manifest 版本不符"})
    return manifest, profile


def validate_components(roots: AllowedRoots, manifest: EngineManifest, profile: EngineProfile) -> dict[str, Any]:
    """逐一檢查執行檔、工作目錄與元件；回傳每一項狀態。"""
    result: dict[str, Any] = {}
    exe = check_component(roots, profile.runtime.executable, kind="file", extensions=[], formats=[])
    result["executable"] = {**exe, "label": "Runtime 執行檔", "required": True}
    if profile.runtime.working_dir:
        wd = check_component(roots, profile.runtime.working_dir, kind="dir", extensions=[], formats=[])
        result["working_dir"] = {**wd, "label": "工作目錄", "required": False}
    for component in manifest.components:
        info = check_component(roots, profile.component_paths.get(component.id, ""), kind=component.kind,
                               extensions=component.extensions, formats=list(component.formats))
        result[component.id] = {**info, "label": component.label, "required": component.required}
    return result


def build_spec_dict(roots: AllowedRoots, manifest: EngineManifest, profile: EngineProfile, previous: Any) -> dict[str, Any]:
    """以受信任的 Driver 組出啟動規格；任何路徑不在允許目錄或不存在即拒絕。"""
    driver = _drivers().get(manifest.runtime.kind)
    if driver is None:
        raise HTTPException(status_code=400, detail={"code": "RUNTIME_DRIVER_REQUIRED", "message": f"Controller 不支援 Runtime {manifest.runtime.kind}"})
    checks = validate_components(roots, manifest, profile)
    bad = [f"{info['label']}：{info['message']}" for info in checks.values()
           if info["status"] != "OK" and (info["required"] or info["status"] != "NOT_SET")]
    if bad:
        raise HTTPException(status_code=400, detail={"code": "PATH_VALIDATION_FAILED", "message": "；".join(bad)[:500]})
    try:
        spec = driver.build_launch_spec(manifest, profile)
    except (RuntimeConfigError, ValueError) as exc:
        raise HTTPException(status_code=400, detail={"code": "LAUNCH_SPEC_INVALID", "message": str(exc)}) from None
    if not spec.get("log_file") and previous is not None and getattr(previous, "log_file", ""):
        spec["log_file"] = previous.log_file  # 沿用既有日誌位置
    if spec.get("log_file"):
        log_dir = Path(spec["log_file"]).parent
        if not log_dir.is_dir():
            raise HTTPException(status_code=400, detail={"code": "LOG_DIR_MISSING", "message": "日誌檔所在資料夾不存在"})
    spec["manifest"] = manifest.key
    spec["profile_id"] = profile.id
    spec["profile_revision"] = profile.revision
    return spec


def persist_spec(config_path: Path | None, slot: str, spec: dict[str, Any]) -> bool:
    """原子寫回 Controller 設定檔（保留其他引擎與未知欄位），寫入前備份為 .bak。"""
    if config_path is None:
        return False
    raw: dict[str, Any] = {}
    if config_path.is_file():
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        backup = config_path.with_suffix(config_path.suffix + ".bak")
        backup.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    target = raw["engines"] if isinstance(raw.get("engines"), dict) else raw
    target[slot] = {**(target.get(slot) or {}), **spec}
    tmp = config_path.with_suffix(config_path.suffix + ".tmp")
    tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, config_path)
    return True


def register_management_routes(app: FastAPI, controller: "LocalEngineController") -> None:
    def require_management(authorization: str | None) -> None:
        controller.verify_auth(authorization)
        if not controller.management_enabled:
            raise HTTPException(status_code=403, detail={"code": "MANAGEMENT_DISABLED", "message": "Controller 未設定 Token，管理功能停用"})

    @app.get("/engines")
    async def get_engines(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_management(authorization)
        return {"ok": True, "engines": controller.describe_specs(), "config_persisted": controller.config_path is not None}

    @app.put("/engines/{slot}")
    async def put_engine(slot: str, payload: dict[str, Any] = Body(...), authorization: str | None = Header(default=None)) -> JSONResponse:
        require_management(authorization)
        manifest, profile = _parse_body(payload)
        if engine_slot_for(manifest) != slot:
            raise HTTPException(status_code=400, detail={"code": "SLOT_MISMATCH", "message": f"此 Manifest 屬於 {engine_slot_for(manifest)}"})
        spec_dict = build_spec_dict(controller.browse_roots, manifest, profile, controller.spec_for(slot))
        code, body = await controller.replace_spec(slot, spec_dict)
        if code == 200 and body.get("changed"):
            try:
                body["persisted"] = persist_spec(controller.config_path, slot, spec_dict)
            except (OSError, ValueError) as exc:
                body["persisted"] = False
                body["persist_error"] = type(exc).__name__
        return JSONResponse(status_code=code, content=body)

    @app.get("/fs/list")
    async def fs_list(path: str = Query(default=""), extensions: str = Query(default=""),
                      authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_management(authorization)
        exts = [item.strip() for item in extensions.split(",") if item.strip()]
        try:
            return {"ok": True, **list_directory(controller.browse_roots, path, extensions=exts)}
        except PathAccessError as exc:
            raise HTTPException(status_code=403 if exc.code == "PATH_OUTSIDE_ROOTS" else 400,
                                detail={"code": exc.code, "message": str(exc)}) from None

    @app.post("/fs/validate")
    async def fs_validate(payload: dict[str, Any] = Body(...), authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_management(authorization)
        manifest, profile = _parse_body(payload)
        return {"ok": True, "components": validate_components(controller.browse_roots, manifest, profile)}
