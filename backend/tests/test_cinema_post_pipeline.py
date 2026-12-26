"""Unit tests for cinema_post_pipeline (SeedVR2 upscale, cinema presets/LUT, ASS subtitles)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.cinema_post_pipeline import (
    COLOR_PRESETS,
    AssStyleConfig,
    CinemaPostError,
    CinemaPostPipeline,
    DeliverySpec,
    SeedVR2UpscaleStage,
    SubtitleCue,
    UpscalePlan,
    build_cinema_post_argv,
    escape_ass_text,
    render_ass_subtitles,
    resolve_upscale_model,
    write_ass_subtitles,
)


def _make_models_index(tmp_path: Path, *, create_weights: bool = True) -> Path:
    weights_rel = "upscale/seedvr2_ema_3b_fp8_e4m3fn.safetensors"
    if create_weights:
        w = tmp_path / weights_rel
        w.parent.mkdir(parents=True, exist_ok=True)
        w.write_bytes(b"fake-seedvr2-weights")
    idx = tmp_path / "models_index.json"
    idx.write_text(
        json.dumps(
            {
                "collected": [
                    {
                        "relative_path": weights_rel,
                        "sha256": "a" * 64,
                        "category": "upscale",
                        "capability": ["upscale"],
                        "family": "seedvr2",
                        "precision": "fp8_e4m3fn",
                        "slot_id": "upscale-seedvr2",
                    },
                    {
                        "relative_path": "upscale/ema_model.safetensors",
                        "sha256": "b" * 64,
                        "category": "upscale",
                        "capability": ["upscale"],
                        "family": "vosr2",
                        "precision": "unspecified",
                        "slot_id": "upscale-vosr2",
                    },
                ]
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return idx


# ---------------------------------------------------------------------------
# 1. SeedVR2 model resolution & upscale stage (fail-closed)
# ---------------------------------------------------------------------------

def test_resolve_seedvr2_model_from_index(tmp_path: Path):
    idx = _make_models_index(tmp_path, create_weights=True)
    spec = resolve_upscale_model(idx)
    assert spec.slot_id == "upscale-seedvr2"
    assert spec.family == "seedvr2"
    assert spec.precision == "fp8_e4m3fn"
    assert spec.resolved_path.is_file()


def test_resolve_upscale_model_fails_closed_when_weights_missing(tmp_path: Path):
    idx = _make_models_index(tmp_path, create_weights=False)
    with pytest.raises(CinemaPostError) as exc:
        resolve_upscale_model(idx, verify_file_exists=True)
    assert exc.value.code == "UPSCALE_MODEL_FILE_MISSING"


def test_resolve_upscale_model_fails_closed_on_missing_index_or_unknown_slot(tmp_path: Path):
    with pytest.raises(CinemaPostError) as exc1:
        resolve_upscale_model(tmp_path / "missing.json")
    assert exc1.value.code == "MODEL_INDEX_NOT_FOUND"

    idx = _make_models_index(tmp_path, create_weights=True)
    with pytest.raises(CinemaPostError) as exc2:
        resolve_upscale_model(idx, slot_id="upscale-nonexistent")
    assert exc2.value.code == "UPSCALE_MODEL_NOT_FOUND"


def test_seedvr2_stage_requires_runner_no_silent_downgrade(tmp_path: Path):
    idx = _make_models_index(tmp_path)
    src = tmp_path / "h3_480p.mp4"
    src.write_bytes(b"mp4-480p")
    stage = SeedVR2UpscaleStage(idx, runner=None)
    with pytest.raises(CinemaPostError) as exc:
        stage.run(src, tmp_path / "out_1080p.mp4", source_width=832, source_height=480)
    assert exc.value.code == "UPSCALER_RUNNER_UNCONFIGURED"


def test_seedvr2_stage_executes_mock_runner_and_validates_output(tmp_path: Path):
    idx = _make_models_index(tmp_path)
    src = tmp_path / "h3_720p.mp4"
    src.write_bytes(b"mp4-720p")
    captured: list[UpscalePlan] = []

    def fake_runner(plan: UpscalePlan) -> Path:
        captured.append(plan)
        plan.output_path.write_bytes(b"upscaled-1080p-bytes")
        return plan.output_path

    stage = SeedVR2UpscaleStage(idx, runner=fake_runner)
    out = stage.run(src, tmp_path / "out_1080p.mp4", source_width=1280, source_height=720)
    assert out.is_file()
    assert len(captured) == 1
    assert captured[0].target_width == 1920
    assert captured[0].target_height == 1080
    assert captured[0].model is not None and captured[0].model.slot_id == "upscale-seedvr2"


def test_seedvr2_stage_fails_closed_when_runner_produces_empty_or_raises(tmp_path: Path):
    idx = _make_models_index(tmp_path)
    src = tmp_path / "in.mp4"
    src.write_bytes(b"data")

    empty_stage = SeedVR2UpscaleStage(
        idx,
        runner=lambda p: (p.output_path.write_bytes(b""), p.output_path)[1],
    )
    with pytest.raises(CinemaPostError) as exc1:
        empty_stage.run(src, tmp_path / "empty.mp4", source_width=832, source_height=480)
    assert exc1.value.code == "UPSCALER_EXECUTION_FAILED"

    def boom(_plan: UpscalePlan) -> Path:
        raise RuntimeError("cuda oom")

    boom_stage = SeedVR2UpscaleStage(idx, runner=boom)
    with pytest.raises(CinemaPostError) as exc2:
        boom_stage.run(src, tmp_path / "boom.mp4", source_width=832, source_height=480)
    assert exc2.value.code == "UPSCALER_EXECUTION_FAILED"


def test_seedvr2_stage_rejects_downscale_or_odd_resolution(tmp_path: Path):
    idx = _make_models_index(tmp_path)
    src = tmp_path / "in.mp4"
    src.write_bytes(b"data")
    stage = SeedVR2UpscaleStage(idx, runner=lambda p: p.output_path)

    with pytest.raises(CinemaPostError) as exc1:
        stage.build_plan(src, tmp_path / "o.mp4", source_width=831, source_height=480)
    assert exc1.value.code == "INVALID_RESOLUTION"

    with pytest.raises(CinemaPostError) as exc2:
        stage.build_plan(src, tmp_path / "o.mp4", source_width=2560, source_height=1440, target_width=1920, target_height=1080)
    assert exc2.value.code == "INVALID_UPSCALE_TARGET"


# ---------------------------------------------------------------------------
# 2. DeliverySpec & cinema color/grain/LUT FFmpeg argv compilation
# ---------------------------------------------------------------------------

def test_delivery_spec_enforces_1080p_8mbps_24fps():
    ok = DeliverySpec()
    assert (ok.width, ok.height, ok.fps, ok.video_bitrate_kbps) == (1920, 1080, 24, 8500)

    with pytest.raises(CinemaPostError) as exc_br:
        DeliverySpec(video_bitrate_kbps=4000)
    assert exc_br.value.code == "OUTPUT_SPEC_VIOLATION"

    with pytest.raises(CinemaPostError) as exc_res:
        DeliverySpec(width=1280, height=720)
    assert exc_res.value.code == "OUTPUT_SPEC_VIOLATION"

    with pytest.raises(CinemaPostError) as exc_fps:
        DeliverySpec(fps=30)
    assert exc_fps.value.code == "OUTPUT_SPEC_VIOLATION"


def test_build_cinema_post_argv_with_preset_lut_and_ass(tmp_path: Path):
    in_vid = tmp_path / "up.mp4"
    in_vid.write_bytes(b"video")
    lut = tmp_path / "film.cube"
    lut.write_text("LUT_3D_SIZE 2\n", encoding="utf-8")
    ass = write_ass_subtitles([SubtitleCue(1000, 3500, "凌晨三點的遺失物")], tmp_path / "sub.ass")
    out_vid = tmp_path / "final.mp4"

    argv = build_cinema_post_argv(
        in_vid,
        out_vid,
        preset_name="realistic_cinema",
        lut_cube_path=lut,
        ass_subtitle_path=ass,
    )
    assert argv[0] == "ffmpeg"
    assert "-b:v" in argv and argv[argv.index("-b:v") + 1] == "8500k"
    assert "-r" in argv and argv[argv.index("-r") + 1] == "24"
    vf = argv[argv.index("-vf") + 1]
    assert "scale=1920:1080" in vf
    assert "lut3d=file='" in vf
    assert "colorbalance=" in vf
    assert "noise=alls=5:allf=t+u" in vf
    assert "ass=filename='" in vf
    assert vf.endswith("format=yuv420p")


def test_build_cinema_post_argv_rejects_unknown_preset_and_bad_lut(tmp_path: Path):
    in_vid = tmp_path / "up.mp4"
    in_vid.write_bytes(b"video")

    with pytest.raises(CinemaPostError) as exc1:
        build_cinema_post_argv(in_vid, tmp_path / "out.mp4", preset_name="cyberpunk_fake")
    assert exc1.value.code == "UNKNOWN_COLOR_PRESET"

    with pytest.raises(CinemaPostError) as exc2:
        build_cinema_post_argv(in_vid, tmp_path / "out.mp4", lut_cube_path=tmp_path / "missing.cube")
    assert exc2.value.code == "LUT_FILE_INVALID"

    assert set(COLOR_PRESETS) >= {"realistic_cinema", "rain_night_noir", "warm_drama", "neutral_clean"}


# ---------------------------------------------------------------------------
# 3. ASS cinema subtitle generator (UTF-8, escaping, shadow & translucent box)
# ---------------------------------------------------------------------------

def test_escape_ass_text_blocks_override_injection_and_converts_newlines():
    raw = r"林曉晴：{\fs99}別怕\N回來" + "\r\n第二行"
    escaped = escape_ass_text(raw)
    assert "{" not in escaped and "}" not in escaped
    assert "＼N" in escaped
    assert escaped.endswith(r"\N第二行")


def test_render_ass_subtitles_shadow_and_translucent_box_modes():
    cues = [
        SubtitleCue(1800, 7500, "這支錶停在三點整……是哪位客人遺失的？", speaker="林曉晴"),
        SubtitleCue(14200, 19800, "請問，櫃檯上那支舊手錶還在嗎？", speaker="陳默"),
    ]
    ass_shadow = render_ass_subtitles(cues, style=AssStyleConfig(font_name="Noto Sans CJK TC", box_mode="shadow"))
    assert "PlayResX: 1920" in ass_shadow
    assert "Noto Sans CJK TC" in ass_shadow
    assert ",1,2.0,1.6,2,64,64,56,1" in ass_shadow  # BorderStyle=1, Shadow=1.6
    assert "Dialogue: 0,0:00:01.80,0:00:07.50,Default,林曉晴,0,0,0,,這支錶停在三點整" in ass_shadow

    ass_box = render_ass_subtitles(cues, style=AssStyleConfig(box_mode="translucent_box"))
    assert "&H80000000" in ass_box
    assert ",3,6.0,0.0,2,64,64,56,1" in ass_box  # BorderStyle=3 translucent box


def test_ass_subtitle_validation_fails_closed():
    with pytest.raises(CinemaPostError) as exc_empty:
        render_ass_subtitles([])
    assert exc_empty.value.code == "SUBTITLE_EMPTY"

    with pytest.raises(CinemaPostError) as exc_time:
        SubtitleCue(5000, 4000, "倒流時間")
    assert exc_time.value.code == "INVALID_SUBTITLE_CUE"

    with pytest.raises(CinemaPostError) as exc_style:
        AssStyleConfig(box_mode="glow_unknown")
    assert exc_style.value.code == "INVALID_ASS_STYLE"


# ---------------------------------------------------------------------------
# 4. End-to-end CinemaPostPipeline orchestration (CPU mock)
# ---------------------------------------------------------------------------

def test_cinema_post_pipeline_end_to_end_with_mocks(tmp_path: Path):
    idx = _make_models_index(tmp_path)
    src = tmp_path / "raw_480p.mp4"
    src.write_bytes(b"h3-480p")
    final_mp4 = tmp_path / "delivery_1080p.mp4"
    work_dir = tmp_path / "work"

    def mock_upscaler(plan: UpscalePlan) -> Path:
        plan.output_path.write_bytes(b"seedvr2-1080p-stream")
        return plan.output_path

    seen_argv: list[list[str]] = []

    def mock_ffmpeg(argv: list[str]) -> None:
        seen_argv.append(argv)
        Path(argv[-1]).write_bytes(b"final-cinema-mp4")

    pipeline = CinemaPostPipeline(
        SeedVR2UpscaleStage(idx, runner=mock_upscaler),
        ffmpeg_runner=mock_ffmpeg,
    )
    res = pipeline.run(
        src,
        final_mp4,
        source_width=832,
        source_height=480,
        work_dir=work_dir,
        preset_name="rain_night_noir",
        cues=[SubtitleCue(1000, 4000, "別再熬夜了，妹。——哥")],
        ass_style=AssStyleConfig(box_mode="translucent_box"),
    )
    assert res.output_path == final_mp4 and final_mp4.is_file()
    assert res.upscale_model_slot == "upscale-seedvr2"
    assert res.ass_path is not None and res.ass_path.is_file()
    assert "別再熬夜了，妹。——哥" in res.ass_path.read_text(encoding="utf-8")
    assert len(seen_argv) == 1
    assert res.delivery_spec.video_bitrate_kbps >= 8000


def test_cinema_post_pipeline_fails_closed_if_ffmpeg_runner_missing(tmp_path: Path):
    idx = _make_models_index(tmp_path)
    src = tmp_path / "raw.mp4"
    src.write_bytes(b"h3")
    stage = SeedVR2UpscaleStage(idx, runner=lambda p: (p.output_path.write_bytes(b"ok"), p.output_path)[1])
    pipeline = CinemaPostPipeline(stage, ffmpeg_runner=None)
    with pytest.raises(CinemaPostError) as exc:
        pipeline.run(src, tmp_path / "out.mp4", source_width=832, source_height=480, work_dir=tmp_path / "w")
    assert exc.value.code == "FFMPEG_RUNNER_UNCONFIGURED"


# ---------------------------------------------------------------------------
# 5. R2 security regressions (Opus P2-1 filter injection & P2-2 path escape)
# ---------------------------------------------------------------------------

def test_ffmpeg_filter_path_rejects_single_quote_and_semicolon_injection(tmp_path: Path):
    in_vid = tmp_path / "up.mp4"
    in_vid.write_bytes(b"video")

    evil_lut = tmp_path / "bad'lut.cube"
    evil_lut.write_text("LUT_3D_SIZE 2\n", encoding="utf-8")
    with pytest.raises(CinemaPostError) as exc_lut:
        build_cinema_post_argv(in_vid, tmp_path / "out.mp4", lut_cube_path=evil_lut)
    assert exc_lut.value.code == "INVALID_FILTER_PATH"

    evil_ass = write_ass_subtitles([SubtitleCue(0, 1000, "test")], tmp_path / "bad;sub.ass")
    with pytest.raises(CinemaPostError) as exc_ass:
        build_cinema_post_argv(in_vid, tmp_path / "out.mp4", ass_subtitle_path=evil_ass)
    assert exc_ass.value.code == "INVALID_FILTER_PATH"


def test_resolve_upscale_model_blocks_absolute_and_traversal_paths(tmp_path: Path):
    outside = tmp_path.parent / "outside_seedvr2.safetensors"
    outside.write_bytes(b"outside")
    try:
        for bad_rel in (str(outside), "C:/Windows/win.ini", "../outside_seedvr2.safetensors"):
            idx = tmp_path / "bad_index.json"
            idx.write_text(
                json.dumps(
                    {
                        "collected": [
                            {
                                "relative_path": bad_rel,
                                "sha256": "a" * 64,
                                "category": "upscale",
                                "capability": ["upscale"],
                                "family": "seedvr2",
                                "precision": "fp8_e4m3fn",
                                "slot_id": "upscale-seedvr2",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with pytest.raises(CinemaPostError) as exc:
                resolve_upscale_model(idx, verify_file_exists=False)
            assert exc.value.code == "UPSCALE_MODEL_PATH_FORBIDDEN"
    finally:
        outside.unlink(missing_ok=True)

