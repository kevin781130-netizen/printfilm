"""K09-A｜MCP Command Contract：9 欄契約＋6 級權限＋安全閘門（K09-CLAUDE-FIX 加固版）。

base 重錨 `7e22d3d29ea2cf4ace5184033248f5b515f8b380`；K09-CLAUDE-FIX（W1137）：
- **伺服器側受信任權限（條件 3／C4）**：gateway 由 `actor_permissions`（預設僅 READ）與
  伺服器簽發核准憑證表（`issue_approval_token` 綁 (task_id, command_id, operation)）決定實際
  授權——**絕不採信請求方自報 `authorization["level"]` 或任意字串 token**；project_id 設定時
  `scope_project` 必填。
- **樂觀鎖 fail-closed（條件 4／C5）**：未登記物件＋非建立操作→`OBJECT_NOT_FOUND`(404)。
- **路徑闸（條件 4／C6）**：只檢明明確路徑參數鍵（PATH_PARAM_KEYS）；副檔名检查前剝除尾端
  `.` 與空白（拦 x.exe.／x.exe␠）；無副檔名之处置＝不检查副檔名（目录／无副档名资源放行，如實）。
- **字串值憑證脱敏（條件 5／C7／F-08）**：敏感鍵補 private/passphrase/connection/dsn/jwt；
  任意字串值正則脱敏 Bearer token／URL 查詢參數憑證／`://user:pass@` 段。
- **冪等帳本鍵綁定 (task_id, command_id)（條件 6／F-02/F-03）**＋`threading.RLock`（條件 2）。
- 瘦身：`_is_sensitive_key`／`REQUIRED_FIELDS`（未使用端）删除。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

# ---------------------------------------------------------------- 權限模型
PERMISSION_LEVELS: Tuple[str, ...] = ("READ", "WRITE", "GENERATE", "RENDER", "DELETE", "ADMIN")
_LEVEL_ORDER: Dict[str, int] = {n: i for i, n in enumerate(PERMISSION_LEVELS)}
RISK_LEVEL_MAPPING: Dict[str, str] = {"READ": "READ_ONLY", "WRITE": "EDIT", "GENERATE": "GENERATE",
                                      "RENDER": "GENERATE", "DELETE": "DESTRUCTIVE", "ADMIN": "ADMIN"}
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
# 建立类操作（未登記物件唯一放行路径；條件 4——含 registry 實際建立类操作）
CREATE_OPERATIONS = frozenset({"create", "upsert", "production_create_shot"})

# ---------------------------------------------------------------- 穩定 Object ID 與禁按鍵
TARGET_ID_RE = re.compile(r"^(proj|ep|scene|shot|asset|cut)_[A-Za-z0-9][A-Za-z0-9_.\-]*$")
FORBIDDEN_TARGET_KEYS = frozenset({"x", "y", "click_coords", "fuzzy_name",
                                   "fuzzy_name_match", "target_name", "target_fuzzy"})
# ---------------------------------------------------------------- 憑證脱敏
# K09-CLAUDE-FIX F-08：補 private/passphrase/connection/dsn/jwt 片段（正規化後子字串比對）。
SENSITIVE_KEY_FRAGMENTS: Tuple[str, ...] = ("token", "secret", "api_key", "password",
                                            "authorization", "bearer", "credential",
                                            "private", "passphrase", "connection", "dsn", "jwt")
_SENSITIVE_FRAGMENTS_NORM: Tuple[str, ...] = tuple(
    re.sub(r"[_\-\s]", "", frag).lower() for frag in SENSITIVE_KEY_FRAGMENTS)
REDACTED = "***REDACTED***"
# K09-CLAUDE-FIX 條件 5（C7）：任意字串值正則脱敏。
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9_\-\.=/+]+")
_URL_PARAM_RE = re.compile(r"(?i)([?&](?:token|api_key|apikey|secret|password|auth)=)[^&\s]+")
_CRED_URL_RE = re.compile(r"://([^:/@\s]+):([^@\s]+)@")


def _norm_key(key: Any) -> str:
    return re.sub(r"[_\-\s]", "", str(key)).lower()


def _redact_string(s: str) -> str:
    """字串值脱敏：Bearer token／URL 查詢參數憑證／://user:pass@ 憑證段。"""
    s = _BEARER_RE.sub(r"\1" + REDACTED, s)
    s = _URL_PARAM_RE.sub(r"\1" + REDACTED, s)
    s = _CRED_URL_RE.sub(r"://\1:" + REDACTED + "@", s)
    return s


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


def redact_sensitive(value: Any) -> Any:
    """遞迴脱敏：敏感 key（正規化不分大小寫／_/-/空白）值改 REDACTED；**任意字串值**正則脱敏
    （Bearer／URL 參數憑證／://user:pass@）；dict/list 逐項；其餘原樣。"""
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
    if isinstance(value, str):
        return _redact_string(value)
    return value


class CommandSecurityError(ValueError):
    """契約／閘門失敗；``code`` 為穩定拒絕碼，``http_status``／``jsonrpc_code`` 如實。"""

    def __init__(self, code: str, message: str, *, http_status: int = 400,
                 jsonrpc_code: Optional[int] = None) -> None:
        self.code = code
        self.http_status = http_status
        self.jsonrpc_code = jsonrpc_code
        super().__init__(f"{code}: {message}")


def command_fingerprint(command: "DirectorCommand") -> str:
    """K09-FINAL-3FIX 條件 1（S1）：確定性命令指紋——涵蓋 task_id／command_id／operation／
    target_object_id／expected_revision／canonicalized parameters（sort_keys＋default=str，
    不含 authorization 凭證欄位本身）之 SHA-256。改換任何一项→指紋必变。"""
    body = json.dumps({
        "task_id": str(command.task_id).strip(),
        "command_id": str(command.command_id).strip(),
        "operation": command.operation,
        "target_object_id": command.target_object_id,
        "expected_revision": command.expected_revision,
        "parameters": command.parameters,
    }, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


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
        # 6 級權限（呼叫端声明值；伺服器側 granted 等级由 gateway 受信任設定再强制——條件 3）
        level = str((self.authorization or {}).get("level") or "READ").upper()
        if level not in PERMISSION_LEVELS:
            raise CommandSecurityError("INVALID_PERMISSION_LEVEL", f"未知權限 level：{level!r}", http_status=400)
        required = OPERATION_PERMISSIONS[self.operation]
        if _LEVEL_ORDER[level] < _LEVEL_ORDER[required]:
            raise CommandSecurityError(
                "PERMISSION_DENIED",
                f"operation {self.operation!r} 需要 {required}，實際 {level}（權限階層 {'<'.join(PERMISSION_LEVELS)}）",
                http_status=403)
        # K09-FINAL-3FIX 瘦身：旧 human_approval_token 冗餘邏輯删除——伺服器簽發並綁定指紋的
        # approval_token 為唯一權威（缺漏／無效仍由 gateway 拒止 APPROVAL_TOKEN_INVALID）。

    @property
    def required_permission(self) -> str:
        return OPERATION_PERMISSIONS[self.operation]

    @property
    def approval_fingerprint(self) -> str:
        """K09-FINAL-3FIX 條件 1：確定性命令指紋（task/command/operation/target/revision/
        canonicalized parameters 之 SHA-256）——核准與憑證綁定此指紋，防「核准 A 刪 B」。"""
        return command_fingerprint(self)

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
        """稽核輸出—— recursively 脱敏（credential 绝不進稽核日誌；含字串值正則脱敏）。"""
        return redact_sensitive({
            "command_id": self.command_id, "task_id": self.task_id,
            "target_object_id": self.target_object_id,
            "expected_revision": self.expected_revision, "operation": self.operation,
            "parameters": dict(self.parameters), "validation": dict(self.validation),
            "authorization": dict(self.authorization), "execution_status": self.execution_status,
        })


# ---------------------------------------------------------------- 路徑閘門
DEFAULT_PATH_EXTENSIONS: Tuple[str, ...] = (".png", ".jpg", ".jpeg", ".webp", ".wav",
                                             ".mp3", ".mp4", ".mov", ".json", ".txt", ".srt")
_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,6}$")
# K09-CLAUDE-FIX 條件 4（C6）：只检明明確路徑參數鍵（普通字串值如 note="Shot 1: wide angle" 不误挡）。
PATH_PARAM_KEYS = frozenset({"path", "file_path", "filepath", "output_path", "source_path",
                             "target_path", "media_path", "dir", "root"})


def validate_parameter_paths(parameters: Mapping[str, Any], *,
                             allowed_roots: Sequence[str] = (),
                             allowed_extensions: Sequence[str] = DEFAULT_PATH_EXTENSIONS) -> None:
    """路徑白名單閘門（只检 PATH_PARAM_KEYS 键值）：UNC／含 `:`（drive-relative／ADS）／
    `..` 穿越／絕對路徑逃逸／非白名單副檔名→ PATH_NOT_ALLOWED。
    副檔名检查前剝除尾端 `.` 與空白（Windows 会去尾——拦 x.exe.／x.exe␠）；
    無副檔名之处置＝不检查副檔名（如實：目录／无副档名资源放行）。"""
    ext_whitelist = {e.lower() for e in allowed_extensions}
    roots = tuple(str(r).replace("\\", "/").rstrip("/") + "/" for r in allowed_roots)

    def _check(s: str) -> None:
        safe = _redact_string(s)                       # 错误訊息中的憑證段亦脱敏
        stripped = s.rstrip(". \t")                    # C6：剝除尾端點與空白
        norm = stripped.replace("\\", "/")
        if norm.startswith("\\\\") or norm.startswith("//"):
            raise CommandSecurityError("PATH_NOT_ALLOWED", f"UNC／裝置路徑被拒止：{safe!r}")
        if ":" in norm:
            raise CommandSecurityError("PATH_NOT_ALLOWED", f"路徑含 :（drive-relative／ADS）被拒止：{safe!r}")
        if ".." in [seg for seg in norm.split("/")]:
            raise CommandSecurityError("PATH_NOT_ALLOWED", f"路徑含 .. 穿越被拒止：{safe!r}")
        is_absolute = norm.startswith("/") or re.match(r"^[A-Za-z]:/", norm) is not None
        if is_absolute:
            if not roots or not any(norm.lower().startswith(r.lower()) for r in roots):
                raise CommandSecurityError("PATH_NOT_ALLOWED", f"絕對路徑逃逸（须位於白名单 roots）：{safe!r}")
        m = _EXT_RE.search(norm)
        if m and m.group(0).lower() not in ext_whitelist:
            raise CommandSecurityError("PATH_NOT_ALLOWED", f"副檔名不在白名单：{safe!r}")

    def _is_path_key(k: Any) -> bool:
        """K09-FINAL-3FIX 條件 3（S3）：鍵名正規化（去 _/-/空白、小寫）後命中 PATH_PARAM_KEYS
        或 paths／*_path／*_paths／*_file／*_dir（如 image_path／paths／media_paths）。"""
        kn = _norm_key(k)
        return (kn in PATH_PARAM_KEYS or kn == "paths"
                or kn.endswith(("path", "paths", "file", "dir")))

    def _check_strings(v: Any) -> None:
        """路徑鍵值下**每一個字串值**都過闸：支援 str／list／tuple／巢狀 dict（S3 全覆盖）。"""
        if isinstance(v, str):
            _check(v)
        elif isinstance(v, (list, tuple)):
            for x in v:
                _check_strings(x)
        elif isinstance(v, Mapping):
            for x in v.values():
                _check_strings(x)

    def _walk(v: Any) -> None:
        if isinstance(v, Mapping):
            for k, x in v.items():
                if _is_path_key(k):
                    _check_strings(x)                  # S3：巢狀 list/dict 字串全检
                else:
                    _walk(x)                           # 普通键不当路徑，只找巢狀路徑键
        elif isinstance(v, (list, tuple)):
            for x in v:
                _walk(x)

    _walk(dict(parameters))


class CommandSecurityGateway:
    """伺服器側安全閘門（K09-CLAUDE-FIX 加固）：受信任權限／簽發核准憑證／scope／
    冪等帳本（(task_id, command_id) 鍵）／樂觀鎖 fail-closed／路徑闸＋脱敏稽核。
    所有狀態讀寫以 RLock 保護（條件 2）。"""

    def __init__(self, *, project_id: Optional[str] = None, allowed_roots: Sequence[str] = (),
                 allowed_extensions: Sequence[str] = DEFAULT_PATH_EXTENSIONS,
                 actor_permissions: Optional[Mapping[str, str]] = None) -> None:
        self._project_id = project_id
        self._allowed_roots = tuple(allowed_roots)
        self._allowed_extensions = tuple(allowed_extensions)
        # 條件 3：伺服器側受信任 granted 等级（預設僅 READ）——请求方自报 level 不採信。
        self._actor_permissions: Dict[str, str] = {
            str(k).strip().lower(): str(v).strip().upper()
            for k, v in (actor_permissions or {}).items()}
        self._approval_tokens: Dict[str, Dict[str, str]] = {}   # token → 簽發記錄
        self._token_counter = 0
        self._lock = threading.RLock()
        self._ledger: Dict[Tuple[str, str], Tuple[str, Dict[str, Any]]] = {}  # (task,command)→(fp,result)
        self._revisions: Dict[str, int] = {}

    def set_revision(self, object_id: str, revision: int) -> None:
        with self._lock:
            self._revisions[str(object_id)] = int(revision)

    def issue_approval_token(self, *, task_id: str, command_id: str, operation: str,
                             approval_fingerprint: str, approver_id: str,
                             approver_role: str) -> str:
        """伺服器簽發核准憑證（條件 3／F-01；K09-FINAL-3FIX 條件 1 加固）：綁
        (task_id, command_id, operation, **完整命令指紋**)——改換 target/revision/parameters
        即與指紋不符 fail-closed；approver_role 必為 human（bot 代簽 fail-closed）。"""
        with self._lock:
            if str(approver_role or "").strip().lower() != "human":
                raise CommandSecurityError("BOT_APPROVAL_FORBIDDEN",
                                           "核准憑證之 approver_role 必須是 human", http_status=403)
            if not str(task_id or "").strip() or not str(command_id or "").strip() \
                    or not str(approver_id or "").strip():
                raise CommandSecurityError("INVALID_APPROVAL_RECORD",
                                           "task_id／command_id／approver_id 必填", http_status=400)
            if not re.fullmatch(r"[0-9a-f]{64}", str(approval_fingerprint or "")):
                raise CommandSecurityError("INVALID_APPROVAL_RECORD",
                                           "approval_fingerprint 必為 64-hex 命令指紋", http_status=400)
            if operation not in OPERATION_PERMISSIONS:
                raise CommandSecurityError("UNKNOWN_OPERATION", f"未知 operation：{operation!r}",
                                           http_status=400, jsonrpc_code=-32602)
            self._token_counter += 1
            token = hashlib.sha256(
                f"{task_id}|{command_id}|{operation}|{approval_fingerprint}|{approver_id}"
                f"|{approver_role}|{self._token_counter}".encode("utf-8")).hexdigest()[:32]
            self._approval_tokens[token] = {
                "task_id": str(task_id).strip(), "command_id": str(command_id).strip(),
                "operation": operation, "approval_fingerprint": str(approval_fingerprint),
                "approver_id": str(approver_id).strip(), "approver_role": "human"}
            return token

    def _reject(self, command: DirectorCommand, code: str, message: str, http_status: int) -> Dict[str, Any]:
        return {"ok": False, "code": code, "http_status": http_status, "replayed": False,
                "message": _redact_string(message), "audit": command.redacted_audit()}

    def submit(self, command: DirectorCommand, *, actor_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:                                     # 條件 2：原子化
            auth = command.authorization or {}
            # K09-FINAL-3FIX 條件 2（S2）：actor **只採信受信任呼叫端參數**（未傳→匿名預設僅
            # READ）；絕不讀 command.authorization["actor_id"]（請求方自填身分不採信）。
            actor = str(actor_id or "").strip().lower()
            granted = self._actor_permissions.get(actor, "READ")
            required = command.required_permission
            if _LEVEL_ORDER.get(granted, 0) < _LEVEL_ORDER.get(required, 99):
                return self._reject(command, "PERMISSION_DENIED",
                                    f"伺服器側授予 {granted} < 所需 {required}（请求方自报 level 不採信）", 403)
            # 條件 3（F-01）＋K09-FINAL-3FIX 條件 1（S1）：破壞性操作需伺服器簽發核准憑證，
            # 綁 task＋command＋operation＋**完整命令指紋**——核准 A 改刪 B 必拒。
            if required in DESTRUCTIVE_PERMISSIONS:
                token = str(auth.get("approval_token") or "").strip()
                rec = self._approval_tokens.get(token)
                if (rec is None
                        or rec["task_id"] != str(command.task_id).strip()
                        or rec["command_id"] != str(command.command_id).strip()
                        or rec["operation"] != command.operation
                        or rec.get("approval_fingerprint") != command.approval_fingerprint):
                    return self._reject(
                        command, "APPROVAL_TOKEN_INVALID",
                        "破壞性操作需伺服器簽發核准憑證（綁定 task＋command＋operation＋命令指紋；"
                        "改換 target／revision／parameters 或任意字串一律拒止）", 403)
            # 條件 3（C4）：project_id 設定時 scope_project 必填且须相符。
            scope = str(auth.get("scope_project") or "").strip()
            if self._project_id:
                if not scope:
                    return self._reject(command, "PROJECT_SCOPE_VIOLATION",
                                        "gateway 已配置 project_id，scope_project 必填", 403)
                if scope != str(self._project_id):
                    return self._reject(command, "PROJECT_SCOPE_VIOLATION",
                                        f"scope {scope!r} ≠ gateway project {self._project_id!r}", 403)
            # 冪等帳本（條件 6／F-02/F-03）：鍵綁 (task_id, command_id)——replay 不可完成另一任務。
            fp = command.payload_fingerprint()
            key = (str(command.task_id).strip(), str(command.command_id).strip())
            cached = self._ledger.get(key)
            if cached is not None:
                if cached[0] == fp:
                    result = dict(cached[1])
                    result["replayed"] = True
                    return result                             # 同 task+command 同 payload→無副作用
                return self._reject(command, "IDEMPOTENCY_KEY_REUSED",
                                    f"({key[0]!r}, {key[1]!r}) 已存在且 payload 不同", 409)
            # 樂觀鎖 fail-closed（條件 4／C5）：未登記物件＋非建立操作→OBJECT_NOT_FOUND(404)。
            current = self._revisions.get(command.target_object_id)
            if current is None:
                if command.operation not in CREATE_OPERATIONS or command.expected_revision != 0:
                    return self._reject(
                        command, "OBJECT_NOT_FOUND",
                        f"target_object_id {command.target_object_id!r} 未登記"
                        "（非建立操作 fail-closed；建立操作需 expected_revision=0）", 404)
            elif command.expected_revision != current:
                return self._reject(command, "REVISION_CONFLICT",
                                    f"expected_revision {command.expected_revision} ≠ 当前 {current}", 409)
            # 路徑闸（只检 PATH_PARAM_KEYS；失敗命令不寫入冪等快取）
            try:
                validate_parameter_paths(command.parameters, allowed_roots=self._allowed_roots,
                                         allowed_extensions=self._allowed_extensions)
            except CommandSecurityError as exc:
                return self._reject(command, exc.code, str(exc), exc.http_status)
            # 副作用（設計切片：僅 revision +1；建立类未登記物件→revision 1）
            if current is None:
                new_revision = 1
                self._revisions[command.target_object_id] = 1
            else:
                new_revision = current + 1
                self._revisions[command.target_object_id] = new_revision
            result = {"ok": True, "code": None, "http_status": 200, "replayed": False,
                      "new_revision": new_revision, "audit": command.redacted_audit()}
            self._ledger[key] = (fp, result)                 # 仅成功命令寫入快取
            return result


__all__ = ["PERMISSION_LEVELS", "RISK_LEVEL_MAPPING", "OPERATION_PERMISSIONS",
           "DESTRUCTIVE_PERMISSIONS", "CREATE_OPERATIONS",
           "TARGET_ID_RE", "FORBIDDEN_TARGET_KEYS", "SENSITIVE_KEY_FRAGMENTS", "REDACTED",
           "DEFAULT_PATH_EXTENSIONS", "PATH_PARAM_KEYS",
           "CommandSecurityError", "DirectorCommand", "command_fingerprint",
           "redact_sensitive", "validate_parameter_paths"]