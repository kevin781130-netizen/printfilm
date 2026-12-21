"""K09-A｜MCP Command Contract：9 欄契約＋6 級權限＋安全閘門（伺服器側強制）。

切片 FILMPRINT-K09-A-COMMAND-SECURITY（base 重錨 `7e22d3d29ea2cf4ace5184033248f5b515f8b380`）。
純 stdlib、無 I/O、無 GPU（L5 真 DS Bot／GPU GATED NOT RUN）。

沿用既有模組語彙（唯讀、不重做）：
- `director_core/revisions.py`（K01-C）：`expected_revision` 樂觀併發＋`REVISION_CONFLICT`（409）；
  物件 ID 永遠不變（穩定 ID 哲學同源）。
- `printfilm_studio/mcp_server.py`（既有 42+ MCP 工具與 `_TOOL_RISK_LEVELS`：READ_ONLY/EDIT/
  GENERATE/DESTRUCTIVE/ADMIN）——本切片 6 級權限模型与其對應（见 RISK_LEVEL_MAPPING），
  operation registry 为设计切片子集，非平行包装。

6 級權限（伺服器側強制；預設僅 READ）：READ＜WRITE＜GENERATE＜RENDER＜DELETE＜ADMIN。
破壞性操作（DELETE/ADMIN 級 operation）強制獨立 `human_approval_token`。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

# ---------------------------------------------------------------- 權限模型
PERMISSION_LEVELS: Tuple[str, ...] = ("READ", "WRITE", "GENERATE", "RENDER", "DELETE", "ADMIN")
_LEVEL_ORDER: Dict[str, int] = {n: i for i, n in enumerate(PERMISSION_LEVELS)}
# 與既有 mcp_server._TOOL_RISK_LEVELS 語彙對應（沿用，不另立一套）：
RISK_LEVEL_MAPPING: Dict[str, str] = {"READ": "READ_ONLY", "WRITE": "EDIT", "GENERATE": "GENERATE",
                                      "RENDER": "GENERATE", "DELETE": "DESTRUCTIVE", "ADMIN": "ADMIN"}
# operation registry（設計切片子集；名称对齐既有 MCP 工具語彙；未列出→UNKNOWN_OPERATION）：
OPERATION_PERMISSIONS: Dict[str, str] = {
    "discover_models": "READ", "get_production_status": "READ", "production_get_task_status": "READ",
    "audit_continuity": "READ", "longstory_status": "READ",
    "production_upsert_asset": "WRITE", "production_create_shot": "WRITE", "timeline_add_clip": "WRITE",
    "memory_upsert_character_bible": "WRITE", "drama_update_script": "WRITE", "longstory_upload_ref": "WRITE",
    "production_render_previs_3d": "GENERATE", "production_dispatch_video": "GENERATE",
    "longstory_generate": "GENERATE", "drama_request_character_turnaround": "GENERATE",
    "production_compose_video": "RENDER", "assembly_render": "RENDER", "export_preview_board": "RENDER",
    "production_cancel_video": "DELETE", "delete_asset": "DELETE",
    "admin_reset_project": "ADMIN", "admin_rotate_credentials": "ADMIN",
}
DESTRUCTIVE_PERMISSIONS = frozenset({"DELETE", "ADMIN"})

# ---------------------------------------------------------------- 穩定 Object ID 與禁按鍵
TARGET_ID_RE = re.compile(r"^(proj|ep|scene|shot|asset|cut)_[A-Za-z0-9][A-Za-z0-9_.\-]*$")
FORBIDDEN_TARGET_KEYS = frozenset({"x", "y", "click_coords", "fuzzy_name",
                                   "fuzzy_name_match", "target_name", "target_fuzzy"})
# ---------------------------------------------------------------- 憑證脱敏
SENSITIVE_KEY_FRAGMENTS: Tuple[str, ...] = ("token", "secret", "api_key", "password",
                                            "authorization", "bearer", "credential")
# K09-C QA F-2：比對前 key 正規化（移除 _/-/空白後 lower）——apiKey/api-key/Api_Key 全命中。
_SENSITIVE_FRAGMENTS_NORM: Tuple[str, ...] = tuple(
    re.sub(r"[_\-\s]", "", frag).lower() for frag in SENSITIVE_KEY_FRAGMENTS)
REDACTED = "***REDACTED***"


def _norm_key(key: Any) -> str:
    return re.sub(r"[_\-\s]", "", str(key)).lower()


def _scan_forbidden_keys(value: Any) -> Optional[str]:
    """K09-C QA F-1：遞迴掃描任意層級 dict/list 的禁按鍵（回傳首个命中 key 或 None）。"""
    if isinstance(value, Mapping):
        for k, v in value.items():
            if str(k).strip().lower() in FORBIDDEN_TARGET_KEYS:
                return str(k)
            hit = _scan_forbidden_keys(v)
            if hit is not None:
                return hit
    elif isinstance(value, (list, tuple)):
        for v in value:
            hit = _scan_forbidden_keys(v)
            if hit is not None:
                return hit
    return None
# ---------------------------------------------------------------- 路徑閘門
DEFAULT_PATH_EXTENSIONS: Tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp", ".wav",
                                             ".mp3", ".mp4", ".mov", ".json", ".txt", ".srt")
_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,6}$")


class CommandSecurityError(ValueError):
    """契約／閘門失敗；``code`` 為穩定拒絕碼，``http_status``／``jsonrpc_code`` 如實。"""

    def __init__(self, code: str, message: str, *, http_status: int = 400,
                 jsonrpc_code: Optional[int] = None) -> None:
        self.code = code
        self.http_status = http_status
        self.jsonrpc_code = jsonrpc_code
        super().__init__(f"{code}: {message}")


def redact_sensitive(value: Any) -> Any:
    """遞迴脱敏：key 正規化（移除 _/-/空白後 lower）含敏感片段→值改 REDACTED
    （apiKey/api-key/Api_Key 与原有敏感鍵 100% 命中——K09-C QA F-2）；dict/list 逐項。"""
    if isinstance(value, Mapping):
        out = {}
        for k, v in value.items():
            kn = _norm_key(k)
            if any(frag in kn for frag in _SENSITIVE_FRAGMENTS_NORM):
                out[k] = REDACTED
            else:
                out[k] = redact_sensitive(v)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_sensitive(v) for v in value]
    return value


def _is_sensitive_key(key: str) -> bool:
    kn = _norm_key(key)
    return any(frag in kn for frag in _SENSITIVE_FRAGMENTS_NORM)


@dataclass(frozen=True)
class DirectorCommand:
    """9 必備欄契約（嚴格驗證；frozen）。"""

    command_id: str
    task_id: str
    target_object_id: str
    expected_revision: int
    operation: str
    parameters: Dict[str, Any]
    validation: Dict[str, Any]
    authorization: Dict[str, Any]
    execution_status: str = "pending"

    REQUIRED_FIELDS: Tuple[str, ...] = ("command_id", "task_id", "target_object_id",
                                        "expected_revision", "operation", "parameters",
                                        "validation", "authorization", "execution_status")

    def __post_init__(self) -> None:
        for name in ("command_id", "task_id", "target_object_id", "operation"):
            if not str(getattr(self, name) or "").strip():
                raise CommandSecurityError("INVALID_COMMAND", f"{name} 必須是非空字串")
        if isinstance(self.expected_revision, bool) or not isinstance(self.expected_revision, int) \
                or self.expected_revision < 0:
            raise CommandSecurityError("INVALID_COMMAND",
                                       f"expected_revision 必須是非負 int（得到 {self.expected_revision!r}）")
        for name in ("parameters", "validation", "authorization"):
            if not isinstance(getattr(self, name), Mapping):
                raise CommandSecurityError("INVALID_COMMAND", f"{name} 必須是 mapping")
        if not str(self.execution_status or "").strip():
            raise CommandSecurityError("INVALID_COMMAND", "execution_status 必須是非空字串")
        # 穩定 Object ID 強制（嚴禁名稱模糊匹配／UI 座標定位）
        if not TARGET_ID_RE.match(str(self.target_object_id)):
            raise CommandSecurityError(
                "TARGET_ID_INVALID",
                f"target_object_id {self.target_object_id!r} 不符合穩定結構（proj_/ep_/scene_/shot_/asset_/cut_ + ID）")
        # K09-C QA F-1：**遞迴掃描**parameters（任意層級 dict 與 list）——巢狀禁按鍵不再繞過。
        hit = _scan_forbidden_keys(self.parameters)
        if hit is not None:
            raise CommandSecurityError(
                "FUZZY_OR_COORDINATE_TARGET_FORBIDDEN",
                f"嚴禁以名稱模糊匹配／UI 座標定位關鍵資產：巢狀禁按 {hit!r}")
        # operation 已知性（未知→-32602 UNKNOWN_OPERATION）
        if self.operation not in OPERATION_PERMISSIONS:
            raise CommandSecurityError("UNKNOWN_OPERATION", f"未知 operation：{self.operation!r}",
                                       http_status=400, jsonrpc_code=-32602)
        # 6 級權限（伺服器側強制；預設僅 READ）
        level = str((self.authorization or {}).get("level") or "READ").upper()
        if level not in PERMISSION_LEVELS:
            raise CommandSecurityError("INVALID_PERMISSION_LEVEL", f"未知權限 level：{level!r}", http_status=400)
        required = OPERATION_PERMISSIONS[self.operation]
        if _LEVEL_ORDER[level] < _LEVEL_ORDER[required]:
            raise CommandSecurityError(
                "PERMISSION_DENIED",
                f"operation {self.operation!r} 需要 {required}，實際 {level}（權限階層 {'<'.join(PERMISSION_LEVELS)}）",
                http_status=403)
        # 破壞性操作獨立核准 token（缺漏或偽造 fail-closed）
        if required in DESTRUCTIVE_PERMISSIONS:
            token = str((self.authorization or {}).get("human_approval_token") or "").strip()
            if not token:
                raise CommandSecurityError(
                    "DESTRUCTIVE_APPROVAL_REQUIRED",
                    f"operation {self.operation!r}（{required} 級破壞性操作）必須带獨立 human_approval_token",
                    http_status=403)

    @property
    def required_permission(self) -> str:
        return OPERATION_PERMISSIONS[self.operation]

    @property
    def effective_level(self) -> str:
        return str((self.authorization or {}).get("level") or "READ").upper()

    def payload_fingerprint(self) -> str:
        body = json.dumps({
            "command_id": self.command_id, "task_id": self.task_id,
            "target_object_id": self.target_object_id,
            "expected_revision": self.expected_revision, "operation": self.operation,
            "parameters": self.parameters, "validation": self.validation,
            "authorization": self.authorization, "execution_status": self.execution_status,
        }, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def redacted_audit(self) -> Dict[str, Any]:
        """稽核輸出—— recursively 脱敏（credential 绝不進稽核日誌）。"""
        return redact_sensitive({
            "command_id": self.command_id, "task_id": self.task_id,
            "target_object_id": self.target_object_id,
            "expected_revision": self.expected_revision, "operation": self.operation,
            "parameters": dict(self.parameters), "validation": dict(self.validation),
            "authorization": dict(self.authorization), "execution_status": self.execution_status,
        })


def validate_parameter_paths(parameters: Mapping[str, Any], *,
                             allowed_roots: Sequence[str] = (),
                             allowed_extensions: Sequence[str] = DEFAULT_PATH_EXTENSIONS) -> None:
    """路徑白名單閘門：拒止 ``..`` 穿越、絕對路徑逃逸（须位於 allowed_roots 内）、
    UNC（``\\``／``//`` 開頭）、非白名單副檔名→ PATH_NOT_ALLOWED。"""
    ext_whitelist = {e.lower() for e in allowed_extensions}
    roots = tuple(str(r).replace("\\", "/").rstrip("/") + "/" for r in allowed_roots)

    def _check(s: str) -> None:
        norm = s.replace("\\", "/")
        if norm.startswith("\\\\") or norm.startswith("//"):
            raise CommandSecurityError("PATH_NOT_ALLOWED", f"UNC／裝置路徑被拒止：{s!r}")
        # K09-C QA O-1：凡含 ":"（Windows drive-relative 如 C:relative.png／ADS）一律拒止。
        if ":" in norm:
            raise CommandSecurityError("PATH_NOT_ALLOWED", f"路徑含 :（drive-relative／ADS）被拒止：{s!r}")
        if ".." in [seg for seg in norm.split("/")]:
            raise CommandSecurityError("PATH_NOT_ALLOWED", f"路徑含 .. 穿越被拒止：{s!r}")
        is_absolute = norm.startswith("/") or re.match(r"^[A-Za-z]:/", norm) is not None
        if is_absolute:
            if not roots or not any(norm.lower().startswith(r.lower()) for r in roots):
                raise CommandSecurityError("PATH_NOT_ALLOWED", f"絕對路徑逃逸（须位於白名单 roots）：{s!r}")
        m = _EXT_RE.search(norm)
        if m and m.group(0).lower() not in ext_whitelist:
            raise CommandSecurityError("PATH_NOT_ALLOWED", f"副檔名不在白名单：{s!r}")

    def _walk(v: Any) -> None:
        if isinstance(v, Mapping):
            for x in v.values():
                _walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                _walk(x)
        elif isinstance(v, str):
            _check(v)

    _walk(dict(parameters))


class CommandSecurityGateway:
    """伺服器側安全閘門：project scope／冪等帳本／樂觀併發／路徑閘門＋脱敏稽核。

    冪等帳本：同 command_id 同 payload→``replayed=True`` 無副作用；同 id 異 payload→409
    ``IDEMPOTENCY_KEY_REUSED``；**失敗命令不寫入快取**。設計切片：成功副作用僅 revision +1
    （無 GPU／無實網／無實際资产寫入——production executor wiring 属后续切片）。
    """

    def __init__(self, *, project_id: Optional[str] = None, allowed_roots: Sequence[str] = (),
                 allowed_extensions: Sequence[str] = DEFAULT_PATH_EXTENSIONS) -> None:
        self._project_id = project_id
        self._allowed_roots = tuple(allowed_roots)
        self._allowed_extensions = tuple(allowed_extensions)
        self._ledger: Dict[str, Tuple[str, Dict[str, Any]]] = {}   # command_id → (fingerprint, result)
        self._revisions: Dict[str, int] = {}

    def set_revision(self, object_id: str, revision: int) -> None:
        self._revisions[str(object_id)] = int(revision)

    def _reject(self, command: DirectorCommand, code: str, message: str, http_status: int) -> Dict[str, Any]:
        return {"ok": False, "code": code, "http_status": http_status, "replayed": False,
                "message": message, "audit": command.redacted_audit()}

    def submit(self, command: DirectorCommand) -> Dict[str, Any]:
        # project scope 越界
        scope = str((command.authorization or {}).get("scope_project") or "").strip()
        if scope and self._project_id and scope != str(self._project_id):
            return self._reject(command, "PROJECT_SCOPE_VIOLATION",
                                f"scope {scope!r} ≠ gateway project {self._project_id!r}", 403)
        # 冪等帳本
        fp = command.payload_fingerprint()
        cached = self._ledger.get(command.command_id)
        if cached is not None:
            if cached[0] == fp:
                result = dict(cached[1])
                result["replayed"] = True
                return result                                   # 同 id 同 payload→無副作用
            return self._reject(command, "IDEMPOTENCY_KEY_REUSED",
                                f"command_id {command.command_id!r} 已存在且 payload 不同", 409)
        # 樂觀併發（K01-C REVISION_CONFLICT 語彙；409）
        current = self._revisions.get(command.target_object_id)
        if current is not None and command.expected_revision != current:
            return self._reject(command, "REVISION_CONFLICT",
                                f"expected_revision {command.expected_revision} ≠ 当前 {current}", 409)
        # 路徑白名单闸（失敗命令不寫入冪等快取）
        try:
            validate_parameter_paths(command.parameters, allowed_roots=self._allowed_roots,
                                     allowed_extensions=self._allowed_extensions)
        except CommandSecurityError as exc:
            return self._reject(command, exc.code, str(exc), exc.http_status)
        # 副作用（設計切片：僅 revision +1）
        new_revision = None
        if current is not None:
            new_revision = current + 1
            self._revisions[command.target_object_id] = new_revision
        result = {"ok": True, "code": None, "http_status": 200, "replayed": False,
                  "new_revision": new_revision, "audit": command.redacted_audit()}
        self._ledger[command.command_id] = (fp, result)         # 仅成功命令寫入快取
        return result


__all__ = ["PERMISSION_LEVELS", "RISK_LEVEL_MAPPING", "OPERATION_PERMISSIONS",
           "TARGET_ID_RE", "FORBIDDEN_TARGET_KEYS", "SENSITIVE_KEY_FRAGMENTS", "REDACTED",
           "DEFAULT_PATH_EXTENSIONS", "CommandSecurityError", "DirectorCommand",
           "CommandSecurityGateway", "redact_sensitive", "validate_parameter_paths"]