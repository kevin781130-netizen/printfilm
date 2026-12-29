"""Python 端的動畫引擎 selector 子行程包裝（契約對齊 STEPForge engines/engine_selector.ts，切片 3）。

- 以子行程呼叫 Node selector（argv 列表、不經 shell）：`<command> --manifest <file> --input <file>`；
  stdout 單一 JSON：成功 {"ok":true,engine_id,engine_version,output_contract}，失敗 {"ok":false,code,fallback?}。
- 失敗碼一律白名單解析：8 個穩定碼之外（含非字串、大小寫不符）降級 ENGINE_UNAVAILABLE；
  絕不轉出 runner 的 message／stderr／路徑。fallback 只是提示（僅 ENGINE_UNAVAILABLE 且為已知引擎）。
- 逾時／行程死亡／輸出不可解析 → ENGINE_UNAVAILABLE 且 retry_safe=False（結果未知，不可自動重送）。
- 可用引擎只讀 manifest 檔，不執行 selector、不渲染。
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT_ENV = "FILMPRINT_ENGINE_ROOT"      # 含 engines/ 目錄的 STEPForge 根（只讀 manifest）
CMD_ENV = "FILMPRINT_ENGINE_SELECTOR_CMD"  # JSON 陣列：selector runner 的 argv 前綴

ERROR_CODES = ("ENGINE_NOT_REGISTERED", "MANIFEST_INVALID", "VERSION_MISMATCH", "CAPABILITY_UNSUPPORTED",
               "INPUT_INVALID", "ENGINE_UNAVAILABLE", "OUTPUT_INCOMPLETE", "OUTPUT_MISMATCH")
SAFE_MESSAGES = {
    "ENGINE_NOT_REGISTERED": "engine id is not registered",
    "MANIFEST_INVALID": "engine manifest is invalid",
    "VERSION_MISMATCH": "engine version does not match the pin",
    "CAPABILITY_UNSUPPORTED": "engine capability is unsupported",
    "INPUT_INVALID": "render input is invalid",
    "ENGINE_UNAVAILABLE": "engine is unavailable",
    "OUTPUT_INCOMPLETE": "engine output is incomplete or malformed",
    "OUTPUT_MISMATCH": "engine output does not match the request",
}
OUTPUT_KEYS = ("codec", "duration_sec", "fps", "frame_count", "height", "rendered_path", "sha256", "width")
KNOWN_ENGINES = ("remotion", "motion_canvas")
_MAX_STDOUT = 1 << 20
_DEFAULT_TIMEOUT = 600.0


class EngineSelectorError(Exception):
    """穩定碼＋固定安全訊息；kind 為內部分類（reported/timeout/died/bad_output），retry_safe 預設 False。"""

    def __init__(self, code: str, *, fallback: str | None = None, kind: str = "reported", retry_safe: bool = False):
        if code not in SAFE_MESSAGES:
            code = "ENGINE_UNAVAILABLE"
        super().__init__(f"{code}: {SAFE_MESSAGES[code]}")
        self.code, self.fallback, self.kind, self.retry_safe = code, fallback, kind, retry_safe


class EngineConfigError(EngineSelectorError, ValueError):
    """MANIFEST_INVALID／INPUT_INVALID：呼叫端給的設定或輸入不對（ValueError 語意）。"""


_CONFIG_CODES = {"MANIFEST_INVALID", "INPUT_INVALID"}


def _error(code: Any, fallback: Any = None, *, kind: str = "reported") -> EngineSelectorError:
    code = code if isinstance(code, str) and code in SAFE_MESSAGES else "ENGINE_UNAVAILABLE"
    hint = fallback if code == "ENGINE_UNAVAILABLE" and isinstance(fallback, str) and fallback in KNOWN_ENGINES else None
    cls = EngineConfigError if code in _CONFIG_CODES else EngineSelectorError
    return cls(code, fallback=hint, kind=kind)


def command_from_env() -> list[str] | None:
    raw = os.environ.get(CMD_ENV, "").strip()
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    if isinstance(value, list) and value and all(isinstance(x, str) and x for x in value):
        return value
    return None


def run_selector(manifest: Mapping[str, Any], input_data: Mapping[str, Any], *, command: Sequence[str] | None = None,
                 timeout_sec: float = _DEFAULT_TIMEOUT, cwd: str | os.PathLike | None = None) -> dict[str, Any]:
    argv_prefix = list(command) if command is not None else command_from_env()
    if not argv_prefix or not all(isinstance(x, str) and x for x in argv_prefix):
        raise _error("INPUT_INVALID")  # selector 指令未設定：設定錯誤（ValueError）
    with tempfile.TemporaryDirectory(prefix="engine-selector-") as tmp:
        manifest_path, input_path = Path(tmp) / "manifest.json", Path(tmp) / "input.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8", newline="\n")
        input_path.write_text(json.dumps(input_data), encoding="utf-8", newline="\n")
        try:
            proc = subprocess.run([*argv_prefix, "--manifest", str(manifest_path), "--input", str(input_path)],
                                  capture_output=True, timeout=timeout_sec, cwd=cwd, shell=False, check=False)
        except subprocess.TimeoutExpired:
            raise _error("ENGINE_UNAVAILABLE", kind="timeout") from None
        except (OSError, ValueError):
            raise _error("ENGINE_UNAVAILABLE", kind="died") from None
    if len(proc.stdout) > _MAX_STDOUT:
        raise _error("ENGINE_UNAVAILABLE", kind="bad_output")
    try:
        data = json.loads(proc.stdout.decode("utf-8").strip().splitlines()[-1])
    except (ValueError, IndexError, UnicodeDecodeError):
        raise _error("ENGINE_UNAVAILABLE", kind="died" if proc.returncode else "bad_output") from None
    if not isinstance(data, dict):
        raise _error("ENGINE_UNAVAILABLE", kind="bad_output")
    if data.get("ok") is not True:
        raise _error(data.get("code"), data.get("fallback"))
    if proc.returncode != 0:
        raise _error("ENGINE_UNAVAILABLE", kind="died")
    out = data.get("output_contract")
    if (not isinstance(out, dict) or sorted(out) != sorted(OUTPUT_KEYS)
            or not isinstance(data.get("engine_id"), str) or not isinstance(data.get("engine_version"), str)):
        raise _error("OUTPUT_INCOMPLETE", kind="bad_output")
    return {"engine_id": data["engine_id"], "engine_version": data["engine_version"], "output_contract": out}


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _version(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def list_engines(root: str | os.PathLike | None) -> list[dict[str, Any]]:
    """只讀 manifest：remotion 讀 engines/remotion/manifest.json；motion_canvas 讀 schema 內的 id/version const。"""
    base = Path(root) / "engines" if root else None
    remotion = motion = None
    if base is not None:
        m = _read_json(base / "remotion" / "manifest.json")
        e = m.get("engine") if isinstance(m, dict) else None
        if isinstance(e, dict) and e.get("id") == "remotion":
            remotion = _version(e.get("version"))
        s = _read_json(base / "motioncanvas" / "manifest.schema.json")
        try:
            props = s["$defs"]["motion_canvas"]["properties"]
            if props["id"]["const"] == "motion_canvas":
                motion = _version(props["version"]["const"])
        except (TypeError, KeyError):
            motion = None
    return [{"id": "remotion", "version": remotion, "available": remotion is not None},
            {"id": "motion_canvas", "version": motion, "available": motion is not None}]
