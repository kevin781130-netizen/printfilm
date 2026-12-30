"""T5 音畫微調與首尾靜音修剪＋母帶末幀（W4199）：真 FFmpeg、零 GPU、fail-closed。"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services import director_assemble as asm

FFMPEG = shutil.which("ffmpeg")
need_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg missing")


def _dur(path: Path) -> float:
    r = subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr)
    assert m, f"no duration for {path}: {r.stderr[-200:]}"
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


def _has_audio(path: Path) -> bool:
    return "Audio:" in subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True).stderr


def _silence_then_tone(path: Path, silence=0.5, tone=0.5):
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                    "-f", "lavfi", "-i", "sine=frequency=440:r=44100",
                    "-filter_complex",
                    f"[0:a]atrim=0:{silence}[s];[1:a]atrim=0:{tone}[t];[s][t]concat=n=2:v=0:a=1[out]",
                    "-map", "[out]", "-c:a", "pcm_s16le", str(path)], check=True, capture_output=True)


def _pure_silence(path: Path, secs=1.0):
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=mono:d={secs}",
                    "-c:a", "pcm_s16le", str(path)], check=True, capture_output=True)


@need_ffmpeg
def test_prepare_dialogue_wav_trims_leading_silence(tmp_path):
    wav = tmp_path / "dlg.wav"
    _silence_then_tone(wav, silence=0.5, tone=0.5)
    assert abs(_dur(wav) - 1.0) < 0.15
    out = tmp_path / "dlg_trim.wav"
    result = asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=True, dest=out)
    assert result == out and out.is_file() and _has_audio(out)
    assert _dur(out) < 0.8, f"leading silence not trimmed: {_dur(out)}"


@need_ffmpeg
def test_prepare_dialogue_wav_offset_positive_and_negative(tmp_path):
    wav = tmp_path / "dlg.wav"
    _silence_then_tone(wav, silence=0.0, tone=1.0)
    pos = tmp_path / "pos.wav"
    asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=100, trim_dialogue_silence=False, dest=pos)
    assert pos.is_file() and _has_audio(pos)
    neg = tmp_path / "neg.wav"
    asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=-100, trim_dialogue_silence=False, dest=neg)
    assert neg.is_file() and _has_audio(neg)


@need_ffmpeg
def test_prepare_dialogue_wav_noop_when_no_processing(tmp_path):
    wav = tmp_path / "dlg.wav"
    _silence_then_tone(wav, silence=0.5, tone=0.5)
    result = asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=False)
    assert result == wav, "no processing requested returns original wav unchanged"


@need_ffmpeg
def test_prepare_dialogue_wav_falls_back_on_empty_trim(tmp_path):
    wav = tmp_path / "sil.wav"
    _pure_silence(wav, 1.0)
    out = tmp_path / "out.wav"
    result = asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=True, dest=out)
    assert result == wav, "all-silence trim yields empty; must fall back to original"


@need_ffmpeg
def test_prepare_dialogue_wav_overwrites_in_place_with_fallback(tmp_path):
    wav = tmp_path / "dlg.wav"
    _silence_then_tone(wav, silence=0.5, tone=0.5)
    result = asm.prepare_dialogue_wav(FFMPEG, wav, audio_offset_ms=0, trim_dialogue_silence=True)
    assert result == wav, "in-place overwrite returns the same path"
    assert _dur(wav) < 0.8, "in-place wav trimmed"


def test_assemble_in_accepts_new_fields():
    from app.api.director_workflow import AssembleIn
    body = AssembleIn(project_id=1, mode="short_drama", expected_shots=[1],
                      audio_offset_ms=100, trim_dialogue_silence=True)
    assert body.audio_offset_ms == 100 and body.trim_dialogue_silence is True
    defaults = AssembleIn(project_id=1, mode="short_drama", expected_shots=[1])
    assert defaults.audio_offset_ms == 0 and defaults.trim_dialogue_silence is True


def test_assemble_in_rejects_out_of_range_offset():
    from app.api.director_workflow import AssembleIn
    with pytest.raises(Exception):
        AssembleIn(project_id=1, mode="short_drama", expected_shots=[1], audio_offset_ms=501)
    with pytest.raises(Exception):
        AssembleIn(project_id=1, mode="short_drama", expected_shots=[1], audio_offset_ms=-501)


@need_ffmpeg
def test_export_master_produces_end_frame(tmp_path):
    from app.services import director_state as state
    from app.services import director_absorb_media as absorb_media
    folder = state.project_dir(tmp_path, 2)
    folder.mkdir(parents=True)
    shot = folder / "shot_001.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(shot)], check=True, capture_output=True)
    shutil.copyfile(shot, folder / "assembled.mp4")
    state.save_workspace(tmp_path, 2, {"no_subtitles": True,
                                      "shots": [{"shot_no": 1, "dialogues": [{"role_slot": 1, "text": "Hi"}]}]})
    result = absorb_media.export_master(tmp_path, 2)
    assert result["end_frame_url"].endswith("/master/episode_end_frame.png")
    assert result["master_video_url"].endswith("/assembled.mp4")
    assert result["handoff_url"].endswith("/master/cutpilot_handoff.json")
    assert result["shot_count"] == 1
    png = folder / "master" / "episode_end_frame.png"
    assert png.is_file() and png.stat().st_size > 0
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", "end frame is a valid PNG"


@need_ffmpeg
def test_assemble_original_offset_and_trim_never_shorten_video(tmp_path):
    """original 模式：台詞 wav 有開頭死靜音＋偏移，組裝後總片長不截短（apad 對齊）。"""
    clip = tmp_path / "a.mp4"
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", "color=c=red:s=320x240:d=2:r=24",
                    "-f", "lavfi", "-i", "sine=frequency=440:d=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)],
                   check=True, capture_output=True)
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    dlg = audio_dir / "shot_001_role1.wav"
    _silence_then_tone(dlg, silence=0.5, tone=1.0)
    out = tmp_path / "o.mp4"
    asm.assemble([(1, clip)], out, music=None, role="bed", ffmpeg=FFMPEG,
                 audio_mode="original", audio_offset_ms=100, trim_dialogue_silence=True)
    assert out.is_file()
    assert "Audio:" in subprocess.run([FFMPEG, "-i", str(out)], capture_output=True, text=True).stderr
    assert _dur(out) >= 1.9, f"video shortened by offset/trim: {_dur(out)}"
    assert _dur(dlg) < 1.6, f"dialogue wav leading silence not trimmed in place: {_dur(dlg)}"
