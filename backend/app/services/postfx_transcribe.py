"""W4610 M2 語音轉字幕接線：transcribe（Whisper）。

權重现状（W4610 盤點）：whisper/small.pt（483,617,219 B，SHA256 9ecf7799...）在
E:/FILMPRINT/models/whisper/，models_index.json 已登记（category=asr, family=whisper,
slot=asr-whisper-small）；openai-whisper/faster-whisper 套件未安装（三个 python 環境皆無）。
本模块只做接線与閘門：權重解析（复用 models_index_resolver，与 RIFE 同模式）、runner 注入契約、
段級驗證（起訖合法、单调、文字非空）、SRT 時間戳格式化与原子落檔。Runtime 未就緒時抛
RUNTIME_MISSING，不擅自安装。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable, Iterable

from app.services.models_index_resolver import ModelIndexError, entries_for, safe_path_under_root

Segment = tuple[float, float, str]  # (start_sec, end_sec, text)
Runner = Callable[[Path, Path], Iterable[Segment]]  # (model_path, audio) -> segments

SRT_TIME = re.compile(r"\b(\d{2}):(\d{2}):(\d{2}),(\d{3})\b")


class TranscribeError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def resolve_whisper_model(index_path: str | Path, models_root: str | Path | None = None) -> dict[str, Any]:
    """自 models_index 解析 whisper 權重（category=asr, family_hint=whisper）。"""
    try:
        found = entries_for(index_path, "asr", "whisper")
    except ModelIndexError as exc:
        raise TranscribeError(exc.code, str(exc)) from exc
    if not found:
        raise TranscribeError("WHISPER_MODEL_MISSING", "no whisper entry in models index")
    if len(found) > 1:
        raise TranscribeError("WHISPER_MODEL_AMBIGUOUS", f"{len(found)} whisper entries")
    root = Path(models_root) if models_root is not None else Path(index_path).resolve().parent
    entry = found[0]
    rel = entry["relative_path"]
    rp = Path(rel)
    try:
        path = safe_path_under_root(root, rel, want_dir=not rp.suffix)
    except ModelIndexError as exc:
        raise TranscribeError(exc.code, str(exc)) from exc
    return {"slot_id": entry["slot_id"], "path": path, "sha256": entry.get("sha256")}


def _fmt_ts(sec: float) -> str:
    if sec < 0 or not (sec == sec):  # NaN guard
        raise TranscribeError("BAD_SEGMENT", f"timestamp out of range: {sec!r}")
    ms = int(round(sec * 1000))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _validate_segments(segments: Iterable[Segment]) -> list[Segment]:
    out: list[Segment] = []
    prev_end = 0.0
    for i, seg in enumerate(segments):
        if not isinstance(seg, tuple) or len(seg) != 3:
            raise TranscribeError("BAD_SEGMENT", f"segment {i}: expected (start, end, text) tuple")
        start, end, text = seg
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            raise TranscribeError("BAD_SEGMENT", f"segment {i}: timestamps must be numeric")
        if not isinstance(text, str) or not text.strip():
            raise TranscribeError("BAD_SEGMENT", f"segment {i}: empty text")
        if start < 0 or end <= start:
            raise TranscribeError("BAD_SEGMENT", f"segment {i}: end must exceed start >= 0 ({start!r}, {end!r})")
        if start + 1e-6 < prev_end:
            raise TranscribeError("BAD_SEGMENT", f"segment {i}: not monotonic (start {start!r} < prev end {prev_end!r})")
        out.append((float(start), float(end), text.strip()))
        prev_end = float(end)
    return out


def _write_srt(path: Path, segments: list[Segment]) -> None:
    lines: list[str] = []
    for i, (start, end, text) in enumerate(segments, 1):
        lines.append(f"{i}\n{_fmt_ts(start)} --> {_fmt_ts(end)}\n{text}\n")
    path.write_text("\n".join(lines), encoding="utf-8")


def transcribe(
    audio: str | Path,
    out_srt: str | Path,
    *,
    runner: Runner | None = None,
    index_path: str | Path | None = None,
    models_root: str | Path | None = None,
    explicit_model_path: str | Path | None = None,
) -> dict[str, Any]:
    """語音轉字幕 ``audio`` → SRT ``out_srt``。runner 未注入时抛 RUNTIME_MISSING。"""
    if runner is None or not callable(runner):
        raise TranscribeError("RUNTIME_MISSING", "whisper runner not wired; install openai-whisper/faster-whisper or pass runner=")
    audio_p, dst_p = Path(audio), Path(out_srt)
    if not audio_p.is_file() or audio_p.stat().st_size <= 0:
        raise TranscribeError("SOURCE_MISSING", f"{audio_p.name} is not a non-empty file")
    if dst_p.resolve() == audio_p.resolve():
        raise TranscribeError("DST_IS_SOURCE", "dst must differ from src")
    if dst_p.exists():
        raise TranscribeError("DST_EXISTS", f"{dst_p.name} already exists; refusing to overwrite")
    if not dst_p.parent.is_dir():
        raise TranscribeError("DST_DIR_MISSING", dst_p.parent.name)

    if explicit_model_path is not None:
        model_path = Path(explicit_model_path)
        if not model_path.is_file():
            raise TranscribeError("WHISPER_MODEL_MISSING", f"{model_path} not found")
        slot = "explicit"
    else:
        if index_path is None:
            raise TranscribeError("INDEX_MISSING", "transcribe requires index_path or explicit_model_path")
        model = resolve_whisper_model(index_path, models_root)
        model_path, slot = model["path"], model["slot_id"]

    try:
        segments = _validate_segments(runner(model_path, audio_p))
    except TranscribeError:
        raise
    except Exception as exc:
        raise TranscribeError("RUNNER_FAILED", f"{type(exc).__name__}: {str(exc)[:120]}") from exc
    if not segments:
        raise TranscribeError("EMPTY_OUTPUT", "runner produced no segments")

    part = dst_p.with_name(dst_p.name + ".part")
    if part.exists():
        part.unlink()
    try:
        _write_srt(part, segments)
        _assert_srt(part, segments)
    except Exception as exc:
        _discard(part)
        if isinstance(exc, TranscribeError):
            raise
        raise TranscribeError("SRT_WRITE_FAILED", f"{type(exc).__name__}: {str(exc)[:120]}") from exc
    size = part.stat().st_size
    os.replace(part, dst_p)
    return {"dst": dst_p.name, "model_slot": slot, "segments": len(segments), "bytes": size}


def _assert_srt(path: Path, segments: list[Segment]) -> None:
    """回讀驗證：時間戳单调且與輸入一致（防格式化錯誤）。"""
    text = path.read_text(encoding="utf-8")
    blocks = [b for b in text.strip().split("\n\n") if b.strip()]
    if len(blocks) != len(segments):
        raise TranscribeError("SRT_MISMATCH", f"blocks {len(blocks)} != segments {len(segments)}")
    prev = -1.0
    for block, (start, end, _t) in zip(blocks, segments):
        m = re.findall(SRT_TIME, block)
        if len(m) < 2:
            raise TranscribeError("SRT_MISMATCH", f"bad timestamp format in block: {block[:60]!r}")
        def to_sec(parts) -> float:
            h, mi, s, ms = (int(x) for x in parts)
            return h * 3600 + mi * 60 + s + ms / 1000.0
        got_start, got_end = to_sec(m[0]), to_sec(m[1])
        if abs(got_start - start) > 0.001 or abs(got_end - end) > 0.001:
            raise TranscribeError("SRT_MISMATCH", f"timestamp drift: wrote {got_start}/{got_end}, want {start}/{end}")
        if got_start < prev:
            raise TranscribeError("SRT_MISMATCH", "timestamps not monotonic in written SRT")
        prev = got_start


def _discard(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass
