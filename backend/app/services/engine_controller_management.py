"""Engine Controller 的管理端點：引擎規格讀寫、受控目錄瀏覽、模型檔案驗證。

全部端點都要求 Bearer Token；Controller 未設定 Token 時管理端點一律停用（403），
避免任何未驗證的程序改寫啟動命令。啟動命令只由受信任的本機 EngineRegistry Manifest
與 Runtime Driver 組成，所有模型、執行檔與日誌路徑都必須位於明確允許的目錄內。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Body, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from app.services.engines.manifest import EngineManifest, parse_manifest
from app.services.engines.paths import (
    AllowedRoots,
    PathAccessError,
    check_component,
    check_executable,
    check_log_file,
    list_directory,
    resolve_log_file,
)
from app.services.engines.profile import EngineProfile, engine_slot_for
from app.services.engines.registry import EngineRegistryError, get_engine_registry
from app.services.engines.runtimes import RuntimeConfigError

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


def _resolve_trusted_manifest(registry: Any, payload: dict[str, Any]) -> tuple[EngineManifest, EngineProfile]:
    """從本機受信任 EngineRegistry 解析 Manifest；絕不信任 HTTP 請求提供的任意 Manifest 或 command_template。"""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail={"code": "INVALID_PAYLOAD", "message": "請求內容必須是 JSON 物件"})
    try:
        profile = EngineProfile.model_validate(payload.get("profile") or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "INVALID_PAYLOAD", "message": str(exc)[:300]}) from None
    try:
        trusted = registry.manifest(profile.manifest_id, profile.manifest_version)
    except EngineRegistryError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "MANIFEST_NOT_TRUSTED", "message": f"本機未註冊受信任的 Manifest：{profile.manifest_key}（{exc.code}）"},
        ) from None
    if trusted.test_only:
        raise HTTPException(
            status_code=400,
            detail={"code": "MANIFEST_NOT_TRUSTED", "message": f"測試用 Manifest 不可用於 Controller：{profile.manifest_key}"},
        )
    if (trusted.manifest_id, trusted.manifest_version) != (profile.manifest_id, profile.manifest_version):
        raise HTTPException(
            status_code=400,
            detail={"code": "MANIFEST_NOT_TRUSTED", "message": f"受信任 Manifest 版本與 Profile 不符：{profile.manifest_key}"},
        )
    raw_manifest = payload.get("manifest")
    if raw_manifest is not None:
        try:
            supplied = parse_manifest(raw_manifest, source="request")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "INVALID_PAYLOAD", "message": str(exc)[:300]}) from None
        if (supplied.manifest_id, supplied.manifest_version) != (trusted.manifest_id, trusted.manifest_version):
            raise HTTPException(status_code=400, detail={"code": "MANIFEST_MISMATCH", "message": "Profile 與 Manifest 版本不符"})
        if supplied.model_dump(mode="json") != trusted.model_dump(mode="json"):
            raise HTTPException(
                status_code=400,
                detail={"code": "MANIFEST_TAMPERED", "message": "請求中的 Manifest 與本機受信任註冊版本不符，已拒絕"},
            )
    return trusted, profile


def _profile_protected_paths(profile: EngineProfile) -> tuple[str, ...]:
    paths: list[str] = []
    if profile.runtime.executable:
        paths.append(profile.runtime.executable)
    if profile.runtime.working_dir:
        paths.append(profile.runtime.working_dir)
    for value in profile.component_paths.values():
        if str(value or "").strip():
            paths.append(str(value))
    return tuple(paths)


_VALUE_LOOKS_LIKE_FILE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,9}$")


def check_working_dir(roots: AllowedRoots, raw_path: str, exe_check: dict[str, Any]) -> dict[str, Any]:
    """R-01：工作目錄只能是受信任執行檔所在的資料夾，避免從請求指定的目錄載入 DLL 或相對路徑檔案。"""
    info = check_component(roots, raw_path, kind="dir", extensions=[], formats=[])
    if info["status"] != "OK":
        return info
    exe_path = str(exe_check.get("path") or "")
    if exe_check.get("status") != "OK" or not exe_path:
        # 執行檔本身未通過時由執行檔的錯誤代表此次失敗，工作目錄標示為待確認
        return {**info, "status": "DEPENDS_ON_EXECUTABLE", "message": "執行檔未通過驗證，無法確認工作目錄"}
    if os.path.normcase(os.path.normpath(info["path"])) != os.path.normcase(os.path.normpath(str(Path(exe_path).parent))):
        return {**info, "status": "WORKING_DIR_NOT_TRUSTED", "message": "工作目錄只能是 Runtime 執行檔所在的資料夾"}
    return info


def check_trusted_runtime_identity(kind: str, profile: EngineProfile, identity: dict[str, Any] | None) -> dict[str, Any]:
    """直譯器型 Runtime（ComfyUI）的執行檔檢查：Profile 不能指定任意 python／腳本。

    - external 模式：不啟動程序，不需要執行檔。
    - managed 模式：Controller 本機設定必須有通過啟動驗證的 trusted_runtimes.<kind>；Profile 的 executable
      只能留空或等於該身分的 python 路徑，入口腳本固定為該身分的 entry。
    """
    from app.services.engines.runtimes import RuntimeConfigError, runtime_mode

    base: dict[str, Any] = {"path": "", "exists": False, "kind_ok": False, "extension_ok": None, "format": None,
                            "format_ok": None, "size_bytes": None}
    try:
        mode = runtime_mode(profile)
    except RuntimeConfigError as exc:
        return {**base, "status": "INVALID_RUNTIME_MODE", "message": str(exc)}
    if mode == "external":
        return {**base, "exists": True, "kind_ok": True, "status": "OK", "message": "External 模式：使用已在執行的 Runtime，不由 Controller 啟動"}
    if not identity or not identity.get("python") or not identity.get("entry"):
        return {**base, "status": "TRUSTED_RUNTIME_NOT_CONFIGURED",
                "message": f"Controller 本機設定未提供受信任的 {kind} Runtime（trusted_runtimes.{kind}）"}
    python = str(identity["python"])
    requested = str(profile.runtime.executable or "").strip().strip('"')
    if requested and os.path.normcase(os.path.normpath(requested)) != os.path.normcase(os.path.normpath(python)):
        return {**base, "path": requested, "status": "EXECUTABLE_NOT_TRUSTED_RUNTIME",
                "message": "執行檔必須是 Controller 本機設定的受信任 Runtime，不能由設定檔另外指定"}
    return {**base, "path": python, "exists": True, "kind_ok": True, "status": "OK",
            "message": f"受信任 {kind} Runtime（SHA256 已於 Controller 啟動時核對）"}


def check_extra_args(tokens: list[str], allowed_flags: frozenset[str]) -> dict[str, Any]:
    """R-01：額外參數只能使用受信任 Manifest 宣告的旗標；值不可像路徑、檔名或磁碟機相對路徑。"""
    result: dict[str, Any] = {"path": " ".join(tokens), "exists": True, "kind_ok": True, "status": "OK", "message": "符合受信任旗標"}
    for token in tokens:
        text = str(token)
        if text.startswith("-"):
            flag = text.split("=", 1)[0]
            if flag not in allowed_flags:
                allowed = "、".join(sorted(allowed_flags)) or "（此 Manifest 未開放任何額外旗標）"
                return {**result, "kind_ok": False, "status": "EXTRA_ARG_NOT_ALLOWED",
                        "message": f"額外旗標 {flag} 未經受信任 Manifest 宣告；允許：{allowed}"}
            value = text.split("=", 1)[1] if "=" in text else ""
        else:
            value = text
        if value and (":" in value or _VALUE_LOOKS_LIKE_FILE.search(value)):
            return {**result, "kind_ok": False, "status": "EXTRA_ARG_NOT_ALLOWED",
                    "message": f"額外參數值 {value!r} 看起來是路徑或檔名，已拒絕"}
    return result


def check_option_values(manifest: EngineManifest, profile: EngineProfile) -> dict[str, Any]:
    """R-01：自由文字選項（type=string）的值會直接進入 argv，套用與額外參數相同的規則：
    不得以「-」開頭（偽造旗標）、不得含「:」（磁碟機或 ADS）、不得像檔名。"""
    result: dict[str, Any] = {"path": "", "exists": True, "kind_ok": True, "status": "OK", "message": "選項值合法"}
    for option in manifest.options:
        if option.type != "string" or not option.binding:
            continue
        raw = profile.options.get(option.id, option.default)
        value = "" if raw is None else str(raw).strip()
        if value and (value.startswith("-") or ":" in value or _VALUE_LOOKS_LIKE_FILE.search(value)):
            return {**result, "path": option.id, "kind_ok": False, "status": "OPTION_VALUE_NOT_ALLOWED",
                    "message": f"選項「{option.label}」的值 {value!r} 看起來是旗標、路徑或檔名，已拒絕"}
    return result


def validate_components(
    roots: AllowedRoots,
    manifest: EngineManifest,
    profile: EngineProfile,
    *,
    log_roots: AllowedRoots | None = None,
    trusted_legacy_log: Path | None = None,
    trusted_existing_executable: str = "",
    forbidden_log_paths: tuple[Path, ...] = (),
    registry: Any | None = None,
    trusted_runtimes: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """逐一檢查執行檔（受信任白名單或受信任 Runtime 身分）、工作目錄、日誌路徑（獨立 log_roots）與元件。"""
    active_registry = registry if registry is not None else get_engine_registry()
    allowed_exe_names: tuple[str, ...] = tuple(getattr(manifest.runtime, "allowed_executables", None) or ())
    allowed_flags: frozenset[str] = frozenset(getattr(manifest.runtime, "allowed_extra_args", None) or ())
    driver = None
    try:
        driver = active_registry.runtime_for(manifest)
        allowed_exe_names = driver.trusted_executable_names(manifest)
        allowed_flags = driver.trusted_extra_flags(manifest)
    except EngineRegistryError:
        pass

    result: dict[str, Any] = {}
    if driver is not None and getattr(driver, "requires_trusted_identity", False):
        # R-01（直譯器型 Runtime）：不放寬直譯器禁令；python 與入口腳本只能是 Controller 本機設定的受信任身分
        exe = check_trusted_runtime_identity(driver.kind, profile, (trusted_runtimes or {}).get(driver.kind))
    else:
        # R-01：執行檔一律依受信任白名單檢查；沒有白名單（例如尚無 Driver 的 Runtime）即回報 EXECUTABLE_ALLOWLIST_EMPTY
        exe = check_executable(
            roots,
            profile.runtime.executable,
            allowed_names=allowed_exe_names,
            trusted_existing_path=trusted_existing_executable,
        )
    result["executable"] = {**exe, "label": "Runtime 執行檔", "required": True}
    if profile.runtime.working_dir and not getattr(driver, "requires_trusted_identity", False):
        wd = check_working_dir(roots, profile.runtime.working_dir, exe)
        result["working_dir"] = {**wd, "label": "工作目錄", "required": False}
    if profile.runtime.extra_args:
        result["extra_args"] = {**check_extra_args(profile.runtime.extra_args, allowed_flags),
                                "label": "額外參數", "required": False}
    option_check = check_option_values(manifest, profile)
    if option_check["status"] != "OK":
        result["options"] = {**option_check, "label": "Runtime 選項", "required": False}
    if profile.runtime.log_file:
        # D-01 / D-04：log_roots 與 browse_roots 嚴格分離，未設定時為空允許集（fail closed）
        effective_log_roots = log_roots if log_roots is not None else AllowedRoots(())
        all_forbidden = (*forbidden_log_paths, *(Path(p) for p in _profile_protected_paths(profile)))
        log_info = check_log_file(
            effective_log_roots,
            profile.runtime.log_file,
            trusted_legacy_path=trusted_legacy_log,
            forbidden_paths=all_forbidden,
        )
        result["log_file"] = {**log_info, "label": "日誌檔案", "required": False}
    for component in manifest.components:
        info = check_component(roots, profile.component_paths.get(component.id, ""), kind=component.kind,
                               extensions=component.extensions, formats=list(component.formats))
        result[component.id] = {**info, "label": component.label, "required": component.required}
    return result


def build_spec_dict(
    roots: AllowedRoots,
    manifest: EngineManifest,
    profile: EngineProfile,
    previous: Any,
    *,
    log_roots: AllowedRoots | None = None,
    trusted_legacy_log: Path | None = None,
    trusted_existing_executable: str = "",
    forbidden_log_paths: tuple[Path, ...] = (),
    log_roots_disabled: bool = False,
    registry: Any | None = None,
    trusted_runtimes: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """以受信任的 Registry Driver 與受信任執行檔／日誌邊界組出啟動規格；任何違規即 fail closed。"""
    active_registry = registry if registry is not None else get_engine_registry()
    try:
        driver = active_registry.runtime_for(manifest)
    except EngineRegistryError:
        raise HTTPException(
            status_code=400,
            detail={"code": "RUNTIME_DRIVER_REQUIRED", "message": f"Controller 不支援 Runtime {manifest.runtime.kind}"},
        ) from None
    effective_log_roots = AllowedRoots(()) if log_roots_disabled else (log_roots if log_roots is not None else AllowedRoots(()))
    effective_legacy_log = None if log_roots_disabled else trusted_legacy_log
    all_forbidden = (*forbidden_log_paths, *(Path(p) for p in _profile_protected_paths(profile)))

    checks = validate_components(
        roots,
        manifest,
        profile,
        log_roots=effective_log_roots,
        trusted_legacy_log=effective_legacy_log,
        trusted_existing_executable=trusted_existing_executable,
        forbidden_log_paths=forbidden_log_paths,
        registry=active_registry,
        trusted_runtimes=trusted_runtimes,
    )
    bad = [f"{info['label']}：{info['message']}" for info in checks.values()
           if info["status"] != "OK" and (info["required"] or info["status"] != "NOT_SET")]
    if bad:
        trust_codes = {"EXECUTABLE_NOT_ALLOWED", "EXECUTABLE_FORBIDDEN", "EXECUTABLE_ALLOWLIST_EMPTY",
                       "WORKING_DIR_NOT_TRUSTED", "EXTRA_ARG_NOT_ALLOWED", "OPTION_VALUE_NOT_ALLOWED",
                       "TRUSTED_RUNTIME_NOT_CONFIGURED", "EXECUTABLE_NOT_TRUSTED_RUNTIME", "INVALID_RUNTIME_MODE"}
        for key in ("executable", "working_dir", "extra_args", "options"):
            status = checks.get(key, {}).get("status", "")
            if status in trust_codes:
                raise HTTPException(status_code=400, detail={"code": status, "message": "；".join(bad)[:500]})
        log_status = checks.get("log_file", {}).get("status", "OK")
        if log_status not in {"OK", "NOT_SET"} and all(
            checks[key]["status"] in {"OK", "NOT_SET"} for key in checks if key != "log_file"
        ):
            # 維持既有錯誤碼；只有日誌路徑不合格時，以 reason 附上具體原因（例如 NO_ALLOWED_ROOTS）
            raise HTTPException(status_code=400, detail={"code": "PATH_VALIDATION_FAILED", "reason": log_status,
                                                         "message": "；".join(bad)[:500]})
        raise HTTPException(status_code=400, detail={"code": "PATH_VALIDATION_FAILED", "message": "；".join(bad)[:500]})
    identity_driver = getattr(driver, "requires_trusted_identity", False)
    try:
        if identity_driver:
            spec = driver.build_launch_spec(manifest, profile, trusted=(trusted_runtimes or {}).get(driver.kind) or {})
        else:
            spec = driver.build_launch_spec(manifest, profile)
    except (RuntimeConfigError, ValueError) as exc:
        raise HTTPException(status_code=400, detail={"code": "LAUNCH_SPEC_INVALID", "message": str(exc)}) from None
    if not identity_driver:
        # 使用經 R-01 驗證並正規化後的執行檔真實路徑
        spec["command"] = [checks["executable"]["path"], *spec["command"][1:]]
    requested_log = profile.runtime.log_file.strip()
    if requested_log:
        try:
            spec["log_file"] = str(
                resolve_log_file(
                    effective_log_roots,
                    requested_log,
                    trusted_legacy_path=effective_legacy_log,
                    forbidden_paths=all_forbidden,
                )
            )
        except PathAccessError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from None
    elif not log_roots_disabled and previous is not None and getattr(previous, "log_file", ""):
        # Profile 未指定 log_file 時，沿用 Controller 本機設定檔既有受信任日誌（仍完整重驗證）
        try:
            spec["log_file"] = str(
                resolve_log_file(
                    effective_log_roots,
                    previous.log_file,
                    trusted_legacy_path=effective_legacy_log,
                    forbidden_paths=all_forbidden,
                )
            )
        except PathAccessError as exc:
            raise HTTPException(status_code=400, detail={"code": exc.code, "message": str(exc)}) from None
    elif log_roots_disabled:
        spec.pop("log_file", None)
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
        manifest, profile = _resolve_trusted_manifest(controller.engine_registry, payload)
        if engine_slot_for(manifest) != slot:
            raise HTTPException(status_code=400, detail={"code": "SLOT_MISMATCH", "message": f"此 Manifest 屬於 {engine_slot_for(manifest)}"})
        spec_dict = build_spec_dict(
            controller.browse_roots,
            manifest,
            profile,
            controller.spec_for(slot),
            log_roots=controller.log_roots,
            trusted_legacy_log=controller.trusted_legacy_log_for(slot),
            trusted_existing_executable=controller.trusted_legacy_executable_for(slot),
            forbidden_log_paths=controller.protected_log_targets(),
            log_roots_disabled=controller.log_roots_mode == "disabled",
            registry=controller.engine_registry,
            trusted_runtimes=controller.trusted_runtimes,
        )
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
        manifest, profile = _resolve_trusted_manifest(controller.engine_registry, payload)
        slot = engine_slot_for(manifest)
        return {
            "ok": True,
            "components": validate_components(
                controller.browse_roots,
                manifest,
                profile,
                log_roots=controller.log_roots,
                trusted_legacy_log=controller.trusted_legacy_log_for(slot),
                trusted_existing_executable=controller.trusted_legacy_executable_for(slot),
                forbidden_log_paths=controller.protected_log_targets(),
                registry=controller.engine_registry,
                trusted_runtimes=controller.trusted_runtimes,
            ),
        }
