"""模型解耦 A｜生產級 TTS 引擎可插拔註冊表（純 stdlib）。

安全底線不變：SAPI／靜默降級永久封殺（由 ``tts_production_gate.assert_no_sapi`` 把關）。
註冊表只決定「哪些開源引擎可作為正式成片語音」：

* Built-in selections enabled by default: IndexTTS-2, Qwen3-TTS, and Edge-TTS.
* 外部 manifest（JSON）可註冊新引擎；引擎 id 嚴格白名單字元，且絕不可含 SAPI 標記。
* 未註冊、未啟用、或 id 不合法 → 一律 fail-closed（拋 :class:`TtsRegistryError`）。
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_BANNED_ID_TOKENS = ("sapi", "pyttsx", "speech", "windows", "microsoft", "sysvoice")
_MAX_MANIFEST_BYTES = 64 * 1024
_MAX_MANIFEST_ENGINES = 32


class TtsRegistryError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class TtsEngineSpec:
    engine_id: str
    family: str  # models_index 的 family（權重槽位查詢鍵）
    display_name: str
    license_note: str = ""
    source: str = "builtin"  # builtin | manifest | runtime


def _validate_id(engine_id: Any) -> str:
    if type(engine_id) is not str or not _ID_RE.fullmatch(engine_id):
        raise TtsRegistryError("TTS_ENGINE_ID_INVALID", "engine id must match ^[a-z][a-z0-9_]{1,31}$")
    _reject_system_voice(engine_id)
    return engine_id


def _reject_system_voice(identifier: str, display_name: str = "") -> None:
    from app.services.tts_production_gate import TtsGateError, assert_no_system_voice  # ??????

    if any(tok in identifier for tok in _BANNED_ID_TOKENS):
        raise TtsRegistryError("SAPI_FORBIDDEN_IN_PRODUCTION", "system voices can never be registered")
    try:
        assert_no_system_voice(identifier, display_name)
    except TtsGateError as exc:
        raise TtsRegistryError("SAPI_FORBIDDEN_IN_PRODUCTION", "system voices can never be registered") from exc


_BUILTIN: tuple[TtsEngineSpec, ...] = (
    TtsEngineSpec("indextts2", "indextts2", "IndexTTS-2", "bilibili 自訂授權（商用門檻需自行確認）"),
    TtsEngineSpec("qwen3-tts", "qwen3_tts", "Qwen3-TTS（本機 8190）", "Apache-2.0"),
    TtsEngineSpec("edge-tts", "edge_tts", "Edge-TTS（微軟免費神經語音）"),
    TtsEngineSpec("qwen3_tts", "qwen3_tts", "Qwen3-TTS", "Apache-2.0"),
    TtsEngineSpec("cosyvoice3", "cosyvoice3", "CosyVoice 3", "Apache-2.0"),
    TtsEngineSpec("voxcpm2", "voxcpm2", "VoxCPM2", "Apache-2.0"),
    TtsEngineSpec("gpt_sovits", "gpt_sovits", "GPT-SoVITS", "MIT"),
)
_DEFAULT_ENABLED = frozenset({"indextts2", "qwen3-tts", "edge-tts"})


class TtsEngineRegistry:
    def __init__(self, *, builtin: bool = True) -> None:
        self._lock = threading.RLock()
        self._specs: dict[str, TtsEngineSpec] = {}
        self._enabled: set[str] = set()
        if builtin:
            for spec in _BUILTIN:
                self._specs[spec.engine_id] = spec
            self._enabled = set(_DEFAULT_ENABLED)

    # -- 註冊 / 啟停 -------------------------------------------------
    def register(self, spec: TtsEngineSpec, *, enabled: bool = False, replace: bool = False) -> None:
        if not isinstance(spec, TtsEngineSpec):
            raise TtsRegistryError("TTS_SPEC_INVALID", "spec must be TtsEngineSpec")
        _validate_id(spec.engine_id)
        if type(spec.family) is not str or not _ID_RE.fullmatch(spec.family):
            raise TtsRegistryError("TTS_FAMILY_INVALID", "family must match ^[a-z][a-z0-9_]{1,31}$")
        _reject_system_voice(spec.family, spec.display_name)
        with self._lock:
            if spec.engine_id in self._specs and not replace:
                raise TtsRegistryError("TTS_ENGINE_EXISTS", f"{spec.engine_id} already registered")
            self._specs[spec.engine_id] = spec
            if enabled:
                self._enabled.add(spec.engine_id)
            else:
                self._enabled.discard(spec.engine_id)

    def enable(self, engine_id: Any) -> None:
        with self._lock:
            eid = self._require_registered(engine_id)
            self._enabled.add(eid)

    def disable(self, engine_id: Any) -> None:
        with self._lock:
            eid = self._require_registered(engine_id)
            self._enabled.discard(eid)

    def _require_registered(self, engine_id: Any) -> str:
        if type(engine_id) is not str or engine_id not in self._specs:
            raise TtsRegistryError("TTS_ENGINE_UNKNOWN", f"engine {engine_id!r} is not registered")
        return engine_id

    # -- 查詢 ---------------------------------------------------------
    def enabled_ids(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._enabled)

    def is_production_allowed(self, engine_id: Any) -> bool:
        if type(engine_id) is not str:
            return False
        with self._lock:
            return engine_id.strip().lower() in self._enabled

    def spec(self, engine_id: Any) -> TtsEngineSpec:
        with self._lock:
            return self._specs[self._require_registered(engine_id)]

    def list_specs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "engine_id": s.engine_id,
                    "family": s.family,
                    "display_name": s.display_name,
                    "license_note": s.license_note,
                    "source": s.source,
                    "enabled": s.engine_id in self._enabled,
                }
                for s in sorted(self._specs.values(), key=lambda x: x.engine_id)
            ]

    # -- 外部 manifest -----------------------------------------------
    def load_manifest(self, path: str | Path, *, allow_enable: bool = False) -> list[str]:
        """載入外部 manifest：``{"engines":[{"id","family","display_name","license","enabled"}]}``。

        全有或全無：任一項不合法即整份拒收、註冊表不變。回傳新註冊的 id 清單。
        manifest 內 ``enabled: true`` 預設不生效（外部檔案不得自行提權），須呼叫端傳 ``allow_enable=True``。
        """
        p = Path(path)
        try:
            if p.stat().st_size > _MAX_MANIFEST_BYTES:
                raise TtsRegistryError("TTS_MANIFEST_TOO_LARGE", "manifest exceeds 64 KiB")
            data = json.loads(p.read_text(encoding="utf-8"))
        except TtsRegistryError:
            raise
        except (OSError, ValueError) as exc:
            raise TtsRegistryError("TTS_MANIFEST_UNREADABLE", type(exc).__name__) from exc
        engines = data.get("engines") if isinstance(data, dict) else None
        if not isinstance(engines, list) or not engines or len(engines) > _MAX_MANIFEST_ENGINES:
            raise TtsRegistryError("TTS_MANIFEST_INVALID", "engines must be a non-empty list (<=32)")
        staged: list[tuple[TtsEngineSpec, bool]] = []
        seen: set[str] = set()
        for item in engines:
            if not isinstance(item, dict):
                raise TtsRegistryError("TTS_MANIFEST_INVALID", "engine entry must be an object")
            eid = _validate_id(item.get("id"))
            if eid in seen:
                raise TtsRegistryError("TTS_MANIFEST_INVALID", f"duplicate id {eid}")
            seen.add(eid)
            family = item.get("family", eid)
            name = item.get("display_name", eid)
            lic = item.get("license", "")
            if type(name) is not str or type(lic) is not str or len(name) > 80 or len(lic) > 120:
                raise TtsRegistryError("TTS_MANIFEST_INVALID", "display_name/license invalid")
            enabled = item.get("enabled", False)
            if type(enabled) is not bool:
                raise TtsRegistryError("TTS_MANIFEST_INVALID", "enabled must be bool")
            staged.append((TtsEngineSpec(eid, family, name, lic, "manifest"), enabled and allow_enable))
        with self._lock:
            for spec, _ in staged:
                if spec.engine_id in self._specs:
                    raise TtsRegistryError("TTS_ENGINE_EXISTS", f"{spec.engine_id} already registered")
            snapshot = (dict(self._specs), set(self._enabled))
            try:
                for spec, enabled in staged:
                    self.register(spec, enabled=enabled)
            except TtsRegistryError:
                self._specs, self._enabled = snapshot
                raise
        return [s.engine_id for s, _ in staged]


DEFAULT_REGISTRY = TtsEngineRegistry()


def enabled_engine_ids(registry: TtsEngineRegistry | None = None) -> frozenset[str]:
    return (registry or DEFAULT_REGISTRY).enabled_ids()
