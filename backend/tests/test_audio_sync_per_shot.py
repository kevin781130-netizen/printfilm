"""逐鏡配音對齊：鏡長取 audio+0.5s、過長影片 trim、無雙聲、9:16 直式、shot_no 順序（零 GPU，真 ffmpeg 小檔）。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.services import pipeline
from app.services.ffmpeg_compose import ComposeOptions, ShotMedia, compose_project, probe_duration


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _clip(path: Path, seconds: float, *, tone: bool = True) -> Path:
    cmd = ["-f", "lavfi", "-i", f"color=c=red:s=320x240:d={seconds}:r=24"]
    if tone:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=880:duration={seconds}"]
    _ff(*cmd, "-c:v", "libx264", "-pix_fmt", "yuv420p", *(["-c:a", "aac"] if tone else []), str(path))
    return path


def _voice(path: Path, seconds: float, hz: int = 220) -> Path:
    _ff("-f", "lavfi", "-i", f"sine=frequency={hz}:duration={seconds}", "-c:a", "libmp3lame", str(path))
    return path


def _probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


# ---- 純函式 ----
@pytest.mark.parametrize("audio,expected", [(3.5, 4.0), (1.0, 3.0), (9.2, 9.7), (40.0, 30.0)])
def test_narration_shot_duration_is_audio_plus_tail_clamped(audio, expected):
    from app.services.ffmpeg_compose import narration_shot_duration
    assert narration_shot_duration(audio, lo=3.0, hi=30.0) == pytest.approx(expected)


def test_independent_audio_requires_distinct_files_not_the_full_track(tmp_path):
    full = tmp_path / "full_narration.mp3"
    full.write_bytes(b"x")
    a, b = tmp_path / "a.mp3", tmp_path / "b.mp3"
    a.write_bytes(b"1"); b.write_bytes(b"2")
    mk = lambda p, n: ShotMedia(shot_no=n, duration=4, narration="x", video_path=None, audio_path=p)  # noqa: E731
    assert pipeline.per_shot_audio_independent([mk(a, 1), mk(b, 2)], full) is True
    assert pipeline.per_shot_audio_independent([mk(full, 1), mk(full, 2)], full) is False  # 全部指向整片音檔
    assert pipeline.per_shot_audio_independent([mk(a, 1), mk(a, 2)], full) is False  # 重複
    assert pipeline.per_shot_audio_independent([mk(a, 1), mk(None, 2)], full) is False  # 缺檔不靜默錯位
    assert pipeline.per_shot_audio_independent([], full) is False


def test_dispatch_duration_uses_audio_plus_tail_only_for_independent_audio(tmp_path):
    full = tmp_path / "full.mp3"
    own = _voice(tmp_path / "own.mp3", 3.5)
    assert pipeline.video_gen_duration(8, own, full, lo=3, hi=30) == 4
    assert pipeline.video_gen_duration(8, full, full, lo=3, hi=30) == 8  # 整片音檔不代表本鏡
    assert pipeline.video_gen_duration(8, None, full, lo=3, hi=30) == 8


def test_duplicate_shot_no_is_rejected():
    mk = lambda n: ShotMedia(shot_no=n, duration=4, narration="x", video_path=None, audio_path=None)  # noqa: E731
    with pytest.raises(RuntimeError):
        pipeline.ordered_shot_media([mk(2), mk(2)])
    assert [m.shot_no for m in pipeline.ordered_shot_media([mk(3), mk(1), mk(2)])] == [1, 2, 3]


# ---- 真 ffmpeg ----
def test_per_shot_voice_aligned_long_video_trimmed_no_double_voice(tmp_path):
    shots = []
    for no, (vid, aud) in enumerate([(8.0, 3.0), (8.0, 2.0)], start=1):
        v = _clip(tmp_path / f"v{no}.mp4", vid, tone=True)  # 影片自帶 AI 雜聲
        a = _voice(tmp_path / f"a{no}.mp3", aud)
        shots.append(ShotMedia(shot_no=no, duration=aud + 0.5, narration="旁白", video_path=v, audio_path=a))
    out = tmp_path / "out.mp4"
    compose_project(shots, out, ComposeOptions(ratio="16:9", full_audio_path=None, keep_video_sfx=False, prefer_video_audio=False))
    total = probe_duration(out)
    assert total == pytest.approx(3.5 + 2.5, abs=0.25)  # 8s 影片被 trim 成 audio+0.5
    streams = _probe(out)["streams"]
    assert [s["codec_type"] for s in streams].count("audio") == 1
    # 第二鏡（3.5s 起）旁白仍在：音訊沒有提早結束
    r = subprocess.run(["ffmpeg", "-ss", "3.7", "-t", "1.5", "-i", str(out), "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True)
    mean = [float(l.split("mean_volume:")[1].split()[0]) for l in r.stderr.splitlines() if "mean_volume:" in l][0]
    assert mean > -40.0


def test_no_amix_when_sfx_disabled(tmp_path, monkeypatch):
    import app.services.ffmpeg_compose as fc
    seen: list[str] = []
    real = fc._run
    monkeypatch.setattr(fc, "_run", lambda cmd, *a, **k: (seen.append(" ".join(map(str, cmd))), real(cmd, *a, **k))[1])
    v = _clip(tmp_path / "v.mp4", 4.0, tone=True)
    a = _voice(tmp_path / "a.mp3", 2.0)
    compose_project([ShotMedia(shot_no=1, duration=2.5, narration="x", video_path=v, audio_path=a)], tmp_path / "o.mp4",
                    ComposeOptions(keep_video_sfx=False))
    assert not [c[:300] for c in seen if "amix=" in c]


def test_vertical_canvas_for_9_16(tmp_path):
    v = _clip(tmp_path / "v.mp4", 2.0, tone=False)
    a = _voice(tmp_path / "a.mp3", 1.5)
    out = tmp_path / "o.mp4"
    compose_project([ShotMedia(shot_no=1, duration=2.0, narration="x", video_path=v, audio_path=a)], out, ComposeOptions(ratio="9:16"))
    vs = [s for s in _probe(out)["streams"] if s["codec_type"] == "video"][0]
    assert vs["height"] > vs["width"]


def test_plan_shot_timing_per_shot_drops_full_track_and_sets_audio_plus_tail(tmp_path):
    full = _voice(tmp_path / "full.mp3", 10)
    media = []
    for no, aud in enumerate([3.0, 2.0], start=1):
        media.append(ShotMedia(shot_no=no, duration=8.0, narration="x", video_path=_clip(tmp_path / f"v{no}.mp4", 8.0, tone=False),
                               audio_path=_voice(tmp_path / f"a{no}.mp3", aud)))
    got = pipeline.plan_shot_timing(media, full, native_audio=False, mode="full", max_shot=30)
    assert got is None
    assert [round(m.duration, 1) for m in media] == [3.5, 3.0]


def test_plan_shot_timing_shared_full_track_keeps_legacy_behavior(tmp_path):
    full = _voice(tmp_path / "full.mp3", 10)
    media = [ShotMedia(shot_no=n, duration=3.0, narration="x", video_path=_clip(tmp_path / f"v{n}.mp4", 6.0, tone=False), audio_path=full)
             for n in (1, 2)]
    got = pipeline.plan_shot_timing(media, full, native_audio=False, mode="full", max_shot=30)
    assert got == full
    assert [round(m.duration) for m in media] == [6, 6]


def test_plan_shot_timing_native_audio_never_per_shot(tmp_path):
    media = [ShotMedia(shot_no=n, duration=3.0, narration="x", video_path=None, audio_path=_voice(tmp_path / f"a{n}.mp3", 2.0 + n))
             for n in (1, 2)]
    assert pipeline.plan_shot_timing(media, None, native_audio=True, mode="full", max_shot=30) is None
    assert [m.duration for m in media] == [3.0, 3.0]
