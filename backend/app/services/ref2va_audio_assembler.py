"""H3-REF2VA-B1｜Audio-First 單元音軌組裝（純 stdlib、fail-closed、嚴禁 SAPI）。

流程：可插拔 IndexTTS-2 runner 逐句產 WAV → 以 ``wave`` 量出精確毫秒 → 加固定緩衝
（開頭 400ms、句間 500ms、尾端 600ms）組成單元 ``<Audio 1>`` → 輸出
``source="audio_measured"`` 字幕時間戳 → 向上吸附 ``17k+5`` 幀數。總長 > 15.0 秒
fail-closed 拋 ``UNIT_AUDIO_EXCEEDS_15S``（要求重切單元，禁止加速）。
"""
from __future__ import annotations

import os
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from app.services.cinema_post_pipeline import SubtitleCue
from app.services.pacing_policy import REF2VA_FPS, snap_ref2va_frames
from app.services.tts_production_gate import assert_no_sapi, assert_production_tts_allowed

LEAD_MS = 400
GAP_MS = 500
TAIL_MS = 600
MAX_UNIT_MS = 15_000
CUE_SOURCE = "audio_measured"


class AudioAssemblyError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class MeasuredCue:
    start_ms: int
    end_ms: int
    text: str
    speaker: str
    source: str = CUE_SOURCE

    def to_subtitle_cue(self) -> SubtitleCue:
        return SubtitleCue(start_ms=self.start_ms, end_ms=self.end_ms, text=self.text, speaker=self.speaker)


def _read_wav(path: Path) -> tuple[tuple[int, int, int], bytes, int]:
    try:
        with wave.open(str(path), "rb") as w:
            params = (w.getnchannels(), w.getsampwidth(), w.getframerate())
            n = w.getnframes()
            data = w.readframes(n)
    except (wave.Error, EOFError, OSError) as exc:
        raise AudioAssemblyError("TTS_OUTPUT_INVALID", f"{path.name} is not a readable WAV: {exc}") from exc
    if n <= 0 or params[2] <= 0:
        raise AudioAssemblyError("TTS_OUTPUT_EMPTY", f"{path.name} has no audio frames")
    ms = round(n * 1000 / params[2])
    if ms <= 0:
        raise AudioAssemblyError("TTS_OUTPUT_EMPTY", f"{path.name} rounds to 0 ms")
    return params, data, ms


def _silence(params: tuple[int, int, int], ms: int) -> bytes:
    ch, width, rate = params
    return b"\x00" * (round(rate * ms / 1000) * ch * width)


def assemble_unit_audio(
    lines: Any,
    runner: Callable[..., Any],
    out_dir: str | Path,
    *,
    provider: Any = "indextts2",
    unit_id: str = "U001",
) -> dict[str, Any]:
    """逐句合成並組裝單元音軌；回傳 audio_path/total_ms/frames/cues。"""
    assert_production_tts_allowed(provider)
    assert_no_sapi(getattr(runner, "__name__", ""), getattr(runner, "__module__", ""))
    if not callable(runner):
        raise AudioAssemblyError("INVALID_RUNNER", "runner must be callable")
    if type(unit_id) is not str or not unit_id.isalnum():
        raise AudioAssemblyError("INVALID_UNIT_ID", "unit_id must be alphanumeric")
    if isinstance(lines, (str, bytes, Mapping)) or not isinstance(lines, Iterable):
        raise AudioAssemblyError("INVALID_LINES", "lines must be a list")
    items = list(lines)
    if not items:
        raise AudioAssemblyError("EMPTY_UNIT", "unit has no lines")
    out = Path(out_dir)
    if not out.is_dir():
        raise AudioAssemblyError("OUT_DIR_MISSING", "out_dir must be an existing directory")

    params0 = None
    created: list[Path] = []
    try:
        clips: list[tuple[bytes, int, str, str]] = []
        for i, ln in enumerate(items):
            if not isinstance(ln, Mapping) or type(ln.get("text")) is not str or not ln["text"].strip():
                raise AudioAssemblyError("INVALID_LINE", f"line[{i}] needs non-empty text")
            sid = ln.get("speaker_id")
            if sid not in ("S1", "S2"):
                raise AudioAssemblyError("INVALID_SPEAKER", f"line[{i}].speaker_id must be S1/S2")
            assert_no_sapi(ln.get("voice"))
            expected = (out / f"{unit_id}_L{i:02d}.wav").resolve()
            created.append(expected)
            got = runner(text=ln["text"], speaker_id=sid, voice=ln.get("voice"), output_path=expected)
            if got is None or Path(got).resolve() != expected:
                raise AudioAssemblyError("TTS_OUTPUT_PATH_MISMATCH", f"line[{i}] runner returned {got!r}")
            if not expected.is_file() or expected.stat().st_size == 0:
                raise AudioAssemblyError("TTS_OUTPUT_EMPTY", f"line[{i}] produced no file")
            params, data, ms = _read_wav(expected)
            if params0 is None:
                params0 = params
            elif params != params0:
                raise AudioAssemblyError("WAV_FORMAT_MISMATCH", f"line[{i}] format {params} != {params0}")
            clips.append((data, ms, ln["text"].strip(), sid))

        assert params0 is not None
        total_ms = LEAD_MS + sum(c[1] for c in clips) + GAP_MS * (len(clips) - 1) + TAIL_MS
        if total_ms > MAX_UNIT_MS:
            raise AudioAssemblyError(
                "UNIT_AUDIO_EXCEEDS_15S",
                f"unit audio {total_ms}ms > {MAX_UNIT_MS}ms; re-split the unit (no speed-up allowed)",
            )

    except BaseException:
        # 失敗（含 UNIT_AUDIO_EXCEEDS_15S / runner 例外）：清掉已產生的逐句暫存 WAV，目錄零殘留。
        for f in created:
            try:
                f.unlink()
            except FileNotFoundError:
                pass
        raise

    cues: list[MeasuredCue] = []
    t = LEAD_MS
    chunks = [_silence(params0, LEAD_MS)]
    for n, (data, ms, text, sid) in enumerate(clips):
        if n:
            chunks.append(_silence(params0, GAP_MS))
            t += GAP_MS
        cues.append(MeasuredCue(start_ms=t, end_ms=t + ms, text=text, speaker=sid))
        chunks.append(data)
        t += ms
    chunks.append(_silence(params0, TAIL_MS))

    final = out / f"{unit_id}_audio1.wav"
    part = out / f"{unit_id}_audio1.wav.part"
    try:
        with wave.open(str(part), "wb") as w:
            w.setnchannels(params0[0])
            w.setsampwidth(params0[1])
            w.setframerate(params0[2])
            w.writeframes(b"".join(chunks))
        os.replace(part, final)
    finally:
        if part.exists():
            part.unlink()
    _, _, measured_total = _read_wav(final)
    frames = snap_ref2va_frames(measured_total / 1000)
    return {
        "unit_id": unit_id,
        "audio_path": str(final),
        "total_ms": measured_total,
        "frames": frames,
        "fps": REF2VA_FPS,
        "cues": cues,
        "cue_source": CUE_SOURCE,
    }
