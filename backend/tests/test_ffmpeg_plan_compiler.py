"""W233 COMMERCIAL-SPRINT-2: deterministic AssemblyPlan -> ffmpeg compiler + executor.

Unit tests are pure (no ffmpeg needed): determinism, fail-closed validation,
filter_complex shape, escaping, and executor error paths with fake binaries.
When a real ffmpeg binary is found, two real 1-second lavfi clips are rendered
and one real end-to-end render produces a genuine MP4 with hash evidence
(REAL_FFMPEG_RENDER=YES). No mocks stand in for the real binary.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services.ffmpeg_plan_compiler import (
    FFmpegBinaryNotFoundError,
    FFmpegMediaRefError,
    FFmpegPlanIntegrityError,
    FFmpegPlanInvalidError,
    FFmpegRenderError,
    FFmpegRenderTimeoutError,
    build_srt_from_plan,
    compile_assembly_plan_to_ffmpeg,
    make_pin_aware_ffmpeg_executor,
    render_assembly_plan_with_ffmpeg,
)
from app.services.studio_assembly import AssemblyPlan, compute_plan_digest


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _seg(seq, kind, track, ref, si, so, ts, transition="cut", tms=0, **props):
    d = so - si
    return {
        "seq": seq,
        "track_kind": kind,
        "track_index": track,
        "media_ref": ref,
        "shot_ref": "",
        "clip_ref": "",
        "source_version": "",
        "source_in_ms": si,
        "source_out_ms": so,
        "duration_ms": d,
        "timeline_start_ms": ts,
        "timeline_end_ms": ts + d,
        "transition": transition,
        "transition_duration_ms": tms,
        "label": "",
        "properties": dict(props),
    }


def _two_cut_videos():
    return [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1000),
    ]


def _plan(videos, audios=(), musics=(), subs=(), total_ms=2000):
    refs = sorted({s["media_ref"] for s in (*videos, *audios, *musics)})
    return AssemblyPlan(
        domain="studio",
        project_id=1,
        pin_id=None,
        pin_digest="0" * 64,
        cut_name="cut",
        cut_version=1,
        video_segments=tuple(videos),
        audio_segments=tuple(audios),
        music_segments=tuple(musics),
        subtitle_segments=tuple(subs),
        skipped_disabled=(),
        media_refs=tuple(refs),
        total_duration_ms=total_ms,
    )


def _media_files(tmp_path: Path) -> dict[str, Path]:
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mp4"
    a.write_bytes(b"\x00\x01")
    b.write_bytes(b"\x00\x02")
    return {"media://a.mp4": a, "media://b.mp4": b}


def _media_map(tmp_path: Path, plan: AssemblyPlan) -> dict[str, Path]:
    files = _media_files(tmp_path)
    return {ref: files[ref] for ref in plan.media_refs}


def _filter_complex(argv: list[str]) -> str:
    return argv[argv.index("-filter_complex") + 1]


def _find_ffmpeg() -> str | None:
    env = os.environ.get("FFMPEG_BIN")
    if env and Path(env).is_file():
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    for cand in (r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",):
        if Path(cand).is_file():
            return cand
    return None


FFMPEG_BIN = _find_ffmpeg()
needs_ffmpeg = pytest.mark.skipif(
    FFMPEG_BIN is None,
    reason="no ffmpeg binary found; REAL_FFMPEG_RENDER=NOT_RUN (honest skip, no mock)",
)


@pytest.fixture(scope="session")
def real_media(tmp_path_factory):
    """Two real 1-second MP4 clips (testsrc/testsrc2 + sine) rendered by ffmpeg."""
    assert FFMPEG_BIN is not None
    root = tmp_path_factory.mktemp("ffmpeg_media")
    clip_a = root / "clip_a.mp4"
    clip_b = root / "clip_b.mp4"
    voice = root / "voice.wav"
    bgm = root / "bgm.wav"
    common = ["-hide_banner", "-loglevel", "error", "-y"]
    subprocess.run(
        [
            FFMPEG_BIN,
            *common,
            "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest",
            str(clip_a),
        ],
        shell=False, capture_output=True, check=True, timeout=60,
    )
    subprocess.run(
        [
            FFMPEG_BIN,
            *common,
            "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=880:duration=1",
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest",
            str(clip_b),
        ],
        shell=False, capture_output=True, check=True, timeout=60,
    )
    subprocess.run(
        [
            FFMPEG_BIN, *common,
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(voice),
        ],
        shell=False, capture_output=True, check=True, timeout=60,
    )
    subprocess.run(
        [
            FFMPEG_BIN, *common,
            "-f", "lavfi", "-i", "sine=frequency=220:duration=2",
            "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(bgm),
        ],
        shell=False, capture_output=True, check=True, timeout=60,
    )
    for p in (clip_a, clip_b, voice, bgm):
        assert p.is_file() and p.stat().st_size > 0, f"fixture media missing: {p}"
    return {"a": clip_a, "b": clip_b, "voice": voice, "bgm": bgm, "root": root}


# ---------------------------------------------------------------------------
# pure compiler: argv shape and determinism
# ---------------------------------------------------------------------------

def test_argv_is_str_list_no_shell(tmp_path):
    plan = _plan(_two_cut_videos())
    argv = compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "out.mp4")
    assert isinstance(argv, list) and all(isinstance(x, str) for x in argv)
    assert "-filter_complex" in argv
    assert argv.count("-i") == 2
    assert argv[-1] == str(tmp_path / "out.mp4")
    assert not any("&&" in x or "> " in x for x in argv[1:-1])


def test_compile_is_deterministic(tmp_path):
    plan = _plan(_two_cut_videos())
    m = _media_map(tmp_path, plan)
    argv1 = compile_assembly_plan_to_ffmpeg(plan, m, tmp_path / "out.mp4")
    argv2 = compile_assembly_plan_to_ffmpeg(plan, m, tmp_path / "out.mp4")
    assert argv1 == argv2
    # 6-decimal second formatting everywhere (no locale drift)
    fc = _filter_complex(argv1)
    assert "trim=start=0.000000:end=1.000000" in fc
    assert "atrim" not in fc  # video-only plan has no audio chains


def test_trim_and_scale_filters_present(tmp_path):
    plan = _plan(_two_cut_videos())
    fc = _filter_complex(compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4"))
    assert "[0:v]trim=start=0.000000:end=1.000000,setpts=PTS-STARTPTS," in fc
    assert "scale=w=1920:h=1080:flags=lanczos,fps=30,setsar=1,format=yuv420p" in fc


def test_concat_joins_cut_segments(tmp_path):
    plan = _plan(_two_cut_videos())
    fc = _filter_complex(compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4"))
    assert "concat=n=2:v=1:a=0" in fc


def test_xfade_transition_and_expected_duration(tmp_path):
    videos = [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1000, transition="fade", tms=400),
    ]
    plan = _plan(videos, total_ms=2000)
    fc = _filter_complex(compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4"))
    # carve convention: offset = accumulated duration - transition
    assert "xfade=transition=fade:duration=0.400000:offset=0.600000" in fc


def test_unknown_transition_fails_closed(tmp_path):
    videos = _two_cut_videos()
    videos[1]["transition"] = "hollywood-flash"
    plan = _plan(videos)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4")


def test_cut_with_nonzero_duration_fails_closed(tmp_path):
    videos = _two_cut_videos()
    videos[1]["transition_duration_ms"] = 400
    plan = _plan(videos)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4")


def test_segment_numeric_validation(tmp_path):
    bad = _two_cut_videos()
    bad[0]["duration_ms"] = 999  # inconsistent with source range
    plan = _plan(bad)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4")

    reversed_range = _two_cut_videos()
    reversed_range[0]["source_out_ms"] = 500
    plan2 = _plan(reversed_range)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(plan2, _media_map(tmp_path, plan2), tmp_path / "o.mp4")


def test_timeline_gap_fails_closed(tmp_path):
    videos = [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
        _seg(2, "video", 1, "media://b.mp4", 0, 1000, 1500),  # 500ms hole
    ]
    plan = _plan(videos, total_ms=2500)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4")


def test_multi_video_track_fails_closed(tmp_path):
    videos = [
        _seg(1, "video", 1, "media://a.mp4", 0, 1000, 0),
        _seg(2, "video", 2, "media://b.mp4", 0, 1000, 0),
    ]
    plan = _plan(videos)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4")


def test_missing_media_ref_and_missing_file(tmp_path):
    plan = _plan(_two_cut_videos())
    with pytest.raises(FFmpegMediaRefError):
        compile_assembly_plan_to_ffmpeg(plan, {"media://a.mp4": tmp_path / "a.mp4"}, tmp_path / "o.mp4")
    with pytest.raises(FFmpegMediaRefError):
        compile_assembly_plan_to_ffmpeg(
            plan, {"media://a.mp4": tmp_path / "nope.mp4", "media://b.mp4": tmp_path / "b.mp4"},
            tmp_path / "o.mp4",
        )


def test_control_char_path_fails_closed(tmp_path):
    plan = _plan(_two_cut_videos())
    m = _media_map(tmp_path, plan)
    m["media://a.mp4"] = f"{tmp_path / 'a.mp4'}\nDEL"
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(plan, m, tmp_path / "o.mp4")
    plan2 = _plan([_seg(1, "video", 1, "bad\x00ref", 0, 1000, 0)])
    with pytest.raises((FFmpegPlanInvalidError, FFmpegMediaRefError)):
        compile_assembly_plan_to_ffmpeg(plan2, {"bad\x00ref": tmp_path / "a.mp4"}, tmp_path / "o.mp4")


def test_output_path_validation(tmp_path):
    plan = _plan(_two_cut_videos())
    m = _media_map(tmp_path, plan)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(plan, m, tmp_path / "out.mkv")
    (tmp_path / "taken.mp4").write_bytes(b"x")
    with pytest.raises(FFmpegMediaRefError):
        compile_assembly_plan_to_ffmpeg(plan, m, tmp_path / "taken.mp4")
    with pytest.raises(FFmpegMediaRefError):
        compile_assembly_plan_to_ffmpeg(plan, m, tmp_path / "missing_dir" / "out.mp4")


def test_tampered_digest_fails_closed(tmp_path):
    plan = _plan(_two_cut_videos())
    import dataclasses

    fake = dataclasses.replace(plan)
    object.__setattr__(fake, "digest", "f" * 64)
    with pytest.raises(FFmpegPlanIntegrityError):
        compile_assembly_plan_to_ffmpeg(fake, _media_map(tmp_path, plan), tmp_path / "o.mp4")
    # the untouched plan still compiles
    compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4")


def test_audio_and_music_mixdown(tmp_path):
    videos = _two_cut_videos()
    audios = [_seg(3, "audio", 1, "media://a.mp4", 0, 2000, 0, volume=0.9)]
    musics = [_seg(4, "music", 1, "media://b.mp4", 0, 2000, 0, volume=0.18)]
    plan = _plan(videos, audios=audios, musics=musics)
    fc = _filter_complex(compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4"))
    assert "atrim=start=0.000000:end=2.000000,asetpts=PTS-STARTPTS" in fc
    assert "volume=0.900000" in fc
    assert "volume=0.180000" in fc
    assert "amix=inputs=2:duration=longest:normalize=0[aout]" in fc
    assert "-c:a" in compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4")


def test_music_default_volume_and_ducking(tmp_path):
    videos = _two_cut_videos()
    audios = [_seg(3, "audio", 1, "media://a.mp4", 0, 2000, 0)]
    musics = [_seg(4, "music", 1, "media://b.mp4", 0, 2000, 0, ducking=True)]
    plan = _plan(videos, audios=audios, musics=musics)
    fc = _filter_complex(compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4"))
    assert "volume=0.220000" in fc  # KNIFE-14 built-in adapter default
    assert "sidechaincompress=" in fc

    # ducking without a voice track is not representable
    bad = _plan(videos, musics=musics)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(bad, _media_map(tmp_path, bad), tmp_path / "o.mp4")


def test_subtitle_requires_path_and_burns_or_sidecars(tmp_path):
    videos = _two_cut_videos()
    subs = [_seg(5, "subtitle", 1, "", 0, 2000, 0, text="回家一下\n第二行")]
    plan = _plan(videos, subs=subs)
    with pytest.raises(FFmpegPlanInvalidError):
        compile_assembly_plan_to_ffmpeg(plan, _media_map(tmp_path, plan), tmp_path / "o.mp4")

    srt = tmp_path / "subs.srt"
    srt.write_text(build_srt_from_plan(plan), encoding="utf-8")
    argv = compile_assembly_plan_to_ffmpeg(
        plan, _media_map(tmp_path, plan), tmp_path / "o.mp4", burn_subtitles=True, subtitle_path=srt
    )
    fc = _filter_complex(argv)
    assert "subtitles=" in fc and "subs.srt" in fc.replace("\\", "/")
    # newline stays allowed in subtitle text; NUL does not
    with pytest.raises(FFmpegPlanInvalidError):
        bad = _plan(_two_cut_videos(), subs=[_seg(5, "subtitle", 1, "", 0, 2000, 0, text="bad\x00text")])
        build_srt_from_plan(bad)


def test_srt_generation_deterministic():
    videos = _two_cut_videos()
    subs = [
        _seg(5, "subtitle", 1, "", 0, 1000, 0, text="第一句"),
        _seg(6, "subtitle", 1, "", 0, 1000, 1000, text="第二句"),
    ]
    plan = _plan(videos, subs=subs, total_ms=2000)
    srt1 = build_srt_from_plan(plan)
    srt2 = build_srt_from_plan(plan)
    assert srt1 == srt2
    assert "1\n00:00:00,000 --> 00:00:01,000\n第一句" in srt1
    assert "2\n00:00:01,000 --> 00:00:02,000\n第二句" in srt1


# ---------------------------------------------------------------------------
# executor error paths (fake binaries; no real ffmpeg needed)
# ---------------------------------------------------------------------------

def test_executor_missing_binary_fails_closed(tmp_path):
    plan = _plan(_two_cut_videos())
    with pytest.raises(FFmpegBinaryNotFoundError):
        render_assembly_plan_with_ffmpeg(
            plan, _media_map(tmp_path, plan), tmp_path / "o.mp4",
            ffmpeg_binary=str(tmp_path / "no-such-ffmpeg.exe"),
        )


def test_executor_nonzero_exit_removes_output(tmp_path):
    plan = _plan(_two_cut_videos())
    m = _media_map(tmp_path, plan)
    fake = tmp_path / "fake_ffmpeg.cmd"
    fake.write_text("@echo off\r\nexit /b 3\r\n", encoding="ascii")
    out = tmp_path / "o.mp4"
    with pytest.raises(FFmpegRenderError) as excinfo:
        render_assembly_plan_with_ffmpeg(plan, m, out, ffmpeg_binary=str(fake))
    assert "3" in str(excinfo.value)
    assert not out.exists()


def test_executor_timeout_removes_partial_output(tmp_path):
    plan = _plan(_two_cut_videos())
    m = _media_map(tmp_path, plan)
    fake = tmp_path / "slow_ffmpeg.cmd"
    fake.write_text("@echo off\r\nping -n 3 127.0.0.1 >nul\r\nexit /b 0\r\n", encoding="ascii")
    out = tmp_path / "o.mp4"
    with pytest.raises(FFmpegRenderTimeoutError):
        render_assembly_plan_with_ffmpeg(plan, m, out, ffmpeg_binary=str(fake), timeout_sec=0.5)
    assert not out.exists()


def test_pin_aware_executor_factory_signature(tmp_path):
    plan = _plan(_two_cut_videos())
    execute = make_pin_aware_ffmpeg_executor(
        _media_map(tmp_path, plan), tmp_path / "o.mp4",
        ffmpeg_binary=str(tmp_path / "no-such-ffmpeg.exe"),
    )
    assert callable(execute)
    with pytest.raises(FFmpegBinaryNotFoundError):
        execute(plan)


# ---------------------------------------------------------------------------
# real renders (REAL_FFMPEG_RENDER=YES when a binary exists)
# ---------------------------------------------------------------------------

@needs_ffmpeg
def test_real_render_end_to_end_mp4(real_media, tmp_path):
    videos = [
        _seg(1, "video", 1, "media://clip_a", 0, 1000, 0),
        _seg(2, "video", 1, "media://clip_b", 0, 1000, 1000, transition="fade", tms=300),
    ]
    audios = [_seg(3, "audio", 1, "media://voice", 0, 1700, 0, volume=1.0)]
    musics = [_seg(4, "music", 1, "media://bgm", 0, 1700, 0, volume=0.25)]
    subs = [_seg(5, "subtitle", 1, "", 0, 1700, 0, text="真實渲染測試")]
    plan = _plan(videos, audios=audios, musics=musics, subs=subs, total_ms=1700)
    media_map = {
        "media://clip_a": real_media["a"],
        "media://clip_b": real_media["b"],
        "media://voice": real_media["voice"],
        "media://bgm": real_media["bgm"],
    }
    out = tmp_path / "real_render.mp4"
    evidence = render_assembly_plan_with_ffmpeg(
        plan, media_map, out,
        ffmpeg_binary=FFMPEG_BIN,
        target_width=320, target_height=240, target_fps=30,
        burn_subtitles=False,  # SRT stays a sidecar; burn covered in the next test
    )
    assert evidence.real_ffmpeg_render is True
    assert evidence.exit_code == 0
    assert out.is_file()
    assert evidence.size_bytes == out.stat().st_size > 0
    assert evidence.sha256 == hashlib.sha256(out.read_bytes()).hexdigest()
    assert evidence.expected_duration_ms == 1700
    assert evidence.planned_total_duration_ms == 1700
    assert evidence.subtitle_sidecar_path is not None and Path(evidence.subtitle_sidecar_path).is_file()
    # genuine MP4: ftyp box near the start
    head = out.read_bytes()[:64]
    assert b"ftyp" in head
    # optional honest duration cross-check via ffprobe when available
    ffprobe = Path(FFMPEG_BIN).with_name("ffprobe.exe")
    if ffprobe.is_file():
        proc = subprocess.run(
            [str(ffprobe), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(out)],
            shell=False, capture_output=True, timeout=30,
        )
        if proc.returncode == 0:
            duration = float(proc.stdout.decode().strip())
            assert 1.2 <= duration <= 1.8


@needs_ffmpeg
def test_real_render_burn_subtitles(real_media, tmp_path):
    videos = [
        _seg(1, "video", 1, "media://clip_a", 0, 1000, 0),
        _seg(2, "video", 1, "media://clip_b", 0, 1000, 1000),
    ]
    subs = [_seg(3, "subtitle", 1, "", 0, 2000, 0, text="燒錄字幕")]
    plan = _plan(videos, subs=subs, total_ms=2000)
    media_map = {"media://clip_a": real_media["a"], "media://clip_b": real_media["b"]}
    out = tmp_path / "burned.mp4"
    evidence = render_assembly_plan_with_ffmpeg(
        plan, media_map, out,
        ffmpeg_binary=FFMPEG_BIN,
        target_width=320, target_height=240, target_fps=30,
        burn_subtitles=True,
    )
    assert evidence.exit_code == 0 and evidence.size_bytes > 0
    assert evidence.subtitle_sidecar_path is not None
    srt_path = Path(evidence.subtitle_sidecar_path)
    assert srt_path.is_file()
    srt_text = srt_path.read_text(encoding="utf-8")
    assert "燒錄字幕" in srt_text
    fc = _filter_complex(list(evidence.argv))
    assert "subtitles=filename='" in fc


@needs_ffmpeg
def test_real_render_fail_closed_on_missing_file(real_media, tmp_path):
    plan = _plan(_two_cut_videos())
    media_map = {"media://a.mp4": real_media["a"], "media://b.mp4": real_media["b"]}
    media_map["media://b.mp4"] = real_media["root"] / "ghost.mp4"
    with pytest.raises(FFmpegMediaRefError):
        render_assembly_plan_with_ffmpeg(
            plan, media_map, tmp_path / "o.mp4", ffmpeg_binary=FFMPEG_BIN,
            target_width=320, target_height=240,
        )
