"""模型解耦 A｜六大能力（LLM / Image / Video / TTS / Upscale / Music）模型選項與專案選擇（純 stdlib）。

* 選項目錄：TTS 取自 ``tts_engine_registry``、Upscale 取自 ``upscale_stage_protocol``；其餘為內建預設，
  可由 :meth:`ModelCatalog.register_option` 或外部 JSON 擴充。
* 選擇存「能力 → 選項 id（單值）或 id 清單（複選，主模型在前）」；寫入前驗證：每一項都必須是該能力目前可用的選項（TTS 另須註冊表已啟用，SAPI 永遠拒絕）。
* 持久化：每專案一個 JSON（原子寫入、revision 樂觀鎖），不綁定資料庫。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from weakref import WeakValueDictionary
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.h3_base_models import BASE_MODELS, IMAGE_BASE_MODELS
from app.services.tts_engine_registry import DEFAULT_REGISTRY, TtsEngineRegistry
from app.services.tts_production_gate import TtsGateError, assert_no_sapi
from app.services.upscale_stage_protocol import registered_upscale_families

CAPABILITIES = ("llm", "image", "video", "tts", "upscale", "music")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
_PROJECT_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_MAX_FILE_BYTES = 16 * 1024
_LOCKS_GUARD = threading.Lock()
_PROJECT_LOCKS: WeakValueDictionary[str, Any] = WeakValueDictionary()
_LOCK_TIMEOUT = 2.0
_RETRY_INTERVAL = 0.025


class ModelOptionsError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class ModelOption:
    option_id: str
    display_name: str
    source: str = "builtin"
    available: bool = True
    note: str = ""


_DEFAULT_OPTIONS: dict[str, tuple[ModelOption, ...]] = {
    "llm": (ModelOption("openai-compatible-router", "OpenAI 相容（邏輯模型路由）"),),
    "image": (
        ModelOption("minimax-h3-image", "MiniMax-H3 Image（三視圖預設）"),
        *(ModelOption(m.model_id, m.label, note=m.note) for m in IMAGE_BASE_MODELS),  # W4264：新三視圖底模可自選
    ),
    "video": (
        ModelOption("minimax-h3-ref2va", "MiniMax-H3 Ref2VA"),
        ModelOption("minimax-h3-fl2va", "MiniMax-H3 FL2VA"),
        *(ModelOption(m.model_id, m.label, note=m.note) for m in BASE_MODELS),  # W4252：新 H3 主模型可自選
    ),
    "music": (ModelOption("ace-step", "ACE-Step"),),
}


def _check_cap(capability: Any) -> str:
    if type(capability) is not str or capability not in CAPABILITIES:
        raise ModelOptionsError("CAPABILITY_UNKNOWN", f"capability must be one of {CAPABILITIES}")
    return capability


# W4350：舊 id qwen3_tts（去重前註冊過的另一份）映射為合併後的 qwen3-tts，
# 舊選擇資料（selection JSON）與新 id 共用同一條目，不破壞既有資料。
_TTS_LEGACY_IDS = {"qwen3_tts": "qwen3-tts"}


def _canonical_option_id(capability: str, option_id: str) -> str:
    if capability == "tts":
        return _TTS_LEGACY_IDS.get(option_id, option_id)
    return option_id


def _normalize_stored_selection(sel: dict[str, Any]) -> dict[str, Any]:
    """讀回持久化選擇時把舊 tts id（qwen3_tts）映射為合併後的 qwen3-tts。"""
    out: dict[str, Any] = {}
    for k, v in sel.items():
        if k == "tts":
            if isinstance(v, list):
                v = [_canonical_option_id(k, item) for item in v]
            elif isinstance(v, str):
                v = _canonical_option_id(k, v)
        out[k] = v
    return out


def _stored_value_ok(value: Any) -> bool:
    """持久化選擇值形狀：單值字串（舊檔向後相容）或非空字串清單（複選）。"""
    return type(value) is str or (type(value) is list and bool(value) and all(type(x) is str for x in value))


class ModelCatalog:
    def __init__(self, tts_registry: TtsEngineRegistry | None = None) -> None:
        self._lock = threading.RLock()
        self._tts = tts_registry or DEFAULT_REGISTRY
        self._extra: dict[str, dict[str, ModelOption]] = {c: {} for c in CAPABILITIES}

    def register_option(self, capability: str, option: ModelOption) -> None:
        cap = _check_cap(capability)
        if cap in ("tts", "upscale"):
            raise ModelOptionsError("OPTION_MANAGED_ELSEWHERE", f"{cap} options come from their own registry")
        if not isinstance(option, ModelOption) or type(option.option_id) is not str or not _ID_RE.match(option.option_id):
            raise ModelOptionsError("OPTION_ID_INVALID", "option id must match ^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
        with self._lock:
            self._extra[cap][option.option_id] = option

    def list_options(self, capability: str) -> list[dict[str, Any]]:
        cap = _check_cap(capability)
        if cap == "tts":
            return [
                {"id": s["engine_id"], "name": s["display_name"], "source": s["source"],
                 "available": s["enabled"], "note": s["license_note"]}
                for s in self._tts.list_specs()
            ]
        if cap == "upscale":
            return [{"id": f, "name": f, "source": "registry", "available": True, "note": ""}
                    for f in registered_upscale_families()]
        with self._lock:
            merged = {o.option_id: o for o in _DEFAULT_OPTIONS.get(cap, ())}
            merged.update(self._extra[cap])
        return [{"id": o.option_id, "name": o.display_name, "source": o.source,
                 "available": o.available, "note": o.note} for o in merged.values()]

    def validate_choice(self, capability: str, option_id: Any) -> str:
        cap = _check_cap(capability)
        if type(option_id) is not str or not _ID_RE.match(option_id):
            raise ModelOptionsError("OPTION_ID_INVALID", "option id invalid")
        if cap == "tts":
            try:
                assert_no_sapi(option_id)
            except TtsGateError as exc:
                raise ModelOptionsError("SAPI_FORBIDDEN_IN_PRODUCTION", "SAPI can never be selected") from exc
        if cap == "tts" and option_id in _TTS_LEGACY_IDS:
            option_id = _canonical_option_id(cap, option_id)  # W4350：舊 id qwen3_tts → qwen3-tts
        for opt in self.list_options(cap):
            if opt["id"] == option_id:
                if not opt["available"]:
                    raise ModelOptionsError("OPTION_UNAVAILABLE", f"{option_id} is registered but not enabled/available")
                return option_id
        raise ModelOptionsError("OPTION_UNKNOWN", f"{option_id!r} is not an option for {cap}")


@contextmanager
def _project_write_lock(path: Path):
    key = os.path.normcase(str(path.resolve()))
    with _LOCKS_GUARD:
        local_lock = _PROJECT_LOCKS.get(key)
        if local_lock is None:
            local_lock = threading.Lock()
            _PROJECT_LOCKS[key] = local_lock
    with local_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Keep the sidecar inode stable across replacements and process exits.
        with path.with_suffix(".lock").open("a+b") as sidecar:
            if os.name == "nt":
                import msvcrt

                def acquire():
                    sidecar.seek(0)
                    msvcrt.locking(sidecar.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                def acquire():
                    fcntl.flock(sidecar, fcntl.LOCK_EX | fcntl.LOCK_NB)

            deadline = time.monotonic() + _LOCK_TIMEOUT
            while True:
                try:
                    acquire()
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(_RETRY_INTERVAL)
            # Closing the sidecar releases its OS lock, including on failure.
            yield


def _replace_selection(tmp: str, destination: Path) -> None:
    deadline = time.monotonic() + _LOCK_TIMEOUT
    while True:
        try:
            os.replace(tmp, destination)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_RETRY_INTERVAL)


class SelectionStore:
    """每專案一個 JSON；project_id 嚴格字元白名單，路徑絕不逃逸 root。"""

    def __init__(self, root: str | Path, catalog: ModelCatalog) -> None:
        self._root = Path(root).resolve()
        self._catalog = catalog

    def _path(self, project_id: Any) -> Path:
        pid = str(project_id) if type(project_id) is int else project_id
        if type(pid) is not str or not _PROJECT_RE.fullmatch(pid):
            raise ModelOptionsError("PROJECT_ID_INVALID", "project id invalid")
        return self._root / f"{pid}.model_selection.json"

    def get(self, project_id: Any) -> dict[str, Any]:
        p = self._path(project_id)
        if not p.is_file():
            return {"revision": 0, "selection": {}}
        try:
            if p.stat().st_size > _MAX_FILE_BYTES:
                raise ValueError("too large")
            data = json.loads(p.read_text(encoding="utf-8"))
            sel = data["selection"]
            rev = data["revision"]
            if type(rev) is not int or not isinstance(sel, dict) or any(k not in CAPABILITIES or not _stored_value_ok(v) for k, v in sel.items()):
                raise ValueError("shape")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ModelOptionsError("SELECTION_FILE_CORRUPT", "stored selection is unreadable") from exc
        return {"revision": rev, "selection": _normalize_stored_selection(dict(sel))}

    def _validate_value(self, capability: str, value: Any) -> Any:
        """單值字串原樣驗證；清單逐項驗證、去重保序（主模型在前由呼叫端保證）。空清單拒絕。"""
        if type(value) is list:
            if not value:
                raise ModelOptionsError("SELECTION_EMPTY", "option list must not be empty")
            seen: list[str] = []
            for item in value:
                ok = self._catalog.validate_choice(capability, item)
                if ok not in seen:
                    seen.append(ok)
            return seen
        return self._catalog.validate_choice(capability, value)

    def set(self, project_id: Any, updates: Any, *, expected_revision: int | None = None) -> dict[str, Any]:
        if not isinstance(updates, dict) or not updates:
            raise ModelOptionsError("SELECTION_EMPTY", "updates must be a non-empty object")
        clean = {_check_cap(k): self._validate_value(k, v) for k, v in updates.items()}  # 全數驗證後才寫
        p = self._path(project_id)
        try:
            with _project_write_lock(p):
                cur = self.get(project_id)
                if expected_revision is not None and expected_revision != cur["revision"]:
                    raise ModelOptionsError("REVISION_CONFLICT", f"expected {expected_revision}, current {cur['revision']}")
                new = {"revision": cur["revision"] + 1, "selection": {**cur["selection"], **clean}}
                fd, tmp = tempfile.mkstemp(dir=self._root, suffix=".tmp")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                        json.dump(new, fh, ensure_ascii=False)
                    _replace_selection(tmp, p)
                finally:
                    Path(tmp).unlink(missing_ok=True)
        except OSError as exc:
            raise ModelOptionsError("SELECTION_STORAGE_UNAVAILABLE", "selection could not be persisted") from exc
        return new

    def overview(self, project_id: Any, *, state: dict[str, Any] | None = None) -> dict[str, Any]:
        cur = self.get(project_id) if state is None else state
        capabilities = []
        for c in CAPABILITIES:
            value = cur["selection"].get(c)
            ids = [] if value is None else ([value] if type(value) is str else list(value))
            capabilities.append({
                "capability": c,
                "selected": ids[0] if ids else None,  # 向後相容：主模型仍是單值
                "selected_ids": ids,  # 複選：主模型在前
                "options": self._catalog.list_options(c),
            })
        return {"revision": cur["revision"], "capabilities": capabilities}
