"""H3-P0-B｜IndexTTS-2 嚴格生產契約：永久封殺 Windows SAPI 靜默降級。

* :func:`assert_no_sapi`：任何字串／argv／設定值出現 SAPI 系語音（SAPI、pyttsx3、
  System.Speech、SpeechSynthesizer、SpVoice、Microsoft Hanhan/Huihui/Yaoyao/Kangkang…）
  → ``SAPI_FORBIDDEN_IN_PRODUCTION``。
* :func:`assert_production_tts_allowed`：正式成片只准 ``indextts2`` provider。
* :func:`resolve_indextts_model`：由 models_index.json（category ``tts``、含 indextts2）
  解出權重目錄，嚴格限制在 models_root 內；缺權重 → ``TTS_MODEL_MISSING``，
  絕不退回 SAPI。
"""
from __future__ import annotations

import base64
import binascii
import re
from pathlib import Path
from typing import Any

from app.services.models_index_resolver import (
    ModelIndexError,
    entries_for,
    safe_path_under_root,
)

PRODUCTION_PROVIDERS = frozenset({"indextts2"})
_SAPI_RE = re.compile(
    r"sapi|pyttsx3|system\.speech|speechsynthesizer|spvoice|"
    r"microsoft[\s_\-]*(hanhan|huihui|yaoyao|kangkang|zira|david)|"
    r"hanhan|huihui|yaoyao|kangkang",  # 無 Microsoft 前綴（Hanhan Desktop、zh-TW-HanHanRUS）
    re.IGNORECASE,
)
_B64_RE = re.compile(r"[A-Za-z0-9+/_-]{16,}={0,2}")
_MAX_DEPTH = 6
_MAX_ITEMS = 10_000
_MAX_BYTES = 4_000_000


def _text_views(data: bytes) -> list[str]:
    """同一 bytes 的多重解碼視角：UTF-8、UTF-16 LE/BE（含奇偶位移）、去 NUL。"""
    views = [data.decode("utf-8", "ignore"), data.replace(b"\x00", b"").decode("utf-8", "ignore")]
    for off in (0, 1):
        chunk = data[off:]
        views.append(chunk.decode("utf-16-le", "ignore"))
        views.append(chunk.decode("utf-16-be", "ignore"))
    return views


def _scan_text(text: str, depth: int = 0) -> bool:
    """掃描字串；並解碼其中的 base64 片段（powershell -EncodedCommand 為 UTF-16LE base64）。"""
    if _SAPI_RE.search(text) or _SAPI_RE.search(text.replace("\x00", "")):
        return True
    if depth >= 2:
        return False
    for m in _B64_RE.finditer(text):
        token = m.group(0)
        pad = "=" * (-len(token.rstrip("=")) % 4)
        try:
            raw = base64.b64decode(token.rstrip("=").replace("-", "+").replace("_", "/") + pad, validate=False)
        except (binascii.Error, ValueError):
            continue
        if not raw:
            continue
        for view in _text_views(raw):
            if _scan_text(view, depth + 1):
                return True
    return False


class TtsGateError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _walk(value: Any, depth: int, budget: list[int]) -> bool:
    budget[0] -= 1
    if budget[0] < 0 or depth > _MAX_DEPTH:
        raise TtsGateError("TTS_INPUT_TOO_COMPLEX", "refusing to scan oversized/deep input")
    if isinstance(value, (str, bytes, bytearray)):
        if isinstance(value, str):
            if len(value) > _MAX_BYTES:
                raise TtsGateError("TTS_INPUT_TOO_COMPLEX", "refusing to scan oversized string")
            return _scan_text(value)
        data = bytes(value)
        if len(data) > _MAX_BYTES:
            raise TtsGateError("TTS_INPUT_TOO_COMPLEX", "refusing to scan oversized bytes")
        return any(_scan_text(v) for v in _text_views(data))
    if isinstance(value, dict):
        return any(_walk(k, depth + 1, budget) or _walk(v, depth + 1, budget) for k, v in value.items())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_walk(v, depth + 1, budget) for v in value)
    if isinstance(value, Path):
        return _scan_text(str(value))
    return False


def assert_no_sapi(*values: Any) -> None:
    """任一值（含巢狀）含 SAPI 標記 → 拋 ``SAPI_FORBIDDEN_IN_PRODUCTION``。"""
    budget = [_MAX_ITEMS]
    for v in values:
        if _walk(v, 0, budget):
            raise TtsGateError("SAPI_FORBIDDEN_IN_PRODUCTION", "Windows SAPI voices are forbidden in production output")


def assert_production_tts_allowed(provider: Any, *, voice: Any = None, argv: Any = None) -> None:
    """正式成片語音閘門：非 IndexTTS-2 或帶 SAPI 標記一律 fail-closed。"""
    assert_no_sapi(provider, voice, argv)
    if not isinstance(provider, str) or provider.strip().lower() not in PRODUCTION_PROVIDERS:
        raise TtsGateError("TTS_PROVIDER_NOT_PRODUCTION", f"provider {provider!r} is not allowed for production")


def resolve_indextts_model(index_path: str | Path, models_root: str | Path | None = None) -> dict[str, Any]:
    """回傳 ``{slot_id, path}``；缺權重/路徑逃逸/多重候選皆 fail-closed。"""
    try:
        found = entries_for(index_path, "tts", "indextts2")
    except ModelIndexError as exc:
        raise TtsGateError("TTS_MODEL_MISSING" if exc.code == "INDEX_MISSING" else exc.code, str(exc)) from exc
    if not found:
        raise TtsGateError("TTS_MODEL_MISSING", "no indextts2 entry in models index; refusing SAPI fallback")
    if len(found) > 1:
        raise TtsGateError("TTS_MODEL_AMBIGUOUS", f"{len(found)} indextts2 entries")
    entry = found[0]
    root = Path(models_root) if models_root is not None else Path(index_path).resolve().parent
    try:
        path = safe_path_under_root(root, entry["relative_path"], want_dir=True)
    except ModelIndexError as exc:
        code = "TTS_MODEL_MISSING" if exc.code in ("MODEL_PATH_MISSING", "MODELS_ROOT_UNAVAILABLE") else exc.code
        raise TtsGateError(code, str(exc)) from exc
    return {"slot_id": entry["slot_id"], "path": str(path)}
