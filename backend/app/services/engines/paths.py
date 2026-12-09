"""受控的本機路徑存取：允許目錄、路徑穿越防護、檔案格式檢查與目錄瀏覽。

由 Local Engine Controller（模型檔案所在的機器）執行。瀏覽器無法取得使用者電腦的
完整檔案路徑，所以「選擇檔案／資料夾」改由 Controller 在允許的目錄內列出內容。

安全規則：
- 只接受絕對路徑；一律 `resolve()` 後再檢查是否位於允許目錄內（防 `..`、符號連結跳出）。
- 只讀取檔頭少量位元組判斷格式，不載入權重、不執行任何檔案。
"""
from __future__ import annotations

import ctypes
import json
import os
import stat
import struct
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, BinaryIO, Iterable

MAX_LIST_ENTRIES = 500
_SAFETENSORS_MAX_HEADER = 100 * 1024 * 1024
ALLOWED_LOG_EXTENSIONS = frozenset({".log", ".txt"})
_SYSTEM_TOP_DIRS = frozenset({
    "windows", "users", "program files", "program files (x86)",
    "programdata", "$recycle.bin", "system volume information",
})
_WINDOWS_RESERVED_NAMES = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})
_INVALID_NTFS_NAME_CHARS = set('<>"|?*')
_FORBIDDEN_EXECUTABLE_NAMES = frozenset({
    "python", "python.exe", "python3", "python3.exe", "pythonw.exe", "py.exe",
    "cmd.exe", "powershell.exe", "pwsh.exe", "pwsh", "wscript.exe", "cscript.exe",
    "mshta.exe", "rundll32.exe", "regsvr32.exe", "bash", "bash.exe", "sh", "sh.exe",
    "zsh", "node", "node.exe", "perl", "perl.exe", "ruby", "ruby.exe",
})
_FILE_ATTRIBUTE_DIRECTORY = 0x0010
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


class PathAccessError(ValueError):
    """路徑不在允許範圍或格式不正確；訊息為可直接顯示的中文短句。"""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _norm(path: Path) -> str:
    return os.path.normcase(str(path))


def _is_network_or_device_path(text: str) -> bool:
    r"""UNC（\\host\share）、裝置命名空間（\\?\、\\.\）或混用斜線的同類寫法。"""
    head = text[:2]
    return len(head) == 2 and head[0] in "\\/" and head[1] in "\\/"


def _reject_untrusted_network_path(text: str, roots: "AllowedRoots", *extra_trusted: Path | None) -> None:
    """在任何檔案系統存取之前，以純字串比對擋下不在允許目錄內的 UNC／裝置路徑。

    對 UNC 路徑呼叫 stat／resolve 會讓 Windows 主動連線到該主機（SMB），可能外洩 Controller
    帳號的 NTLM 憑證；因此只有「字面上」位於已設定的 UNC 允許目錄內，或等於本機設定檔既有路徑時才放行。
    """
    if not _is_network_or_device_path(text):
        return
    lexical = os.path.normcase(os.path.normpath(text))
    for base_path in (*roots.roots, *(item for item in extra_trusted if item is not None)):
        base = os.path.normcase(os.path.normpath(str(base_path)))
        if lexical == base or lexical.startswith(base.rstrip("\\/") + os.sep):
            return
    raise PathAccessError("PATH_OUTSIDE_ROOTS", "網路路徑（UNC）或裝置路徑不在允許的目錄內")


@dataclass(frozen=True)
class AllowedRoots:
    """允許瀏覽與引用的根目錄集合（已 resolve）。"""

    roots: tuple[Path, ...]

    @classmethod
    def from_strings(cls, values: Iterable[str]) -> "AllowedRoots":
        roots: list[Path] = []
        for raw in values:
            text = str(raw or "").strip()
            if not text:
                continue
            candidate = Path(text)
            if not candidate.is_absolute():
                continue
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if _norm(resolved) not in {_norm(item) for item in roots}:
                roots.append(resolved)
        return cls(tuple(roots))

    def public(self) -> list[dict[str, Any]]:
        return [{"path": str(root), "exists": root.is_dir()} for root in self.roots]

    def contains(self, path: Path) -> bool:
        target = _norm(path)
        for root in self.roots:
            base = _norm(root)
            if target == base or target.startswith(base.rstrip("\\/") + os.sep):
                return True
        return False

    def resolve(self, raw: str) -> Path:
        """把使用者輸入的絕對路徑解析為真實路徑，並確認位於允許目錄內。"""
        text = str(raw or "").strip().strip('"')
        if not text:
            raise PathAccessError("PATH_EMPTY", "路徑不可為空")
        if len(text) > 1024 or any(ord(ch) < 32 for ch in text):
            raise PathAccessError("PATH_INVALID", "路徑格式無效")
        candidate = Path(text)
        windows_abs = PureWindowsPath(text).is_absolute() if os.name == "nt" else False
        if not (candidate.is_absolute() or windows_abs):
            raise PathAccessError("PATH_NOT_ABSOLUTE", "請輸入絕對路徑（例如 E:\\models\\model.gguf）")
        if not self.roots:
            raise PathAccessError("NO_ALLOWED_ROOTS", "Engine Controller 未設定允許瀏覽的目錄")
        _reject_untrusted_network_path(text, self)  # 必須在 resolve() 之前，避免連線到任意 SMB 主機
        try:
            resolved = candidate.resolve()
        except OSError:
            raise PathAccessError("PATH_INVALID", "路徑無法解析") from None
        if not self.contains(resolved):
            raise PathAccessError("PATH_OUTSIDE_ROOTS", "路徑不在允許的模型目錄內")
        return resolved


def sniff_format(path: Path) -> str:
    """讀檔頭判斷權重格式：gguf／safetensors／zip（PyTorch）／pickle／unknown。"""
    try:
        with path.open("rb") as handle:
            head = handle.read(8)
            if head[:4] == b"GGUF":
                return "gguf"
            if len(head) == 8:
                header_len = struct.unpack("<Q", head)[0]
                if 2 <= header_len <= _SAFETENSORS_MAX_HEADER:
                    first = handle.read(min(header_len, 64 * 1024))
                    if first[:1] == b"{":
                        if header_len <= 64 * 1024:
                            json.loads(first.decode("utf-8"))
                        return "safetensors"
            if head[:2] == b"PK":
                return "zip"
            if head[:1] == b"\x80":
                return "pickle"
    except (OSError, ValueError, UnicodeDecodeError):
        return "unknown"
    return "unknown"


_FORMAT_ALIASES = {"ckpt": {"zip", "pickle"}, "pt": {"zip", "pickle"}, "bin": {"zip", "pickle"}}


def check_component(roots: AllowedRoots, raw_path: str, *, kind: str, extensions: list[str], formats: list[str]) -> dict[str, Any]:
    """檢查一個元件路徑；回傳狀態而非拋出例外，方便一次列出全部問題。"""
    result: dict[str, Any] = {
        "path": str(raw_path or ""), "exists": False, "kind_ok": False, "extension_ok": None,
        "format": None, "format_ok": None, "size_bytes": None, "status": "NOT_SET", "message": "尚未設定",
    }
    if not str(raw_path or "").strip():
        return result
    try:
        path = roots.resolve(raw_path)
    except PathAccessError as exc:
        result.update(status=exc.code, message=str(exc))
        return result
    result["path"] = str(path)
    if not path.exists():
        result.update(status="PATH_NOT_FOUND", message="路徑不存在")
        return result
    result["exists"] = True
    if kind == "dir":
        if not path.is_dir():
            result.update(status="KIND_MISMATCH", message="此元件需要資料夾")
            return result
        result.update(kind_ok=True, status="OK", message="資料夾存在")
        return result
    if not path.is_file():
        result.update(status="KIND_MISMATCH", message="此元件需要檔案")
        return result
    result["kind_ok"] = True
    try:
        result["size_bytes"] = path.stat().st_size
    except OSError:
        pass
    if extensions:
        ok = path.suffix.casefold() in {ext.casefold() for ext in extensions}
        result["extension_ok"] = ok
        if not ok:
            result.update(status="EXTENSION_MISMATCH", message=f"副檔名需為 {'、'.join(extensions)}")
            return result
    wanted = [item for item in formats if item != "any"]
    if wanted:
        detected = sniff_format(path)
        result["format"] = detected
        accepted = set()
        for item in wanted:
            accepted |= _FORMAT_ALIASES.get(item, {item})
        ok = detected in accepted
        result["format_ok"] = ok
        if not ok:
            result.update(status="FORMAT_MISMATCH", message=f"檔案內容不是 {'／'.join(wanted)} 格式（偵測為 {detected}）")
            return result
    result.update(status="OK", message="檔案存在且格式正確")
    return result


def is_reparse_point(path: Path) -> bool:
    """偵測檔案或目錄是否為符號連結或 Windows Reparse Point（含 NTFS Junction／Mount Point）。

    以 os.lstat 取得「不跟隨」連結的屬性：Windows 上 st_file_attributes 帶 FILE_ATTRIBUTE_REPARSE_POINT。
    路徑不存在時回傳 False（不存在的檔案不可能是連結；是否允許建立由呼叫端另行檢查父目錄）；
    其他無法判斷的錯誤一律視為 Reparse Point（fail closed）。
    """
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True  # 無法確認時 fail closed
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _contains_ads_or_illegal_ntfs(raw: str) -> tuple[str, str] | None:
    """檢查 Windows Alternate Data Streams（例如 model.gguf:hidden、::$DATA）與非法 NTFS 路徑字元。"""
    if "::$data" in raw.casefold():
        return ("ADS_NOT_ALLOWED", "路徑不可包含 Windows ADS（::$DATA）")
    # Windows 僅允許索引 1 的磁碟機代號冒號（如 E:\...）
    colon_check = raw[2:] if len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":" else raw
    if ":" in colon_check:
        return ("ADS_NOT_ALLOWED", "路徑不可包含 Windows Alternate Data Stream（:）")
    segments = [seg for seg in raw.replace("\\", "/").split("/") if seg]
    for idx, seg in enumerate(segments):
        if idx == 0 and len(seg) == 2 and seg[0].isalpha() and seg[1] == ":":
            continue
        if seg in {".", ".."}:
            continue  # 交由呼叫端的路徑穿越檢查回報 PATH_TRAVERSAL
        if seg.endswith((" ", ".")):
            return ("PATH_INVALID", "路徑不可包含尾端空白或點字元")
        if any(ch in _INVALID_NTFS_NAME_CHARS for ch in seg):
            return ("PATH_INVALID", "路徑包含非法檔案系統字元")
        stem = seg.split(".", 1)[0].casefold()
        if stem in _WINDOWS_RESERVED_NAMES:
            return ("PATH_INVALID", "路徑不可使用 Windows 保留裝置名稱")
    return None


def _check_no_reparse_within_root(root: Path, target: Path) -> None:
    """確認目標本身與其位於 root 內的每一層祖先目錄均不是符號連結／Junction／Reparse Point。"""
    try:
        rel_parts = target.relative_to(root).parts
    except ValueError:
        # target 路徑尚未正規化為 root 的前綴時，改檢查 target 與其直接父目錄
        if is_reparse_point(target) or is_reparse_point(target.parent):
            raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "路徑不可經過符號連結或 NTFS Junction")
        return
    current = root
    if is_reparse_point(current):
        raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "允許根目錄不可為符號連結或 NTFS Junction")
    for part in rel_parts:
        current = current / part
        if current.exists() or current.is_symlink():
            if is_reparse_point(current):
                raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "路徑不可經過符號連結或 NTFS Junction")


def _norm_path_set(paths: Iterable[Path | str]) -> set[str]:
    result: set[str] = set()
    for item in paths:
        text = str(item or "").strip()
        if not text:
            continue
        p = Path(text)
        result.add(os.path.normcase(os.path.normpath(str(p))))
        if _is_network_or_device_path(text):
            continue  # 網路路徑只做字面比對，不呼叫 resolve（避免連線到任意 SMB 主機）
        try:
            result.add(_norm(p.resolve()))
        except OSError:
            pass
    return result


def _is_forbidden_existing_binary(path: Path) -> bool:
    """既有的非文字二進位檔（模型權重／執行檔／壓縮檔）即使副檔名改為 .log 也禁止覆寫。"""
    try:
        with path.open("rb") as handle:
            head = handle.read(8)
    except OSError:
        return True  # 無法讀取時 fail closed
    if not head:
        return False
    if head[:4] == b"GGUF" or head[:2] in (b"MZ", b"PK") or head[:4] == b"\x7fELF" or head[:1] == b"\x80":
        return True
    if sniff_format(path) in {"gguf", "safetensors", "zip", "pickle"}:
        return True
    return False


_SYSTEM_FORBIDDEN_TREES = frozenset({
    "windows", "program files", "program files (x86)",
    "programdata", "$recycle.bin", "system volume information",
})
_POSIX_FORBIDDEN_TREES = frozenset({
    "etc", "usr", "bin", "sbin", "lib", "lib64", "boot", "dev", "proc", "sys", "root",
})


def _is_forbidden_log_root(path: Path) -> bool:
    parts = path.parts
    if len(parts) < 2:
        return True
    top = parts[1].casefold()
    if os.name == "nt":
        if top in _SYSTEM_FORBIDDEN_TREES:
            return True
        if top == "users" and len(parts) <= 3:
            return True
        return False
    return top in _POSIX_FORBIDDEN_TREES


def validate_log_roots(raw_roots: list[str] | None) -> tuple[str, AllowedRoots]:
    """統一解析並驗證 log_roots 四種語意：
    - None：未設定（unset）→ 空允許集，絕不退回 browse_roots。
    - []：明確停用（disabled）→ 空允許集，fail closed。
    - [valid_dirs...]：明確允許的獨立日誌目錄（configured）。
    - 含非法項或非 list：拋出 ValueError（fail closed）。
    """
    if raw_roots is None:
        return "unset", AllowedRoots(())
    if not isinstance(raw_roots, list):
        raise ValueError("log_roots 必須是字串陣列")
    if len(raw_roots) == 0:
        return "disabled", AllowedRoots(())
    validated: list[Path] = []
    seen: set[str] = set()
    for raw in raw_roots:
        if not isinstance(raw, str):
            raise ValueError("log_roots 項目必須是字串")
        text = raw.strip().strip('"')
        if not text or len(text) > 1024 or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise ValueError(f"log_roots 包含無效路徑：{raw!r}")
        ads_err = _contains_ads_or_illegal_ntfs(text)
        if ads_err is not None:
            raise ValueError(f"log_roots 包含非法路徑：{ads_err[1]}")
        raw_parts = PureWindowsPath(text).parts if os.name == "nt" else Path(text).parts
        if ".." in raw_parts:
            raise ValueError(f"log_roots 不可包含路徑穿越：{raw!r}")
        candidate = Path(text)
        windows_abs = PureWindowsPath(text).is_absolute() if os.name == "nt" else False
        if not (candidate.is_absolute() or windows_abs):
            raise ValueError(f"log_roots 必須為絕對路徑：{raw!r}")
        if _is_forbidden_log_root(candidate):
            raise ValueError(f"log_roots 不可設為系統或根目錄：{raw!r}")
        if candidate.exists() or candidate.is_symlink():
            if is_reparse_point(candidate):
                raise ValueError(f"log_roots 不可為符號連結或 Junction：{raw!r}")
            if not candidate.is_dir():
                raise ValueError(f"log_roots 項目必須是資料夾：{raw!r}")
        try:
            resolved = candidate.resolve()
        except OSError:
            raise ValueError(f"log_roots 無法解析：{raw!r}") from None
        if _is_forbidden_log_root(resolved):
            raise ValueError(f"log_roots 解析後不可落於系統或根目錄：{raw!r}")
        key = _norm(resolved)
        if key not in seen:
            seen.add(key)
            validated.append(resolved)
    return "configured", AllowedRoots(tuple(validated))


def resolve_log_file(
    roots: AllowedRoots,
    raw_path: str,
    *,
    trusted_legacy_path: Path | None = None,
    forbidden_paths: Iterable[Path | str] = (),
) -> Path:
    """解析並驗證日誌檔路徑：
    - 強制 .log／.txt 白名單，並排除模型、執行檔、設定檔與既有二進位檔案；
    - 拒絕 Windows ADS（:stream、::$DATA）、非法 NTFS 路徑、路徑穿越（..）；
    - 拒絕符號連結與 Windows Reparse Point／NTFS Junction 逃逸；
    - 僅允許位於明確設定的 log_roots 內，或精確等於本機受信任既有設定檔的 trusted_legacy_path。
    """
    text = str(raw_path or "").strip().strip('"')
    if not text:
        raise PathAccessError("PATH_EMPTY", "日誌路徑不可為空")
    if len(text) > 1024 or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise PathAccessError("PATH_INVALID", "日誌路徑格式無效")
    if text.endswith(("/", "\\")):
        raise PathAccessError("KIND_MISMATCH", "日誌路徑必須是檔案，不可為資料夾")
    ads_err = _contains_ads_or_illegal_ntfs(text)
    if ads_err is not None:
        raise PathAccessError(ads_err[0], ads_err[1])
    raw_parts = PureWindowsPath(text).parts if os.name == "nt" else Path(text).parts
    if ".." in raw_parts:
        raise PathAccessError("PATH_TRAVERSAL", "日誌路徑不可包含 .. 路徑穿越")
    candidate = Path(text)
    windows_abs = PureWindowsPath(text).is_absolute() if os.name == "nt" else False
    if not (candidate.is_absolute() or windows_abs):
        raise PathAccessError("PATH_NOT_ABSOLUTE", "請輸入絕對路徑（例如 E:\\logs\\engine.log）")
    if not candidate.name or candidate.name in {".", ".."}:
        raise PathAccessError("PATH_INVALID", "日誌檔名無效")
    # 必須在任何 lstat／resolve 之前，避免連線到請求指定的 SMB 主機
    _reject_untrusted_network_path(text, roots, trusted_legacy_path)
    if candidate.suffix.casefold() not in ALLOWED_LOG_EXTENSIONS:
        raise PathAccessError(
            "LOG_EXTENSION_NOT_ALLOWED",
            f"日誌檔案副檔名僅允許 {'、'.join(sorted(ALLOWED_LOG_EXTENSIONS))}",
        )
    if is_reparse_point(candidate):
        raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "日誌路徑不可為符號連結或 Reparse Point")
    parent = candidate.parent
    if not parent.exists() or not parent.is_dir():
        raise PathAccessError("LOG_DIR_MISSING", "日誌檔所在資料夾不存在")
    if is_reparse_point(parent):
        raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "日誌檔所在資料夾不可為符號連結或 NTFS Junction")
    try:
        parent_resolved = parent.resolve(strict=True)
    except OSError:
        raise PathAccessError("PATH_INVALID", "日誌檔所在資料夾無法解析") from None
    target = parent_resolved / candidate.name

    # 檢查授權邊界：優先檢查是否精確符合本機受信任設定檔既有的單一日誌檔，否則嚴格檢查 log_roots
    matched_legacy = False
    if trusted_legacy_path is not None:
        if _norm(target) == _norm(trusted_legacy_path):
            # 額外確認原始 parent 未經過任何會改變位置的 reparse/junction
            if _norm(parent_resolved) != _norm(trusted_legacy_path.parent):
                raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "日誌父目錄解析結果與受信任路徑不符")
            matched_legacy = True

    if not matched_legacy:
        if not roots.roots:
            raise PathAccessError("NO_ALLOWED_ROOTS", "Engine Controller 未設定允許的獨立日誌目錄")
        if not roots.contains(parent_resolved) or not roots.contains(target):
            raise PathAccessError("PATH_OUTSIDE_ROOTS", "日誌路徑不在允許的日誌目錄內")
        matching_root = next((r for r in roots.roots if AllowedRoots((r,)).contains(parent_resolved)), None)
        if matching_root is None:
            raise PathAccessError("PATH_OUTSIDE_ROOTS", "日誌路徑不在允許的日誌目錄內")
        _check_no_reparse_within_root(matching_root, candidate)
        _check_no_reparse_within_root(matching_root, target)

    # 排除受保護檔案（模型權重、執行檔、設定檔）與既有非日誌二進位檔
    forbidden = _norm_path_set(forbidden_paths)
    if _norm(target) in forbidden or os.path.normcase(os.path.normpath(str(candidate))) in forbidden:
        raise PathAccessError("LOG_TARGET_FORBIDDEN", "日誌路徑不可指向模型、執行檔或設定檔")

    try:
        if target.exists() or target.is_symlink():
            if is_reparse_point(target):
                raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "日誌路徑不可為符號連結或 Reparse Point")
            if target.is_dir():
                raise PathAccessError("KIND_MISMATCH", "日誌路徑不可指向資料夾")
            resolved_existing = target.resolve(strict=True)
            if _norm(resolved_existing) != _norm(target):
                raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "日誌路徑解析後位置不一致")
            if _is_forbidden_existing_binary(resolved_existing):
                raise PathAccessError("LOG_TARGET_FORBIDDEN", "既有目標檔案不是合法純文字日誌，已拒絕寫入")
    except PathAccessError:
        raise
    except OSError:
        raise PathAccessError("PATH_INVALID", "日誌路徑無法解析") from None
    return target


def check_log_file(
    roots: AllowedRoots,
    raw_path: str,
    *,
    trusted_legacy_path: Path | None = None,
    forbidden_paths: Iterable[Path | str] = (),
) -> dict[str, Any]:
    """檢查選填的日誌檔路徑；回傳狀態而非拋出例外。"""
    result: dict[str, Any] = {
        "path": str(raw_path or ""), "exists": False, "kind_ok": False,
        "status": "NOT_SET", "message": "尚未設定",
    }
    if not str(raw_path or "").strip():
        return result
    try:
        target = resolve_log_file(
            roots,
            raw_path,
            trusted_legacy_path=trusted_legacy_path,
            forbidden_paths=forbidden_paths,
        )
    except PathAccessError as exc:
        result.update(status=exc.code, message=str(exc))
        return result
    exists = target.exists()
    result.update(path=str(target), exists=exists, kind_ok=True, status="OK",
                  message="日誌檔案存在" if exists else "日誌路徑合法（啟動時建立）")
    return result


def _strip_win32_device_prefix(raw: str) -> str:
    if raw.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw[8:]
    if raw.startswith("\\\\?\\"):
        return raw[4:]
    return raw


_GENERIC_INVALID_HANDLE = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1  # INVALID_HANDLE_VALUE（無號）
_FILE_LIST_DIRECTORY = 0x0001
_FILE_APPEND_DATA = 0x0004
_FILE_READ_ATTRIBUTES = 0x0080
_SYNCHRONIZE = 0x00100000
_FILE_SHARE_READ = 0x0001
_FILE_SHARE_WRITE = 0x0002
_OPEN_EXISTING = 3
_OPEN_ALWAYS = 4
_FILE_ATTRIBUTE_NORMAL = 0x0080
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000


def _win_kernel32() -> Any:
    """私有 kernel32 實例（設定完整函式原型，不改動全域 ctypes.windll 的設定）。"""
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.GetFileInformationByHandle.restype = wintypes.BOOL
    k32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    k32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    return k32


def _win_handle_attributes(k32: Any, handle: int) -> tuple[int, int]:
    """回傳 (檔案屬性, 硬連結數)。"""
    from ctypes import wintypes

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    info = _ByHandleFileInformation()
    if not k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise PathAccessError("LOG_HANDLE_VERIFY_FAILED", "無法驗證日誌控制代碼資訊")
    return int(info.dwFileAttributes), int(info.nNumberOfLinks)


def _win_final_path(k32: Any, handle: int) -> Path:
    """以控制代碼取得最終真實路徑（已解析所有 Junction／符號連結）。"""
    buf = ctypes.create_unicode_buffer(32768)
    length = k32.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
    if length == 0 or length >= len(buf):
        raise PathAccessError("LOG_HANDLE_VERIFY_FAILED", "無法取得日誌最終真實路徑")
    return Path(_strip_win32_device_prefix(buf.value))


def _win_open(k32: Any, path: Path, access: int, disposition: int, flags: int) -> int:
    handle = k32.CreateFileW(str(path), access, _FILE_SHARE_READ | _FILE_SHARE_WRITE, None, disposition, flags, None)
    if handle is None or handle == _GENERIC_INVALID_HANDLE:
        raise PathAccessError("LOG_OPEN_FAILED", "無法安全開啟日誌路徑")
    return int(handle)


def _win_allowed_final(final_path: Path, roots: AllowedRoots, trusted_legacy_path: Path | None, *, is_dir: bool) -> bool:
    if trusted_legacy_path is not None:
        legacy = trusted_legacy_path.parent if is_dir else trusted_legacy_path
        if _norm(final_path) == _norm(legacy):
            return True
    return roots.contains(final_path)


def _open_windows_log(target: Path, roots: AllowedRoots, trusted_legacy_path: Path | None) -> BinaryIO:
    """Windows：先固定（pin）父目錄再建立日誌檔，關閉「檢查後被換成 Junction」的 TOCTOU 視窗。

    1. 以 FILE_LIST_DIRECTORY 開啟父目錄（不跟隨 Reparse Point、不共享刪除）：此控制代碼存在期間，
       父目錄不能被改名、刪除或換成 Junction，祖先目錄也因子項目使用中而不能改名（實機驗證：錯誤 32／5）。
    2. 以控制代碼確認父目錄不是 Reparse Point，且最終真實路徑等於驗證過的位置、仍在允許目錄內；
       不符就在**建立任何檔案之前**拒絕。
    3. 在已固定的父目錄內開啟日誌（FILE_APPEND_DATA、不跟隨 Reparse Point），再次以控制代碼確認：
       一般檔案、非 Reparse Point、沒有多重硬連結、最終路徑與驗證目標一致。
    """
    import msvcrt

    k32 = _win_kernel32()
    dir_handle = _win_open(
        k32, target.parent,
        _FILE_LIST_DIRECTORY | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
        _OPEN_EXISTING, _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
    )
    try:
        dir_attrs, _ = _win_handle_attributes(k32, dir_handle)
        if not dir_attrs & _FILE_ATTRIBUTE_DIRECTORY:
            raise PathAccessError("LOG_DIR_MISSING", "日誌檔所在路徑不是資料夾")
        if dir_attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "日誌檔所在資料夾在開啟時已被換成 Junction／符號連結")
        dir_final = _win_final_path(k32, dir_handle)
        if _norm(dir_final) != _norm(target.parent):
            raise PathAccessError("LOG_TOCTOU_MISMATCH", "日誌資料夾開啟後的真實位置與驗證結果不一致")
        if not _win_allowed_final(dir_final, roots, trusted_legacy_path, is_dir=True):
            raise PathAccessError("PATH_OUTSIDE_ROOTS", "日誌資料夾真實位置逸出允許目錄")

        handle = _win_open(
            k32, target,
            _FILE_APPEND_DATA | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE,
            _OPEN_ALWAYS, _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT,
        )
        try:
            attrs, links = _win_handle_attributes(k32, handle)
            if attrs & _FILE_ATTRIBUTE_DIRECTORY:
                raise PathAccessError("KIND_MISMATCH", "日誌控制代碼指向資料夾")
            if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
                raise PathAccessError("REPARSE_POINT_NOT_ALLOWED", "開啟的日誌目標為符號連結或 Reparse Point")
            if links > 1:
                raise PathAccessError("HARDLINK_NOT_ALLOWED", "日誌檔案不可為多重硬連結目標")
            final_path = _win_final_path(k32, handle)
            if _norm(final_path) != _norm(target):
                raise PathAccessError("LOG_TOCTOU_MISMATCH", "日誌檔案開啟後最終路徑與驗證目標不一致")
            if not _win_allowed_final(final_path, roots, trusted_legacy_path, is_dir=False):
                raise PathAccessError("PATH_OUTSIDE_ROOTS", "日誌檔案最終路徑逸出允許目錄")
            fd = msvcrt.open_osfhandle(handle, os.O_APPEND | os.O_WRONLY)
        except Exception:
            k32.CloseHandle(handle)
            raise
        return os.fdopen(fd, "ab")
    finally:
        k32.CloseHandle(dir_handle)


def open_safe_log_file(
    roots: AllowedRoots,
    raw_path: str,
    *,
    trusted_legacy_path: Path | None = None,
    forbidden_paths: Iterable[Path | str] = (),
) -> BinaryIO:
    """安全開啟日誌檔：先完整重驗證，再以 Handle-based 方式開啟並驗證最終真實位置與硬連結數。"""
    target = resolve_log_file(
        roots,
        raw_path,
        trusted_legacy_path=trusted_legacy_path,
        forbidden_paths=forbidden_paths,
    )
    if os.name == "nt":
        return _open_windows_log(target, roots, trusted_legacy_path)

    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(target), flags, 0o600)
    except OSError as exc:
        raise PathAccessError("LOG_OPEN_FAILED", f"無法安全開啟日誌檔案：{exc.strerror or type(exc).__name__}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PathAccessError("KIND_MISMATCH", "日誌控制代碼不是一般檔案")
        if st.st_nlink > 1:
            raise PathAccessError("HARDLINK_NOT_ALLOWED", "日誌檔案不可為多重硬連結目標")
    except Exception:
        os.close(fd)
        raise
    return os.fdopen(fd, "ab")


def check_executable(
    roots: AllowedRoots,
    raw_path: str,
    *,
    allowed_names: Iterable[str],
    trusted_existing_path: str = "",
) -> dict[str, Any]:
    """驗證 Runtime 執行檔：必須在受信任白名單內、不可為直譯器／Shell、不可為符號連結或逃出允許目錄。"""
    result: dict[str, Any] = {
        "path": str(raw_path or ""), "exists": False, "kind_ok": False,
        "extension_ok": None, "format": None, "format_ok": None,
        "size_bytes": None, "status": "NOT_SET", "message": "尚未設定",
    }
    text = str(raw_path or "").strip().strip('"')
    if not text:
        return result
    ads_err = _contains_ads_or_illegal_ntfs(text)
    if ads_err is not None:
        result.update(status=ads_err[0], message=ads_err[1])
        return result
    raw_parts = PureWindowsPath(text).parts if os.name == "nt" else Path(text).parts
    if ".." in raw_parts:
        result.update(status="PATH_TRAVERSAL", message="執行檔路徑不可包含 .. 路徑穿越")
        return result
    allow_set = {str(name).strip().casefold() for name in allowed_names if str(name).strip()}
    if not allow_set:
        result.update(status="EXECUTABLE_ALLOWLIST_EMPTY", message="此 Manifest／Runtime 未宣告受信任的執行檔白名單")
        return result

    try:
        # 在任何 resolve／lstat 之前擋下請求指定的 UNC／裝置路徑（避免連線到任意 SMB 主機）
        _reject_untrusted_network_path(text, roots, Path(trusted_existing_path) if trusted_existing_path else None)
    except PathAccessError as exc:
        result.update(status=exc.code, message=str(exc))
        return result

    candidate = Path(text)
    matched_trusted_existing = False
    resolved: Path | None = None
    if trusted_existing_path:
        try:
            trusted_p = Path(trusted_existing_path).resolve(strict=True)
            cand_p = candidate.resolve(strict=True)
            if _norm(cand_p) == _norm(trusted_p):
                matched_trusted_existing = True
                resolved = cand_p
        except OSError:
            pass

    if not matched_trusted_existing:
        try:
            resolved = roots.resolve(text)
        except PathAccessError as exc:
            result.update(status=exc.code, message=str(exc))
            return result

    assert resolved is not None
    result["path"] = str(resolved)
    if is_reparse_point(candidate) or is_reparse_point(resolved):
        result.update(status="REPARSE_POINT_NOT_ALLOWED", message="執行檔不可為符號連結或 Reparse Point")
        return result
    if not resolved.exists():
        result.update(status="PATH_NOT_FOUND", message="路徑不存在")
        return result
    result["exists"] = True
    if not resolved.is_file():
        result.update(status="KIND_MISMATCH", message="此元件需要檔案")
        return result
    result["kind_ok"] = True
    try:
        result["size_bytes"] = resolved.stat().st_size
    except OSError:
        pass
    name_cf = resolved.name.casefold()
    if name_cf in _FORBIDDEN_EXECUTABLE_NAMES:
        result.update(status="EXECUTABLE_FORBIDDEN", message=f"禁止將直譯器或系統 Shell（{resolved.name}）設為引擎執行檔")
        return result
    if name_cf not in allow_set:
        result.update(
            status="EXECUTABLE_NOT_ALLOWED",
            message=f"執行檔 {resolved.name} 不在受信任白名單內（僅允許：{'、'.join(sorted(allow_set))}）",
        )
        return result
    result.update(status="OK", message="受信任的執行檔存在")
    return result


def list_directory(roots: AllowedRoots, raw_path: str = "", *, extensions: list[str] | None = None) -> dict[str, Any]:
    """列出允許目錄內的一層內容；空路徑時列出允許的根目錄。"""
    if not str(raw_path or "").strip():
        return {"path": "", "parent": None, "roots": roots.public(),
                "entries": [{"name": str(root), "path": str(root), "type": "dir", "size_bytes": None}
                            for root in roots.roots if root.is_dir()], "truncated": False}
    path = roots.resolve(raw_path)
    if not path.is_dir():
        raise PathAccessError("NOT_A_DIRECTORY", "此路徑不是資料夾")
    wanted = {ext.casefold() for ext in (extensions or []) if ext}
    entries: list[dict[str, Any]] = []
    truncated = False
    try:
        children = sorted(path.iterdir(), key=lambda item: (not item.is_dir(), item.name.casefold()))
    except OSError:
        raise PathAccessError("LIST_FAILED", "無法讀取此資料夾") from None
    for child in children:
        try:
            resolved = child.resolve()
        except OSError:
            continue
        if not roots.contains(resolved):
            continue  # 符號連結指向允許範圍外：不顯示
        is_dir = child.is_dir()
        if not is_dir and wanted and child.suffix.casefold() not in wanted:
            continue
        if len(entries) >= MAX_LIST_ENTRIES:
            truncated = True
            break
        size = None
        if not is_dir:
            try:
                size = child.stat().st_size
            except OSError:
                size = None
        entries.append({"name": child.name, "path": str(child), "type": "dir" if is_dir else "file", "size_bytes": size})
    parent = path.parent if roots.contains(path.parent) and path.parent != path else None
    return {"path": str(path), "parent": str(parent) if parent else None, "roots": roots.public(),
            "entries": entries, "truncated": truncated}
