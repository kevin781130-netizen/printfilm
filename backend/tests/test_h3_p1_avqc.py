"""Unit tests for H3-P1-AVQC: lipsync_stage, audio_gen_stages, aesthetic_qc_gate."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.aesthetic_qc_gate import evaluate_aesthetic_qc
from app.services.audio_gen_stages import (
    AudioGenError,
    BgmRequest,
    BgmStage,
    FoleyCue,
    FoleyStage,
    build_audio_post_mix_plan,
    resolve_audio_model,
)
from app.services.lipsync_stage import (
    LipsyncJob,
    LipsyncStage,
    LipsyncStageError,
    build_lipsync_jobs_from_schedule,
    resolve_lipsync_model,
)


def _make_av_index(tmp_path: Path, *, include_musetalk: bool = True, include_latentsync: bool = True, create_files: bool = True) -> Path:
    entries = []
    if include_musetalk:
        rel = "lipsync/musetalk_v15.safetensors"
        if create_files:
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"musetalk")
        entries.append({"slot_id": "lip-musetalk", "family": "musetalk", "capability": ["lip"], "relative_path": rel, "sha256": "a" * 64})
    if include_latentsync:
        rel = "lipsync/latentsync_unet.pt"
        if create_files:
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"latentsync")
        entries.append({"slot_id": "lip-latentsync", "family": "latentsync", "capability": ["lip"], "relative_path": rel, "sha256": "b" * 64})
    for slot, fam, cap, rel in [
        ("music-acestep", "ace_step", "music", "music/ace_step_v1.safetensors"),
        ("foley-mmaudio", "mmaudio", "foley", "foley/mmaudio_large.safetensors"),
    ]:
        if create_files:
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"weights")
        entries.append({"slot_id": slot, "family": fam, "capability": [cap], "relative_path": rel, "sha256": "c" * 64})

    tmp_path.mkdir(parents=True, exist_ok=True)
    idx = tmp_path / "models_index.json"
    idx.write_text(json.dumps({"collected": entries}, indent=2), encoding="utf-8")
    return idx


def _good_qc_report() -> dict:
    shots = [
        {
            "shot_id": f"S{i:02d}",
            "duration_sec": 3.0,
            "render": "fl2va",
            "vlm_aesthetic_score": 8.2,
            "hand_yolo_anomalies": 0,
            "has_character": True,
            "face_similarity": 0.78,
            "has_dialogue": i % 2 == 0,
            "lipsync_error_ms": 35.0 if i % 2 == 0 else None,
        }
        for i in range(1, 11)
    ]
    return {
        "shots": shots,
        "audio": {"tts_engine": "indextts2", "voice_naturalness": 4.4, "loudness_lufs": -14.2},
        "delivery": {"width": 1920, "height": 1080, "fps": 24, "bitrate_kbps": 9000},
    }


# ---------------------------------------------------------------------------
# 1. LipsyncStage (MuseTalk primary, LatentSync fallback, mouth_only, path guard)
# ---------------------------------------------------------------------------

def test_resolve_lipsync_prefers_musetalk_and_falls_back_to_latentsync(tmp_path: Path):
    idx_both = _make_av_index(tmp_path, include_musetalk=True, include_latentsync=True)
    assert resolve_lipsync_model(idx_both).family == "musetalk"

    idx_fb = _make_av_index(tmp_path / "fb", include_musetalk=False, include_latentsync=True)
    assert resolve_lipsync_model(idx_fb).family == "latentsync"


def test_resolve_lipsync_blocks_missing_weights_and_path_escape(tmp_path: Path):
    idx_missing = _make_av_index(tmp_path / "m", create_files=False)
    with pytest.raises(LipsyncStageError) as exc1:
        resolve_lipsync_model(idx_missing)
    assert exc1.value.code == "LIPSYNC_MODEL_FILE_MISSING"

    for bad_rel in ("../escape.pt", "C:/Windows/win.ini"):
        bad_idx = tmp_path / "bad_lip.json"
        bad_idx.write_text(json.dumps({"collected": [
            {"slot_id": "lip-musetalk", "family": "musetalk", "capability": ["lip"], "relative_path": bad_rel, "sha256": "a" * 64}
        ]}), encoding="utf-8")
        with pytest.raises(LipsyncStageError) as exc2:
            resolve_lipsync_model(bad_idx, verify_file_exists=False)
        assert exc2.value.code == "MODEL_PATH_FORBIDDEN"


def test_lipsync_job_forbids_full_face_redraw(tmp_path: Path):
    idx = _make_av_index(tmp_path)
    model = resolve_lipsync_model(idx)
    vid = tmp_path / "s01.mp4"
    vid.write_bytes(b"mp4")
    with pytest.raises(LipsyncStageError) as exc:
        LipsyncJob("S01", "lin", 0.0, 2000.0, "trk1", vid, tmp_path / "out.mp4", model, region_mode="full_face")
    assert exc.value.code == "FULL_FACE_REDRAW_FORBIDDEN"


def test_lipsync_stage_runs_schedule_with_mock_runner_and_rejects_empty_output(tmp_path: Path):
    idx = _make_av_index(tmp_path)
    vid = tmp_path / "s01.mp4"
    vid.write_bytes(b"raw-video")
    schedule = {"intervals": [{"shot_id": "S01", "speaker_id": "lin", "start_ms": 500, "end_ms": 2500, "audio_track_id": "trk_lin"}]}

    seen: list[LipsyncJob] = []

    def ok_runner(job: LipsyncJob) -> Path:
        seen.append(job)
        job.output_path.write_bytes(b"lipsynced-mouth-only")
        return job.output_path

    stage = LipsyncStage(idx, runner=ok_runner)
    outs = stage.run_schedule(schedule, video_path_map={"S01": vid}, output_dir=tmp_path / "out")
    assert len(outs) == 1 and outs[0].is_file()
    assert seen[0].region_mode == "mouth_only" and seen[0].model.family == "musetalk"

    empty_stage = LipsyncStage(idx, runner=lambda j: (j.output_path.write_bytes(b""), j.output_path)[1])
    with pytest.raises(LipsyncStageError) as exc_empty:
        empty_stage.run_schedule(schedule, video_path_map={"S01": vid}, output_dir=tmp_path / "out2")
    assert exc_empty.value.code == "LIPSYNC_EXECUTION_FAILED"


def test_lipsync_stage_unconfigured_runner_fails_closed(tmp_path: Path):
    idx = _make_av_index(tmp_path)
    vid = tmp_path / "s01.mp4"
    vid.write_bytes(b"v")
    stage = LipsyncStage(idx, runner=None)
    with pytest.raises(LipsyncStageError) as exc:
        stage.run_schedule(
            {"intervals": [{"shot_id": "S01", "speaker_id": "lin", "start_ms": 0, "end_ms": 1000, "audio_track_id": "t1"}]},
            video_path_map={"S01": vid},
            output_dir=tmp_path / "out",
        )
    assert exc.value.code == "LIPSYNC_RUNNER_UNCONFIGURED"


# ---------------------------------------------------------------------------
# 2. AudioGenStages (ACE-Step BGM + MMAudio Foley + audio_post_engine mix plan)
# ---------------------------------------------------------------------------

def test_audio_model_resolution_and_path_escape_guard(tmp_path: Path):
    idx = _make_av_index(tmp_path)
    assert resolve_audio_model(idx, capability="music", preferred_family="ace_step").slot_id == "music-acestep"
    assert resolve_audio_model(idx, capability="foley", preferred_family="mmaudio").slot_id == "foley-mmaudio"

    bad_idx = tmp_path / "bad_audio.json"
    bad_idx.write_text(json.dumps({"collected": [
        {"slot_id": "music-bad", "family": "ace_step", "capability": ["music"], "relative_path": "C:/Windows/win.ini", "sha256": "a" * 64}
    ]}), encoding="utf-8")
    with pytest.raises(AudioGenError) as exc:
        resolve_audio_model(bad_idx, capability="music", verify_file_exists=False)
    assert exc.value.code == "MODEL_PATH_FORBIDDEN"


def test_bgm_and_foley_stages_produce_audio_post_engine_compatible_mix(tmp_path: Path):
    idx = _make_av_index(tmp_path)
    bgm_stage = BgmStage(idx, runner=lambda req, _m: (req.output_path.write_bytes(b"wav-bgm"), req.output_path)[1])
    foley_stage = FoleyStage(idx, runner=lambda cue, _m: (cue.output_path.write_bytes(b"wav-sfx"), cue.output_path)[1])

    bgm_asset = bgm_stage.generate(BgmRequest("bgm_rain_noir", "moody piano rain night", 120.0, tmp_path / "bgm.wav", bpm=84.0))
    sfx_assets = foley_stage.generate_batch([
        FoleyCue("S02", 10.0, 2.5, "sliding glass door chime and rain", tmp_path / "s02_sfx.wav"),
        FoleyCue("S07", 76.0, 4.0, "heavy truck passing splash thunder", tmp_path / "s07_sfx.wav"),
    ])

    plan = build_audio_post_mix_plan(
        bgm_assets=[bgm_asset],
        foley_assets=sfx_assets,
        dialogue_intervals=[(2.0, 7.0), (23.0, 34.0)],
    )
    assert plan["target_lufs"] == -14.0
    kinds = [t.kind for t in plan["tracks"]]
    assert kinds == ["dialogue", "music", "sfx", "sfx"]
    music_track = plan["tracks"][1]
    assert len(music_track.automation) > 0  # auto-ducking applied by audio_post_engine


def test_audio_gen_stages_fail_closed_on_missing_weights_or_runner(tmp_path: Path):
    idx_missing = _make_av_index(tmp_path / "no_w", create_files=False)
    with pytest.raises(AudioGenError) as exc1:
        BgmStage(idx_missing)
    assert exc1.value.code == "AUDIO_MODEL_FILE_MISSING"

    idx = _make_av_index(tmp_path)
    with pytest.raises(AudioGenError) as exc2:
        FoleyStage(idx, runner=None).generate_batch([FoleyCue("S01", 0.0, 2.0, "rain", tmp_path / "r.wav")])
    assert exc2.value.code == "FOLEY_RUNNER_UNCONFIGURED"


# ---------------------------------------------------------------------------
# 3. Aesthetic QC Gate (all 7 dimensions + Lost & Found 3AM regression)
# ---------------------------------------------------------------------------

def test_aesthetic_qc_gate_passes_compliant_short_drama():
    v = evaluate_aesthetic_qc(_good_qc_report())
    assert v.status == "PASS"
    assert v.reasons == ()
    assert v.failed_shots == ()
    assert v.metrics["still_ratio"] == 0.0
    assert 2.0 <= v.metrics["avg_shot_sec"] <= 4.0


def test_aesthetic_qc_gate_rejects_lost_and_found_3am_baseline_failure():
    """本次《凌晨三點的遺失物》實況（87s PPT 靜圖＋SAPI 配音＋720p 2.5Mbps）必須被判 FAIL。"""
    baseline_3am = {
        "shots": [
            {"shot_id": "S01", "duration_sec": 10.0, "render": "fl2va", "vlm_aesthetic_score": 7.8, "hand_yolo_anomalies": 0, "face_similarity": 0.72, "has_dialogue": True, "lipsync_error_ms": 250.0},
            {"shot_id": "S02", "duration_sec": 12.0, "render": "fl2va", "vlm_aesthetic_score": 7.6, "hand_yolo_anomalies": 0, "face_similarity": 0.70, "has_dialogue": True, "lipsync_error_ms": 250.0},
            {"shot_id": "S03", "duration_sec": 14.0, "render": "ken_burns", "vlm_aesthetic_score": 7.9, "hand_yolo_anomalies": 0, "face_similarity": 0.75, "has_dialogue": True, "lipsync_error_ms": 999.0},
            {"shot_id": "S04", "duration_sec": 16.0, "render": "ken_burns", "vlm_aesthetic_score": 7.7, "hand_yolo_anomalies": 0, "face_similarity": 0.71, "has_dialogue": True, "lipsync_error_ms": 999.0},
            {"shot_id": "S05", "duration_sec": 57.0, "render": "ken_burns", "vlm_aesthetic_score": 7.5, "hand_yolo_anomalies": 0, "face_similarity": 0.68, "has_dialogue": False},
            {"shot_id": "S07", "duration_sec": 6.0, "render": "fl2va", "vlm_aesthetic_score": 7.8, "hand_yolo_anomalies": 0, "face_similarity": 0.70, "has_dialogue": False},
            {"shot_id": "S11", "duration_sec": 5.0, "render": "fl2va", "vlm_aesthetic_score": 8.0, "hand_yolo_anomalies": 0, "face_similarity": 0.76, "has_dialogue": True, "lipsync_error_ms": 200.0},
        ],
        "audio": {"tts_engine": "windows_sapi", "voice_naturalness": 2.4, "loudness_lufs": -18.5},
        "delivery": {"width": 1280, "height": 720, "fps": 24, "bitrate_kbps": 2538},
    }
    v = evaluate_aesthetic_qc(baseline_3am)
    assert v.status == "FAIL"
    for expected in (
        "SHOT_QC_FAILED",
        "STILL_RATIO_EXCEEDED",
        "AVG_SHOT_LENGTH_OUT_OF_RANGE",
        "FORBIDDEN_TTS_ENGINE",
        "LOW_VOICE_NATURALNESS",
        "LOUDNESS_OUT_OF_RANGE",
        "RESOLUTION_BELOW_1080P",
        "BITRATE_BELOW_8MBPS",
    ):
        assert expected in v.reasons, f"missing {expected} in {v.reasons}"
    assert len(v.failed_shots) >= 5


@pytest.mark.parametrize("mutator,expected_reason,is_shot_level", [
    (lambda r: r["shots"][0].update({"vlm_aesthetic_score": 6.9}), "LOW_VLM_AESTHETIC_SCORE", True),
    (lambda r: r["shots"][0].update({"hand_yolo_anomalies": 1}), "HAND_YOLO_ANOMALY", True),
    (lambda r: r["shots"][0].update({"face_similarity": 0.59}), "LOW_FACE_SIMILARITY", True),
    (lambda r: r["shots"][0].update({"duration_sec": 6.1}), "SHOT_TOO_LONG", True),
    (lambda r: r["shots"][1].update({"has_dialogue": True, "lipsync_error_ms": 85.0}), "LIPSYNC_ERROR_EXCEEDED", True),
    (lambda r: r["shots"][0].update({"render": "ken_burns", "duration_sec": 4.0}), "STILL_RATIO_EXCEEDED", False),
    (lambda r: r["audio"].update({"tts_engine": "sapi"}), "FORBIDDEN_TTS_ENGINE", False),
    (lambda r: r["audio"].update({"voice_naturalness": 3.4}), "LOW_VOICE_NATURALNESS", False),
    (lambda r: r["audio"].update({"loudness_lufs": -12.5}), "LOUDNESS_OUT_OF_RANGE", False),
    (lambda r: r["delivery"].update({"width": 1280, "height": 720}), "RESOLUTION_BELOW_1080P", False),
    (lambda r: r["delivery"].update({"fps": 20}), "FPS_BELOW_24", False),
    (lambda r: r["delivery"].update({"bitrate_kbps": 7999}), "BITRATE_BELOW_8MBPS", False),
])
def test_aesthetic_qc_gate_individual_thresholds(mutator, expected_reason, is_shot_level):
    rep = _good_qc_report()
    mutator(rep)
    v = evaluate_aesthetic_qc(rep)
    assert v.status == "FAIL"
    if is_shot_level:
        assert "SHOT_QC_FAILED" in v.reasons
        all_shot_reasons = [r for fs in v.failed_shots for r in fs["reasons"]]
        assert expected_reason in all_shot_reasons
    else:
        assert expected_reason in v.reasons


def test_aesthetic_qc_gate_fail_closed_on_malformed_inputs():
    assert evaluate_aesthetic_qc(None).status == "FAIL"
    assert evaluate_aesthetic_qc({"shots": []}).status == "FAIL"
    rep = _good_qc_report()
    rep["shots"][0]["hand_yolo_anomalies"] = False  # bool is not int
    v = evaluate_aesthetic_qc(rep)
    assert v.status == "FAIL"
    assert "HAND_YOLO_ANOMALY" in v.failed_shots[0]["reasons"]


# ---------------------------------------------------------------------------
# R2 negative regressions (W2723 P1-1..P1-3, P2-1..P2-4)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("render", ["static", "slideshow", "image", "zoompan", "KenBurns", "", None, 1])
def test_r2_unknown_render_fails_closed(render):
    report = _good_qc_report()
    for shot in report["shots"]:
        shot["render"] = render
    verdict = evaluate_aesthetic_qc(report)
    assert verdict.status == "FAIL"
    assert "STILL_RATIO_EXCEEDED" in verdict.reasons
    assert all("UNKNOWN_RENDER" in s["reasons"] for s in verdict.failed_shots)


@pytest.mark.parametrize("flag", ["__missing__", "yes", 1, 0, None])
def test_r2_has_dialogue_must_be_bool(flag):
    report = _good_qc_report()
    shot = report["shots"][0]
    if flag == "__missing__":
        shot.pop("has_dialogue", None)
    else:
        shot["has_dialogue"] = flag
    shot["lipsync_error_ms"] = 500.0
    verdict = evaluate_aesthetic_qc(report)
    assert verdict.status == "FAIL"
    assert "INVALID_HAS_DIALOGUE" in verdict.failed_shots[0]["reasons"]


@pytest.mark.parametrize("engine", ["Microsoft Hanhan Desktop", "System.Speech", "edge_tts", "windows narrator", "cosyvoice2", "", None, 2])
def test_r2_tts_engine_whitelist_only_indextts2(engine):
    report = _good_qc_report()
    report["audio"]["tts_engine"] = engine
    verdict = evaluate_aesthetic_qc(report)
    assert verdict.status == "FAIL" and "FORBIDDEN_TTS_ENGINE" in verdict.reasons


def test_r2_tts_engine_indextts2_case_insensitive_passes():
    report = _good_qc_report()
    report["audio"]["tts_engine"] = " IndexTTS2 "
    assert evaluate_aesthetic_qc(report).status == "PASS"


@pytest.mark.parametrize("w,h,ok", [(1920, 1080, True), (1080, 1920, True), (1080, 1080, False), (1280, 720, False), (720, 1280, False), (1920, 1079, False)])
def test_r2_resolution_landscape_and_portrait(w, h, ok):
    report = _good_qc_report()
    report["delivery"]["width"], report["delivery"]["height"] = w, h
    verdict = evaluate_aesthetic_qc(report)
    assert (verdict.status == "PASS") is ok
    assert ("RESOLUTION_BELOW_1080P" in verdict.reasons) is (not ok)


@pytest.mark.parametrize("interval,code", [
    ({"end_ms": 1000}, "INVALID_SCHEDULE"),
    ({"start_ms": 0}, "INVALID_SCHEDULE"),
    ({"start_ms": True, "end_ms": 1000}, "INVALID_SCHEDULE"),
    ({"start_ms": "0", "end_ms": 1000}, "INVALID_SCHEDULE"),
    ({"start_ms": float("nan"), "end_ms": 1000}, "INVALID_SCHEDULE"),
    ({"start_ms": 0, "end_ms": float("inf")}, "INVALID_SCHEDULE"),
    ({"start_ms": 500, "end_ms": 500}, "INVALID_SCHEDULE"),
    ({"start_ms": -1, "end_ms": 500}, "INVALID_SCHEDULE"),
])
def test_r2_lipsync_interval_strict(tmp_path: Path, interval, code):
    idx = _make_av_index(tmp_path)
    vid = tmp_path / "s01.mp4"
    vid.write_bytes(b"v")
    item = {"shot_id": "S01", "speaker_id": "lin", "audio_track_id": "t1", **interval}
    model = resolve_lipsync_model(idx)
    with pytest.raises(LipsyncStageError) as exc:
        build_lipsync_jobs_from_schedule({"intervals": [item]}, video_path_map={"S01": vid}, output_dir=tmp_path / "o", model=model)
    assert exc.value.code == code


def test_r2_lipsync_job_rejects_nan_directly(tmp_path: Path):
    model = resolve_lipsync_model(_make_av_index(tmp_path))
    with pytest.raises(LipsyncStageError) as exc:
        LipsyncJob("S01", "lin", float("nan"), 100.0, "t1", tmp_path / "v.mp4", tmp_path / "o.mp4", model)
    assert exc.value.code == "INVALID_LIPSYNC_JOB"


def test_r2_lipsync_runner_returning_source_or_other_file_fails(tmp_path: Path):
    idx = _make_av_index(tmp_path)
    vid = tmp_path / "s01.mp4"
    vid.write_bytes(b"raw-video")
    other = tmp_path / "other.mp4"
    other.write_bytes(b"x")
    schedule = {"intervals": [{"shot_id": "S01", "speaker_id": "lin", "start_ms": 0, "end_ms": 1000, "audio_track_id": "t1"}]}
    for fake in (lambda j: j.video_path, lambda j: other):
        stage = LipsyncStage(idx, runner=fake)
        with pytest.raises(LipsyncStageError) as exc:
            stage.run_schedule(schedule, video_path_map={"S01": vid}, output_dir=tmp_path / "out")
        assert exc.value.code == "LIPSYNC_EXECUTION_FAILED"


def test_r2_bgm_and_foley_runner_must_return_expected_output(tmp_path: Path):
    idx = _make_av_index(tmp_path)
    decoy = tmp_path / "decoy.wav"
    decoy.write_bytes(b"old")
    bgm = BgmStage(idx, runner=lambda req, _m: decoy)
    with pytest.raises(AudioGenError) as e1:
        bgm.generate(BgmRequest("b", "p", 10.0, tmp_path / "bgm.wav"))
    assert e1.value.code == "BGM_EXECUTION_FAILED"
    foley = FoleyStage(idx, runner=lambda cue, _m: decoy)
    with pytest.raises(AudioGenError) as e2:
        foley.generate_batch([FoleyCue("S01", 0.0, 1.0, "rain", tmp_path / "s.wav")])
    assert e2.value.code == "FOLEY_EXECUTION_FAILED"


@pytest.mark.parametrize("lufs", [float("nan"), float("inf"), True, "-14", -31.0, 0.5])
def test_r2_mix_plan_target_lufs_validated(lufs):
    with pytest.raises(AudioGenError) as exc:
        build_audio_post_mix_plan(bgm_assets=[], foley_assets=[], target_lufs=lufs)
    assert exc.value.code == "INVALID_TARGET_LUFS"


def test_r2_mix_plan_target_lufs_bounds_accepted():
    for lufs in (-30.0, -14, 0.0):
        assert build_audio_post_mix_plan(bgm_assets=[], foley_assets=[], target_lufs=lufs)["target_lufs"] == float(lufs)
