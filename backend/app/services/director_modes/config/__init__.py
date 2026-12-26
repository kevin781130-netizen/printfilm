"""FILMPRINT director_modes ComfyUI runtime 引用設定（Phase 3；純 Python stdlib）。

載入 ``comfyui_runtime.yaml``（本目錄；最小 YAML-subset 解析器——僅支援本設定檔
所需之巢狀 dict／list／純量，**無第三方依賴**），并提供 ComfyUI 呼叫前的
**GPU 互斥控管 helper**（經 ``<AI_ROOT>/orca-dispatch\\gpu_mutex.py`` CLI acquire/release
``<AI_ROOT>/cache\\gpu.lock``）。本模組**只引用路徑**——绝不实际啟動 ComfyUI、不碰 GPU
（L5 真 GPU ``GATED NOT RUN``；實際生成需用戶授权）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_CONFIG_PATH = os.path.join(_HERE, "comfyui_runtime.yaml")


class RuntimeConfigError(ValueError):
    """設定載入／GPU 互斥失败；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


# ---------------------------------------------------------------- 最小 YAML-subset 解析
def _parse_scalar(text: str) -> Any:
    t = text.strip()
    if t.startswith('"') and t.endswith('"') and len(t) >= 2:
        return t[1:-1]
    if t.startswith("'") and t.endswith("'") and len(t) >= 2:
        return t[1:-1]
    low = t.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "none", "~", ""):
        return None
    try:
        return int(t)
    except ValueError:
        pass
    try:
        return float(t)
    except ValueError:
        pass
    return t


def _strip_comment(line: str) -> str:
    out: List[str] = []
    quote: Optional[str] = None
    for ch in line:
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            continue
        if ch == "#":
            break
        out.append(ch)
    return "".join(out).rstrip()


def _parse_block(lines: List[tuple], idx: int, indent: int) -> tuple:
    """回傳 (parsed_value, next_idx)。支援 dict／list／純量巢狀。"""
    if idx >= len(lines):
        return None, idx
    first_indent, content = lines[idx]
    if content.startswith("- "):
        items: List[Any] = []
        while idx < len(lines):
            ind, c = lines[idx]
            if ind < indent or not c.startswith("- "):
                break
            item_body = c[2:].strip()
            idx += 1
            if not item_body:
                val, idx = _parse_block(lines, idx, ind + 2)
                items.append(val)
            elif ":" in item_body and not item_body.startswith(('"', "'")):
                # list of dicts：以 "- key: value" 起頭，后续行续指標
                sub_lines: List[tuple] = [(ind + 2, item_body)]
                while idx < len(lines) and lines[idx][0] > ind and \
                        not lines[idx][1].startswith("- "):
                    sub_lines.append(lines[idx])
                    idx += 1
                d, _ = _parse_block(sub_lines, 0, ind + 2)
                items.append(d)
            else:
                items.append(_parse_scalar(item_body))
        return items, idx
    mapping: Dict[str, Any] = {}
    while idx < len(lines):
        ind, c = lines[idx]
        if ind < indent:
            break
        if ind > indent:
            raise RuntimeConfigError("INVALID_YAML", f"缩排异常：{c!r}")
        if ":" not in c:
            raise RuntimeConfigError("INVALID_YAML", f"非 key: value 行：{c!r}")
        key, _, rest = c.partition(":")
        key = key.strip()
        rest = rest.strip()
        idx += 1
        if rest:
            mapping[key] = _parse_scalar(rest)
        else:
            if idx < len(lines) and lines[idx][0] > ind:
                val, idx = _parse_block(lines, idx, lines[idx][0])
                mapping[key] = val
            elif idx < len(lines) and lines[idx][0] == ind and \
                    lines[idx][1].startswith("- "):
                val, idx = _parse_block(lines, idx, ind)
                mapping[key] = val
            else:
                mapping[key] = None
    return mapping, idx


def load_runtime_config(path: str = _CONFIG_PATH) -> Dict[str, Any]:
    """載入 comfyui_runtime.yaml（最小 YAML-subset；畸形→RuntimeConfigError）。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as exc:
        raise RuntimeConfigError("CONFIG_READ_FAILED", str(exc)) from exc
    lines: List[tuple] = []
    for line in raw.splitlines():
        cleaned = _strip_comment(line)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.strip()))
    if not lines:
        raise RuntimeConfigError("EMPTY_CONFIG", "設定檔為空")
    value, _ = _parse_block(lines, 0, lines[0][0])
    if not isinstance(value, dict):
        raise RuntimeConfigError("INVALID_CONFIG", "頂層必為 mapping")
    return value


# ---------------------------------------------------------------- GPU 互斥控管
def _mutex_info(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = config or load_runtime_config()
    gm = cfg.get("gpu_mutex") if isinstance(cfg, dict) else None
    if not isinstance(gm, dict):
        raise RuntimeConfigError("NO_GPU_MUTEX_CONFIG", "設定缺 gpu_mutex 段")
    for key in ("lock_path", "mutex_script", "owner"):
        if not gm.get(key):
            raise RuntimeConfigError("NO_GPU_MUTEX_CONFIG", f"gpu_mutex 缺 {key}")
    return gm


@contextmanager
def gpu_guard(task_id: str, *, owner: Optional[str] = None,
              ttl_sec: Optional[int] = None,
              config: Optional[Dict[str, Any]] = None) -> Iterator[Dict[str, Any]]:
    """ComfyUI 呼叫前的 GPU 互斥守衛（contextmanager）。

    - 進入：``gpu_mutex.py acquire``（fail-closed：GPU_LOCK_BUSY→RuntimeConfigError，
      绝不排隊強佔）；成功後才允许呼叫 ComfyUI。
    - 離開（含例外）：``gpu_mutex.py release``（只核 owner+task，絕不刪對方鎖）。
    - **本 helper 只管理鎖檔，不啟動 ComfyUI、不碰 GPU**（L5 GATED NOT RUN）。
    """
    gm = _mutex_info(config)
    # 路徑以 ${FP_AI_ROOT} 指定；未設定時展開失敗 -> 下方 isfile 檢查 fail-closed。
    script = os.path.expandvars(gm["mutex_script"])
    lock_path = os.path.expandvars(gm["lock_path"])
    own = owner or gm["owner"]
    ttl = int(ttl_sec or gm.get("default_ttl_sec") or 900)
    if not isinstance(task_id, str) or not task_id.strip():
        raise RuntimeConfigError("INVALID_TASK_ID", "task_id 必為非空字串")
    if not os.path.isfile(script):
        raise RuntimeConfigError("MUTEX_SCRIPT_MISSING", f"gpu_mutex.py 不存在：{script}")
    py = sys.executable
    acquire = subprocess.run(
        [py, script, "acquire", "--owner", own, "--task", task_id.strip(),
         "--ttl", str(ttl), "--lock-path", lock_path],
        capture_output=True, text=True, timeout=60)
    if acquire.returncode != 0:
        raise RuntimeConfigError(
            "GPU_LOCK_BUSY",
            f"GPU 鎖取得失败（rc={acquire.returncode}）：{(acquire.stdout or acquire.stderr).strip()[:300]}")
    token = None
    try:
        payload = json.loads(acquire.stdout)
        token = payload.get("token") if isinstance(payload, dict) else None
    except (json.JSONDecodeError, AttributeError):
        token = None
    try:
        yield {"owner": own, "task_id": task_id.strip(), "token": token,
               "lock_path": lock_path}
    finally:
        cmd = [py, script, "release", "--owner", own, "--task", task_id.strip(),
               "--lock-path", lock_path]
        if token:
            cmd += ["--token", token, "--exit-confirmed"]
        subprocess.run(cmd, capture_output=True, text=True, timeout=60)


__all__ = ["RuntimeConfigError", "load_runtime_config", "gpu_guard"]
