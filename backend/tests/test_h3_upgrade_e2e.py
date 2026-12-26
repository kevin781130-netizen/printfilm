"""H3-UPGRADE-INT tests: end-to-end production gate chain + SAPI bypass hardening (P2-1/P2-2)."""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from app.services import ffmpeg_compose
from app.services.cinema_post_pipeline import SeedVR2UpscaleStage
from app.services.h3_production_pipeline import H3PipelineError, run_h3_delivery
from app.services.tts_production_gate import TtsGateError, assert_no_sapi, assert_production_tts_allowed

N, D = 34, 3.5  # 119 s -> 34 shots, inside the 30-40 band for a 120 s target


def _shots(n=N, d=D, **kw):
    out = [
        {"duration_sec": d, "hook": False, "dialogue": False, "render": "i2v",
         "has_character": True, "has_action": True, "empty_plate": False}
        for _ in range(n)
    ]
    out[0]["hook"] = True
    for s in out:
        s.update(kw)
    return out


def _qc(**over):
    rep = {
        "shots": [
            {"shot_id": f"S{i:02d}", "duration_sec": D, "render": "i2v", "vlm_aesthetic_score": 8.1,
             "hand_yolo_anomalies": 0, "has_character": True, "face_similarity": 0.8,
             "has_dialogue": False}
            for i in range(N)
        ],
        "audio": {"tts_engine": "indextts2", "voice_naturalness": 4.3, "loudness_lufs": -14.1},
        "delivery": {"width": 1920, "height": 1080, "fps": 24, "bitrate_kbps": 9000},
    }
    rep.update(over)
    return rep


@pytest.fixture
def env(tmp_path: Path):
    root = tmp_path / "models"
    (root / "upscale").mkdir(parents=True)
    (root / "upscale" / "seedvr2.safetensors").write_bytes(b"w")
    (root / "interp").mkdir()
    (root / "interp" / "rife49.pth").write_bytes(b"r")
    idx = root / "models_index.json"
    idx.write_text(json.dumps({"collected": [
        {"relative_path": "upscale/seedvr2.safetensors", "sha256": "a" * 64, "category": "upscale",
         "capability": ["upscale"], "family": "seedvr2", "precision": "fp8", "slot_id": "upscale-seedvr2"},
        {"category": "interp", "slot_id": "interp-rife49", "relative_path": "interp/rife49.pth",
         "capability": "['interp']"},
    ]}), encoding="utf-8")

    def up_runner(plan):
        plan.output_path.write_bytes(b"UP")
        return plan.output_path

    def rife_runner(model, src, part, s, t):
        part.write_bytes(b"RIFE")

    def post_runner(argv):
        Path(argv[-1]).write_bytes(b"FINAL")

    src = tmp_path / "src.mp4"
    src.write_bytes(b"SRC")
    out = tmp_path / "out"
    out.mkdir()
    kw = dict(
        shots=_shots(), tts_provider="indextts2", src_video=src, dst=out / "final.mp4",
        src_width=960, src_height=540, src_fps=16,
        upscale_probe=lambda p: (1920, 1080),
        upscale_stage=SeedVR2UpscaleStage(idx, runner=up_runner),
        rife_index_path=idx, rife_runner=rife_runner, post_runner=post_runner,
        qc_probe=lambda p: _qc(), target_total_sec=120,
    )
    return kw, out, idx, up_runner


def _blocked(kw, stage, code=None):
    with pytest.raises(H3PipelineError) as ei:
        run_h3_delivery(**kw)
    assert ei.value.stage == stage, str(ei.value)
    if code:
        assert ei.value.code == code, str(ei.value)
    assert not kw["dst"].exists()
    assert [p.name for p in kw["dst"].parent.iterdir()] == []  # no temp / partial leftovers
    return ei.value


def test_full_pipeline_passes_in_order_and_delivers_atomically(env):
    kw, out, _, _ = env
    rep = run_h3_delivery(**kw)
    assert rep["ok"] and rep["dst"] == "final.mp4"
    assert rep["stages"] == ["pacing", "motion", "tts", "upscale", "rife", "post", "qc", "deliver"]
    assert kw["dst"].read_bytes() == b"FINAL"
    assert [p.name for p in out.iterdir()] == ["final.mp4"]  # temp dir removed


def test_24fps_source_skips_rife_but_still_passes(env):
    kw, *_ = env
    kw["src_fps"] = 24
    rep = run_h3_delivery(**kw)
    assert "rife_skipped_already_24fps" in rep["stages"] and "rife" not in rep["stages"]


# ---- P2-1: four SAPI bypasses must all be blocked ---------------------------------------
@pytest.mark.parametrize("voice", ["Hanhan Desktop", "zh-TW-HanHanRUS", "hanhan"])
def test_sapi_voice_names_without_microsoft_prefix_blocked(voice):
    with pytest.raises(TtsGateError) as ei:
        assert_no_sapi(voice)
    assert ei.value.code == "SAPI_FORBIDDEN_IN_PRODUCTION"


@pytest.mark.parametrize("enc", ["utf-16-le", "utf-16-be"])
def test_utf16_encoded_bytes_blocked(enc):
    with pytest.raises(TtsGateError) as ei:
        assert_no_sapi("System.Speech.Synthesis".encode(enc))
    assert ei.value.code == "SAPI_FORBIDDEN_IN_PRODUCTION"
    with pytest.raises(TtsGateError):
        assert_no_sapi("\ufeffMicrosoft Huihui".encode(enc))
    with pytest.raises(TtsGateError):
        assert_no_sapi(bytearray(b"x" + "pyttsx3".encode(enc)))  # odd alignment


def test_powershell_encoded_command_blocked_as_argv_and_as_string():
    script = "Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('x')"
    b64 = base64.b64encode(script.encode("utf-16-le")).decode()
    for argv in (["powershell", "-NoProfile", "-EncodedCommand", b64],
                 ["powershell", "-enc", b64],
                 f"powershell -EncodedCommand {b64}"):
        with pytest.raises(TtsGateError) as ei:
            assert_no_sapi(argv)
        assert ei.value.code == "SAPI_FORBIDDEN_IN_PRODUCTION"
    with pytest.raises(TtsGateError):
        assert_production_tts_allowed("indextts2", argv=["powershell", "-EncodedCommand", b64])


def test_benign_inputs_still_pass_the_gate():
    assert_no_sapi("indextts2", b"plain bytes", ["ffmpeg", "-i", "a.mp4"], "narrator voice A")
    assert_no_sapi(base64.b64encode("hello world, harmless".encode("utf-16-le")).decode())
    assert_production_tts_allowed("IndexTTS2", voice="voice_a")


# ---- end-to-end blocking ------------------------------------------------------------
def test_gate_order_pacing_blocks_before_anything_runs(env):
    kw, *_ = env
    kw["shots"] = _shots(n=2, d=6.0)
    _blocked(kw, "pacing", "SHOT_TOO_LONG")


def test_87s_ppt_plus_sapi_plus_720p_downgrade_is_blocked_at_the_first_gate(env):
    kw, *_ = env
    kw["shots"] = _shots(n=29, d=3.0, render="ken_burns", has_character=False, has_action=False, empty_plate=True)
    kw["tts_provider"] = "Microsoft Hanhan Desktop"
    kw["qc_probe"] = lambda p: _qc(delivery={"width": 1280, "height": 720, "fps": 24, "bitrate_kbps": 9000})
    _blocked(kw, "pacing")


def test_static_ppt_plan_is_blocked_by_motion_gate(env):
    kw, *_ = env
    kw["shots"] = _shots(render="ken_burns")  # people/action shots on stills
    _blocked(kw, "motion", "STILL_ON_CHARACTER_SHOT")


@pytest.mark.parametrize("provider", ["Microsoft Hanhan Desktop", "Hanhan Desktop", "edge_tts", None, True])
def test_non_indextts_provider_blocked(env, provider):
    kw, *_ = env
    kw["tts_provider"] = provider
    _blocked(kw, "tts")


def test_sapi_voice_in_argv_blocked_even_with_indextts_provider(env):
    kw, *_ = env
    kw["tts_argv"] = ["tts", "--voice", "zh-TW-HanHanRUS"]
    _blocked(kw, "tts", "SAPI_FORBIDDEN_IN_PRODUCTION")


def test_720p_delivery_blocked_by_qc_and_never_delivered(env):
    kw, *_ = env
    kw["qc_probe"] = lambda p: _qc(delivery={"width": 1280, "height": 720, "fps": 24, "bitrate_kbps": 9000})
    err = _blocked(kw, "qc", "QC_FAILED")
    assert "RESOLUTION_BELOW_1080P" in str(err)


def test_sapi_engine_reported_by_qc_blocks_delivery(env):
    kw, *_ = env
    kw["qc_probe"] = lambda p: _qc(audio={"tts_engine": "sapi5", "voice_naturalness": 4.3, "loudness_lufs": -14.0})
    err = _blocked(kw, "qc", "QC_FAILED")
    assert "FORBIDDEN_TTS_ENGINE" in str(err)


def test_empty_post_output_and_runner_exception_are_blocked(env):
    kw, *_ = env
    kw["post_runner"] = lambda argv: Path(argv[-1]).write_bytes(b"")
    _blocked(kw, "post", "POST_EMPTY_OUTPUT")

    def boom(argv):
        raise RuntimeError("ffmpeg died")

    kw["post_runner"] = boom
    _blocked(kw, "post", "POST_RUNNER_FAILED")


def test_unconfigured_or_empty_upscaler_blocks_instead_of_degrading(env):
    kw, out, idx, _ = env
    kw["upscale_stage"] = SeedVR2UpscaleStage(idx, runner=None)
    _blocked(kw, "upscale", "UPSCALER_RUNNER_UNCONFIGURED")
    kw["upscale_stage"] = SeedVR2UpscaleStage(idx, runner=lambda plan: plan.output_path)
    _blocked(kw, "upscale", "UPSCALER_EXECUTION_FAILED")


def test_missing_rife_weights_block_16fps_path(env):
    kw, out, idx, _ = env
    (idx.parent / "interp" / "rife49.pth").unlink()
    _blocked(kw, "rife")


def test_invalid_fps_and_existing_destination_refused(env):
    kw, out, *_ = env
    kw["src_fps"] = 30
    _blocked(kw, "rife", "INVALID_FPS")
    kw["src_fps"] = 16
    kw["dst"].write_bytes(b"old")
    with pytest.raises(H3PipelineError) as ei:
        run_h3_delivery(**kw)
    assert ei.value.code == "DST_EXISTS" and kw["dst"].read_bytes() == b"old"


def test_missing_runners_fail_closed(env):
    kw, *_ = env
    kw["qc_probe"] = None
    _blocked(kw, "config", "RUNNER_UNCONFIGURED")


# ---- P2-2: wiring hook in ffmpeg_compose ---------------------------------------------
def test_ffmpeg_compose_hook_delegates_and_defaults_post_runner_to_run(env, monkeypatch):
    kw, *_ = env
    calls = []
    monkeypatch.setattr(ffmpeg_compose, "_run", lambda argv: (calls.append(argv), Path(argv[-1]).write_bytes(b"F")))
    del kw["post_runner"]
    rep = ffmpeg_compose.deliver_h3_production(**kw)
    assert rep["ok"] and len(calls) == 1 and calls[0][0] == "ffmpeg"


def test_ffmpeg_compose_hook_blocks_degraded_delivery(env):
    kw, *_ = env
    kw["tts_provider"] = "pyttsx3"
    with pytest.raises(H3PipelineError):
        ffmpeg_compose.deliver_h3_production(**kw)
    assert not kw["dst"].exists()


def test_legacy_compose_api_untouched():
    for name in ("compose_project", "ShotMedia", "ComposeOptions", "probe_duration"):
        assert hasattr(ffmpeg_compose, name)
