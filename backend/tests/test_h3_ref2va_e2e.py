"""H3-REF2VA-B3 tests: 4 P2 regressions + Audio-First x Ref2VA end-to-end delivery."""
from __future__ import annotations

import copy
import json
import wave
from pathlib import Path

import pytest

from app.services.aesthetic_qc_gate import evaluate_aesthetic_qc
from app.services.cinema_post_pipeline import SeedVR2UpscaleStage
from app.services.h3_production_pipeline import H3PipelineError, run_h3_ref2va_delivery
from app.services.h3_six_field_compiler import SixFieldError, compile_six_field_prompt, lint_six_field_prompt
from app.services.ref2va_audio_assembler import AudioAssemblyError, assemble_unit_audio
from app.services.ref2va_slot_budget import SlotBudgetError, build_slot_plan

import test_h3_ref2va_b2 as b2

RATE = 24000


def write_wav(path, ms):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"\x01\x00" * (RATE * ms // 1000))


def tts(durations, fail_at=None):
    calls = []

    def indextts2_runner(*, text, speaker_id, voice, output_path):
        n = len(calls)
        calls.append(text)
        write_wav(output_path, durations[n])
        if fail_at == n:
            raise RuntimeError("tts crashed")
        return output_path
    return indextts2_runner


def L(sid, text):
    return {"speaker_id": sid, "text": text, "on_screen_speaker": sid}


# ---------------- B1-P2-1: absolute paths rejected without root ----------------
ANCHOR = {"path": "scene.webp", "role": "scene_anchor", "empty_plate": True}


@pytest.mark.parametrize("p", ["/etc/passwd", "C:\\Windows\\win.ini", "C:/Windows/win.ini", "\\\\host\\share\\a.png",
                               "//host/share/a.png", "D:a.png", "\\rooted.png"])
def test_slot_absolute_path_rejected_without_root(p):
    with pytest.raises(SlotBudgetError) as e:
        build_slot_plan(pictures=[ANCHOR, {"path": p, "role": "prop"}])
    assert e.value.code == "ABSOLUTE_PATH_NOT_ALLOWED"


def test_slot_relative_path_still_ok_and_root_allows_inside(tmp_path):
    assert build_slot_plan(pictures=[ANCHOR, {"path": "refs/a.png", "role": "face_lock"}])["total"] == 2
    inside = str(tmp_path / "a.png")
    assert build_slot_plan(pictures=[ANCHOR, {"path": inside, "role": "prop"}], root=tmp_path)["total"] == 2


# ---------------- B1-P2-2: per-line WAVs cleaned on failure ----------------
def test_assembler_exceeds_15s_leaves_zero_files(tmp_path):
    with pytest.raises(AudioAssemblyError) as e:
        assemble_unit_audio([L("S1", "甲"), L("S2", "乙")], tts([7000, 7001]), tmp_path)
    assert e.value.code == "UNIT_AUDIO_EXCEEDS_15S"
    assert list(tmp_path.iterdir()) == []


def test_assembler_runner_exception_leaves_zero_files(tmp_path):
    with pytest.raises(RuntimeError):
        assemble_unit_audio([L("S1", "甲"), L("S2", "乙")], tts([1000, 1000], fail_at=1), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_assembler_success_keeps_files(tmp_path):
    r = assemble_unit_audio([L("S1", "甲")], tts([2000]), tmp_path)
    assert Path(r["audio_path"]).is_file() and (tmp_path / "U001_L00.wav").is_file()


# ---------------- B2-P2-1: negative prompt regex ----------------
@pytest.fixture(scope="module")
def prompt():
    return compile_six_field_prompt(b2.SPEC)


@pytest.mark.parametrize("neg", ["no blurry", "No blurred faces.", "no blur", "no distorted hands", "no watermark",
                                 "no extra fingers", "No artifacts.", "no flickering", "no deformed limbs"])
def test_negative_variants_blocked(prompt, neg):
    with pytest.raises(SixFieldError) as e:
        lint_six_field_prompt(prompt.replace("soft practical lighting.", f"soft practical lighting. {neg}"))
    assert e.value.code == "NEGATIVE_PROMPT_LANGUAGE"


def test_official_no_music_sentence_not_blocked(prompt):
    import re
    p = re.sub(r"(non_diegetic_music:)[^\n]*", r"\1 No additional non-diegetic music is introduced.", prompt)
    assert lint_six_field_prompt(p)


# ---------------- B2-P2-2: QC fail-closed for ref2va ----------------
def test_qc_ref2va_dialogue_missing_speaker_on_screen_fails():
    u = [b2._unit(i) for i in range(3)]
    del u[1]["speaker_on_screen"]
    v = evaluate_aesthetic_qc(b2._report(u))
    assert v.status == "FAIL"


def test_qc_ref2va_report_missing_subtitle_source_fails():
    r = b2._report()
    del r["subtitle_source"]
    v = evaluate_aesthetic_qc(r)
    assert v.status == "FAIL" and "SUBTITLE_SOURCE_NOT_MEASURED" in v.reasons


def test_qc_ref2va_no_dialogue_does_not_need_speaker():
    u = [b2._unit(i, has_dialogue=False, lipsync_error_ms=None) for i in range(3)]
    for x in u:
        del x["speaker_on_screen"]
    assert evaluate_aesthetic_qc(b2._report(u)).status == "PASS"


def test_qc_legacy_fl2va_report_without_subtitle_source_unchanged():
    from test_h3_upgrade_e2e import _qc
    assert evaluate_aesthetic_qc(_qc()).status == "PASS"


# ---------------- end-to-end ----------------
@pytest.fixture
def env(tmp_path: Path):
    root = tmp_path / "models"
    (root / "upscale").mkdir(parents=True)
    (root / "upscale" / "seedvr2.safetensors").write_bytes(b"w")
    idx = root / "models_index.json"
    idx.write_text(json.dumps({"collected": [
        {"relative_path": "upscale/seedvr2.safetensors", "sha256": "a" * 64, "category": "upscale",
         "capability": ["upscale"], "family": "seedvr2", "precision": "fp8", "slot_id": "upscale-seedvr2"}]}),
        encoding="utf-8")
    seen: dict = {}

    def ref2va_runner(payload, part):
        seen["payload"] = payload
        assert Path(next(iter(payload["assets"].values()))).is_file()
        Path(part).write_bytes(b"RAW")

    def up_runner(plan):
        plan.output_path.write_bytes(b"UP")
        return plan.output_path

    def post_runner(argv):
        seen["argv"] = argv
        Path(argv[-1]).write_bytes(b"FINAL")

    out = tmp_path / "out"
    out.mkdir()
    kw = dict(
        lines=[L("S1", "這支錶是你剛剛落下的嗎"), L("S2", "不是我落下的")],
        tts_runner=tts([3000, 3500]),
        pictures=[{"path": "a1.png", "role": "face_lock"}, {"path": "a2.png", "role": "face_lock"}, ANCHOR],
        prompt_spec=copy.deepcopy(b2.SPEC),
        unit_shots=[{"camera_moves": ["slow push in"]}, {"camera_moves": [], "reverse_shot": True}],
        ref2va_runner=ref2va_runner,
        upscale_probe=lambda p: (1920, 1080),
        upscale_stage=SeedVR2UpscaleStage(idx, runner=up_runner),
        post_runner=post_runner,
        qc_probe=lambda p: b2._report(),
        dst=out / "unit.mp4",
    )
    return kw, out, seen


def _blocked(kw, stage, code=None):
    with pytest.raises(H3PipelineError) as ei:
        run_h3_ref2va_delivery(**kw)
    assert ei.value.stage == stage, str(ei.value)
    if code:
        assert ei.value.code == code, str(ei.value)
    assert not kw["dst"].exists()
    assert list(kw["dst"].parent.iterdir()) == []  # no temp dir, no per-line WAVs, no partials
    return ei.value


def test_e2e_ref2va_passes_and_delivers(env):
    kw, out, seen = env
    r = run_h3_ref2va_delivery(**kw)
    assert r["ok"] and r["stages"] == ["plan", "audio", "slots", "pacing", "prompt", "ref2va", "upscale", "post", "qc", "deliver"]
    assert kw["dst"].read_bytes() == b"FINAL" and [p.name for p in out.iterdir()] == ["unit.mp4"]
    assert r["audio"] == {"total_ms": 8000, "frames": 192, "cue_source": "audio_measured"}
    node = seen["payload"]["prompt"]["100"]["inputs"]
    assert node["length"] == 192 and "ref_audios.ref_audio_0" in node and "ref_images.ref_image_2" in node
    argv = seen["argv"]
    assert argv[argv.index("-c:a") + 1] == "copy"
    vf = argv[argv.index("-vf") + 1]
    assert "force_original_aspect_ratio=increase" in vf and "crop=1920:1080" in vf and "pad=" not in vf
    assert "subs.ass" in vf


def test_e2e_ass_uses_measured_timestamps(env):
    kw, out, seen = env
    captured = {}

    def post(argv):
        vf = argv[argv.index("-vf") + 1]
        ass = [p for p in Path(kw["dst"]).parent.rglob("subs.ass")][0]
        captured["ass"] = ass.read_text(encoding="utf-8")
        Path(argv[-1]).write_bytes(b"F")
    kw["post_runner"] = post
    run_h3_ref2va_delivery(**kw)
    assert "0:00:00.40,0:00:03.40" in captured["ass"] and "0:00:03.90,0:00:07.40" in captured["ass"]


def test_e2e_existing_dst_refused(env):
    kw, out, _ = env
    kw["dst"].write_bytes(b"old")
    with pytest.raises(H3PipelineError) as e:
        run_h3_ref2va_delivery(**kw)
    assert e.value.code == "DST_EXISTS" and kw["dst"].read_bytes() == b"old"


def test_e2e_sapi_provider_blocked(env):
    kw, _, _ = env
    kw["tts_provider"] = "Microsoft Hanhan Desktop"
    _blocked(kw, "tts")


def test_e2e_over_budget_script_blocked(env):
    kw, _, _ = env
    kw["lines"] = [L("S1", "字" * 43)]
    _blocked(kw, "plan", "LINE_EXCEEDS_UNIT_BUDGET")


def test_e2e_multi_unit_blocked(env):
    kw, _, _ = env
    kw["lines"] = [L("S1", "字" * 30), L("S2", "字" * 30)]
    _blocked(kw, "plan", "MULTI_UNIT_NOT_SUPPORTED")


def test_e2e_audio_over_15s_blocked_and_wavs_cleaned(env):
    kw, _, _ = env
    kw["tts_runner"] = tts([7000, 7001])
    _blocked(kw, "audio", "UNIT_AUDIO_EXCEEDS_15S")


def test_e2e_tts_crash_blocked(env):
    kw, _, _ = env
    kw["tts_runner"] = tts([1000, 1000], fail_at=1)
    _blocked(kw, "audio", "TTS_RUNNER_FAILED")


def test_e2e_audio_too_short_fails_pacing(env):
    kw, _, _ = env
    kw["tts_runner"] = tts([1000, 1000])
    _blocked(kw, "pacing", "UNIT_DURATION_OUT_OF_RANGE")


def test_e2e_borrowed_prop_as_scene_blocked(env):
    kw, _, _ = env
    kw["pictures"][2] = {"path": "s10_receipt.png", "role": "scene_anchor"}
    _blocked(kw, "slots", "SCENE_ANCHOR_NOT_EMPTY_PLATE")


def test_e2e_absolute_picture_blocked(env):
    kw, _, _ = env
    kw["pictures"][0] = {"path": "C:/x/a1.png", "role": "face_lock"}
    _blocked(kw, "slots", "ABSOLUTE_PATH_NOT_ALLOWED")


def test_e2e_single_inner_shot_blocked(env):
    kw, _, _ = env
    kw["unit_shots"] = [{}]
    _blocked(kw, "pacing", "INNER_SHOT_COUNT_OUT_OF_RANGE")


def test_e2e_negative_prompt_blocked(env):
    kw, _, _ = env
    kw["prompt_spec"]["style_opening"] = "The video has a cinematic look, no blurry frames."
    _blocked(kw, "prompt")


def test_e2e_ref2va_empty_output_blocked(env):
    kw, _, _ = env
    kw["ref2va_runner"] = lambda payload, part: Path(part).write_bytes(b"")
    _blocked(kw, "ref2va", "F-008")


def test_e2e_upscale_failure_blocked(env):
    kw, _, _ = env

    def boom(plan):
        raise RuntimeError("oom")
    kw["upscale_stage"] = SeedVR2UpscaleStage(Path(kw["dst"]).parent.parent / "models" / "models_index.json", runner=boom)
    _blocked(kw, "upscale")


def test_e2e_post_failure_blocked(env):
    kw, _, _ = env

    def bad(argv):
        raise OSError("ffmpeg died")
    kw["post_runner"] = bad
    _blocked(kw, "post", "POST_RUNNER_FAILED")


@pytest.mark.parametrize("mut", ["no_subtitle_source", "speaker_missing", "fl2va_render", "sapi_engine"])
def test_e2e_qc_failures_block_delivery(env, mut):
    kw, _, _ = env
    rep = b2._report()
    if mut == "no_subtitle_source":
        del rep["subtitle_source"]
    elif mut == "speaker_missing":
        del rep["shots"][0]["speaker_on_screen"]
    elif mut == "fl2va_render":
        rep["shots"][0]["render"] = "fl2va"
    else:
        rep["audio"]["tts_engine"] = "edge_tts"
    kw["qc_probe"] = lambda p: rep
    _blocked(kw, "qc")


def test_e2e_runner_unconfigured(env):
    kw, _, _ = env
    kw["ref2va_runner"] = None
    with pytest.raises(H3PipelineError) as e:
        run_h3_ref2va_delivery(**kw)
    assert e.value.code == "RUNNER_UNCONFIGURED"
