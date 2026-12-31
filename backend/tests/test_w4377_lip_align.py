"""W4377 ①：組裝音訊依引擎片段實際開口時間對齊台詞；無台詞鏡不保留引擎自生人聲。"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import director_assemble as asm

FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")


def _burst_pattern(path: Path, pre: float, total: float, freq: int = 300):
    """「說話」樣式：pre 秒靜音後，0.4s 音、0.2s 停、0.6s 音（有起伏，供包絡對位）。"""
    graph = (f"aevalsrc='if(between(t,{pre},{pre}+0.4)+between(t,{pre}+0.6,{pre}+1.2),0.5*sin(2*PI*{freq}*t),0)'"
             f":s=44100:d={total}")
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", graph, "-c:a", "pcm_s16le", str(path)], check=True, capture_output=True)


def _clip_with_audio(path: Path, wav: Path, secs: float):
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"color=c=gray:s=64x64:r=24:d={secs}", "-i", str(wav),
                    "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(path)], check=True, capture_output=True)


def _onset(path: Path, start: float = 0.0, dur: float = 30.0) -> float | None:
    """輸出音軌從 start 起第一個非靜音時間（相對 start）。"""
    r = subprocess.run([FFMPEG, "-ss", str(start), "-t", str(dur), "-i", str(path), "-af",
                        "silencedetect=noise=-30dB:d=0.1", "-f", "null", "-"], capture_output=True, text=True)
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", r.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    if not starts:
        return 0.0
    if starts[0] > 0.05:
        return 0.0
    total = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                                 capture_output=True, text=True).stdout) - start
    # ffmpeg 在檔尾也會印 silence_end：靜音一路到檔尾＝整段沒聲音
    return ends[0] if ends and ends[0] < min(dur, total) - 0.1 else None


def test_locate_dialogue_finds_lag_in_envelopes():
    wav = [0, 0, 5, 5, 0, 7, 7, 7, 0, 0]
    clip = [1] * 30 + wav + [1] * 10
    lag, score = asm.locate_dialogue(clip, wav)
    assert lag == 30 and score > 0.9
    lag2, score2 = asm.locate_dialogue([0.0] * 50, wav)
    assert score2 < 0.5


def test_dialogue_aligned_to_engine_mouth_not_shot_start(tmp_path):
    p3 = tmp_path / "p"
    (p3 / "audio").mkdir(parents=True)
    tts = p3 / "audio" / "shot_001_role1.wav"
    _burst_pattern(tts, pre=0.1, total=1.5)
    engine_audio = tmp_path / "engine.wav"
    _burst_pattern(engine_audio, pre=3.0, total=6.0)
    clip = tmp_path / "shot_001.mp4"
    _clip_with_audio(clip, engine_audio, 6.0)
    out = p3 / "assembled.mp4"
    asm.assemble([(1, clip)], out, music=None, role="bed", ffmpeg=FFMPEG, audio_mode="original", trim_dialogue_silence=True)
    onset = _onset(out)
    assert onset is not None and abs(onset - 3.0) < 0.15, f"dialogue should start at engine mouth 3.0s, got {onset}"


def test_user_offset_still_applies_on_top_of_alignment(tmp_path):
    p3 = tmp_path / "p"
    (p3 / "audio").mkdir(parents=True)
    _burst_pattern(p3 / "audio" / "shot_001_role1.wav", pre=0.1, total=1.5)
    engine_audio = tmp_path / "engine.wav"
    _burst_pattern(engine_audio, pre=2.0, total=5.0)
    clip = tmp_path / "shot_001.mp4"
    _clip_with_audio(clip, engine_audio, 5.0)
    out = p3 / "assembled.mp4"
    asm.assemble([(1, clip)], out, music=None, role="bed", ffmpeg=FFMPEG, audio_mode="original",
                 audio_offset_ms=200, trim_dialogue_silence=True)
    onset = _onset(out)
    assert onset is not None and abs(onset - 2.2) < 0.15, onset


def test_no_dialogue_shot_drops_engine_generated_voice(tmp_path):
    p3 = tmp_path / "p"
    (p3 / "audio").mkdir(parents=True)
    engine_audio = tmp_path / "engine.wav"
    _burst_pattern(engine_audio, pre=0.5, total=4.0)
    clip = tmp_path / "shot_002.mp4"
    _clip_with_audio(clip, engine_audio, 4.0)
    out = p3 / "assembled.mp4"
    asm.assemble([(2, clip)], out, music=None, role="bed", ffmpeg=FFMPEG, audio_mode="original", trim_dialogue_silence=True)
    assert _onset(out) is None, "no-dialogue shot must not carry the engine's invented voice"


def test_late_mouth_is_clamped_so_the_whole_line_fits_the_shot(tmp_path):
    p3 = tmp_path / "p"
    (p3 / "audio").mkdir(parents=True)
    _burst_pattern(p3 / "audio" / "shot_001_role1.wav", pre=0.1, total=1.5)
    engine_audio = tmp_path / "engine.wav"
    _burst_pattern(engine_audio, pre=5.5, total=6.0)  # 引擎在 5.5s 才開口，1.2s 台詞會超出 6s 鏡頭
    clip = tmp_path / "shot_001.mp4"
    _clip_with_audio(clip, engine_audio, 6.0)
    out = p3 / "assembled.mp4"
    asm.assemble([(1, clip)], out, music=None, role="bed", ffmpeg=FFMPEG, audio_mode="original", trim_dialogue_silence=True)
    onset = _onset(out)
    assert onset is not None and 4.3 <= onset <= 4.85, f"line must end inside the shot, onset={onset}"
