"""逐鏡獨立配音：N 鏡 → N 個互不相同的音檔；audio_url / duration 寫入各鏡；能直接進逐鏡對齊。"""
from __future__ import annotations

import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from app.models import Shot, ShotStatus
from app.services import pipeline
from app.services.ffmpeg_compose import ShotMedia, probe_duration


def _mp3(path: Path, seconds: float, hz: int) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={hz}:duration={seconds}",
                    "-c:a", "libmp3lame", str(path)], check=True)


def _env(monkeypatch, tmp_path, secs):
    monkeypatch.setattr("app.services.storage.project_dir", lambda _pid: tmp_path)
    monkeypatch.setattr("app.services.storage.publish_local", lambda p: f"/static/p1/{Path(p).name}")
    monkeypatch.setattr("app.services.storage.local_path_from_url", lambda url: tmp_path / Path(str(url)).name)
    shots = [SimpleNamespace(id=10 + n, shot_no=n, duration=4.0, narration=f"第{n}句旁白", audio_url=None, status=ShotStatus.PENDING)
             for n in (1, 2, 3)]
    calls = []

    async def tts(text, voice, *, project_id=None, shot_no=None, duration_hint=4.0, **kw):
        calls.append((shot_no, text))
        dest = tmp_path / f"shot_{shot_no:03d}_tts.mp3"
        _mp3(dest, secs[shot_no - 1], 200 + 100 * shot_no)
        return f"/static/p1/{dest.name}"

    db = SimpleNamespace(get=AsyncMock(side_effect=lambda model, rid: next(s for s in shots if s.id == rid)), commit=AsyncMock(), add=Mock())

    @asynccontextmanager
    async def session():
        yield db

    return shots, calls, tts, session


async def test_three_shots_get_three_distinct_audio_files_and_measured_durations(tmp_path, monkeypatch):
    shots, calls, tts, session = _env(monkeypatch, tmp_path, [3.0, 2.0, 4.0])
    with patch.object(pipeline, "get_ark", return_value=SimpleNamespace(tts=tts)), \
         patch.object(pipeline, "_record_usage_est", AsyncMock()), \
         patch.object(pipeline, "AsyncSessionLocal", session):
        await pipeline._synthesize_continuous_audio(1, voice="v", shot_rows=shots, force=True)
    assert [c[0] for c in calls] == [1, 2, 3] and [c[1] for c in calls] == ["第1句旁白", "第2句旁白", "第3句旁白"]
    urls = [s.audio_url for s in shots]
    assert len(set(urls)) == 3 and not any("full_narration" in u for u in urls)
    assert [round(s.duration, 1) for s in shots] == [3.0, 2.0, 4.0]
    assert not (tmp_path / "full_narration.mp3").exists()
    # 直接觸發逐鏡對齊
    media = [ShotMedia(shot_no=s.shot_no, duration=s.duration, narration=s.narration, video_path=None,
                       audio_path=tmp_path / Path(s.audio_url).name) for s in shots]
    assert pipeline.per_shot_audio_independent(media, tmp_path / "full_narration.mp3") is True


async def test_shot_without_narration_is_skipped_and_stale_full_track_removed(tmp_path, monkeypatch):
    shots, calls, tts, session = _env(monkeypatch, tmp_path, [3.0, 2.0, 4.0])
    shots[1].narration = "  "
    (tmp_path / "full_narration.mp3").write_bytes(b"x" * 3000)
    with patch.object(pipeline, "get_ark", return_value=SimpleNamespace(tts=tts)), \
         patch.object(pipeline, "_record_usage_est", AsyncMock()), \
         patch.object(pipeline, "AsyncSessionLocal", session):
        await pipeline._synthesize_continuous_audio(1, voice="v", shot_rows=shots, force=True)
    assert [c[0] for c in calls] == [1, 3]
    assert shots[1].audio_url is None
    assert not (tmp_path / "full_narration.mp3").exists()


async def test_non_forced_run_keeps_existing_valid_shot_audio(tmp_path, monkeypatch):
    shots, calls, tts, session = _env(monkeypatch, tmp_path, [3.0, 2.0, 4.0])
    _mp3(tmp_path / "shot_001_tts.mp3", 3.0, 300)
    shots[0].audio_url = "/static/p1/shot_001_tts.mp3"
    with patch.object(pipeline, "get_ark", return_value=SimpleNamespace(tts=tts)), \
         patch.object(pipeline, "_record_usage_est", AsyncMock()), \
         patch.object(pipeline, "AsyncSessionLocal", session):
        await pipeline._synthesize_continuous_audio(1, voice="v", shot_rows=shots, force=False)
    assert [c[0] for c in calls] == [2, 3]


def test_independent_check_ignores_narrationless_shots_but_not_missing_audio(tmp_path):
    a = tmp_path / "a.mp3"; a.write_bytes(b"1")
    mk = lambda n, p, t: ShotMedia(shot_no=n, duration=4, narration=t, video_path=None, audio_path=p)  # noqa: E731
    assert pipeline.per_shot_audio_independent([mk(1, a, "x"), mk(2, None, "")], None) is True
    assert pipeline.per_shot_audio_independent([mk(1, a, "x"), mk(2, None, "有字")], None) is False
