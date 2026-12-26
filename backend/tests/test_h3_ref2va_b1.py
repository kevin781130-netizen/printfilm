"""H3-REF2VA-B1 tests: ref2va pacing, unit planner, audio-first assembler, slot budget."""
from __future__ import annotations

import os
import wave
from pathlib import Path

import pytest

from app.services.pacing_policy import (
    PacingError,
    is_legal_ref2va_frames,
    snap_ref2va_frames,
    validate_ref2va_unit_pacing,
)
from app.services.ref2va_audio_assembler import AudioAssemblyError, assemble_unit_audio
from app.services.ref2va_slot_budget import SlotBudgetError, build_slot_plan
from app.services.ref2va_unit_planner import UnitPlanError, count_chars, plan_units
from app.services.tts_production_gate import TtsGateError


# ---------------- pacing ----------------
def unit(d=12.0, frames=None, shots=None, **kw):
    u = {"duration_sec": d, "frames": frames if frames is not None else snap_ref2va_frames(d),
         "shots": shots if shots is not None else [
             {"camera_moves": ["slow push in"]}, {"camera_moves": [], "reverse_shot": True}]}
    u.update(kw)
    return u


@pytest.mark.parametrize("sec,frames", [(12.0, 294), (11.54, 277), (13.66, 328), (13.667, 345), (15.0, 362), (5.0, 124)])
def test_snap_frames_known(sec, frames):
    assert snap_ref2va_frames(sec) == frames
    assert is_legal_ref2va_frames(frames)


def test_snap_rejects_over_15_and_bad_input():
    for bad in (15.01, 0, -1, True, "12", float("nan")):
        with pytest.raises(PacingError):
            snap_ref2va_frames(bad)


def test_ref2va_unit_ok_and_recommended():
    r = validate_ref2va_unit_pacing(unit())
    assert r["ok"] and r["frames"] == 294 and r["recommended"] is True
    assert validate_ref2va_unit_pacing(unit(13.667))["recommended"] is False


@pytest.mark.parametrize("d", [4.99, 15.5])
def test_ref2va_duration_out_of_range(d):
    with pytest.raises(PacingError) as e:
        validate_ref2va_unit_pacing(unit(d, frames=294))
    assert e.value.code == "UNIT_DURATION_OUT_OF_RANGE"


@pytest.mark.parametrize("frames,code", [(290, "ILLEGAL_FRAME_COUNT"), (277, "FRAME_DURATION_MISMATCH"),
                                         (True, "INVALID_NUMBER"), (294.0, "INVALID_NUMBER")])
def test_ref2va_frames(frames, code):
    with pytest.raises(PacingError) as e:
        validate_ref2va_unit_pacing(unit(12.0, frames=frames))
    assert e.value.code == code


@pytest.mark.parametrize("n", [1, 6])
def test_inner_shot_count(n):
    with pytest.raises(PacingError) as e:
        validate_ref2va_unit_pacing(unit(shots=[{"camera_moves": []}] * n))
    assert e.value.code == "INNER_SHOT_COUNT_OUT_OF_RANGE"


def test_inner_shot_bounds_accepted():
    for n in (2, 5):
        assert validate_ref2va_unit_pacing(unit(shots=[{}] * n))["inner_shots"] == n


def test_too_many_camera_moves_and_string_moves():
    with pytest.raises(PacingError) as e:
        validate_ref2va_unit_pacing(unit(shots=[{"camera_moves": ["pan", "tilt"]}, {}]))
    assert e.value.code == "TOO_MANY_CAMERA_MOVES"
    with pytest.raises(PacingError) as e:
        validate_ref2va_unit_pacing(unit(shots=[{"camera_moves": "pan left"}, {}]))
    assert e.value.code == "INVALID_CAMERA_MOVES"


def test_reverse_shot_cannot_continue():
    with pytest.raises(PacingError) as e:
        validate_ref2va_unit_pacing(unit(shots=[{}, {"reverse_shot": True, "continues_prev_video": True}]))
    assert e.value.code == "REVERSE_SHOT_MUST_HARD_CUT"
    with pytest.raises(PacingError):
        validate_ref2va_unit_pacing(unit(shots=[{}, {"reverse_shot": 1}]))


def test_chain_reanchor():
    assert validate_ref2va_unit_pacing(unit(chain_depth=3))["ok"]
    with pytest.raises(PacingError) as e:
        validate_ref2va_unit_pacing(unit(chain_depth=4))
    assert e.value.code == "CHAIN_REANCHOR_REQUIRED"
    assert validate_ref2va_unit_pacing(unit(chain_depth=4, reanchored_face_lock=True))["ok"]
    for bad in ({"chain_depth": True}, {"chain_depth": -1}, {"chain_depth": 4, "reanchored_face_lock": "yes"}):
        with pytest.raises(PacingError):
            validate_ref2va_unit_pacing(unit(**bad))


def test_legacy_fast_cut_unchanged():
    from app.services.pacing_policy import SHOT_HARD_MAX_SEC, validate_pacing
    assert SHOT_HARD_MAX_SEC == 5.0
    with pytest.raises(PacingError):
        validate_pacing([{"duration_sec": 12.0, "hook": True}])


# ---------------- planner ----------------
def L(sid, text, on=None):
    return {"speaker_id": sid, "text": text, "on_screen_speaker": sid if on is None else on}


def test_count_chars_excludes_punct():
    assert count_chars("這支錶，是你的嗎？ OK") == 9


def test_planner_packs_and_picks_smallest_unit():
    units = plan_units([L("S1", "這支錶是你剛剛落下的嗎"), L("S2", "不是我落下的")])
    assert len(units) == 1 and units[0]["unit_sec"] == 10 and units[0]["char_count"] == 17
    assert units[0]["speakers"] == ["S1", "S2"]


def test_planner_w2741_lines_split_not_sped_up():
    s1 = "這支錶是你剛剛落下的嗎？上面的時間一直停在兩點五十九分。"
    s2 = "不是我落下的，是三年前的我，託你今天交給我的。"
    units = plan_units([L("S1", s1), L("S2", s2)], max_unit_sec=12)
    assert len(units) == 2 and all(u["char_count"] <= 32 for u in units)
    assert plan_units([L("S1", s1), L("S2", s2)])[0]["char_count"] <= 42


def test_planner_budget_exact_boundaries():
    assert plan_units([L("S1", "字" * 32)], max_unit_sec=12)[0]["unit_sec"] == 12
    assert plan_units([L("S1", "字" * 42)])[0]["unit_sec"] == 15
    with pytest.raises(UnitPlanError) as e:
        plan_units([L("S1", "字" * 33)], max_unit_sec=12)
    assert e.value.code == "LINE_EXCEEDS_UNIT_BUDGET"
    with pytest.raises(UnitPlanError):
        plan_units([L("S1", "字" * 43)])


@pytest.mark.parametrize("line,code", [
    ({"speaker_id": "S3", "text": "嗨", "on_screen_speaker": "S3"}, "INVALID_SPEAKER"),
    ({"speaker_id": "S1", "text": "嗨"}, "SPEAKER_NOT_ON_SCREEN"),
    ({"speaker_id": "S1", "text": "嗨", "on_screen_speaker": "S2"}, "SPEAKER_NOT_ON_SCREEN"),
    ({"speaker_id": "S1", "text": "嗨", "on_screen_speaker": True}, "SPEAKER_NOT_ON_SCREEN"),
    ({"speaker_id": "S1", "text": "  ", "on_screen_speaker": "S1"}, "INVALID_TEXT"),
    ({"speaker_id": "S1", "text": "嗨\x07", "on_screen_speaker": "S1"}, "INVALID_TEXT"),
    ({"speaker_id": "S1", "text": "？！", "on_screen_speaker": "S1"}, "INVALID_TEXT"),
])
def test_planner_rejects_bad_lines(line, code):
    with pytest.raises(UnitPlanError) as e:
        plan_units([line])
    assert e.value.code == code


def test_planner_rejects_bad_args():
    for args in (([],), ("abc",), ([L("S1", "嗨")], 13), ([L("S1", "嗨")], True)):
        with pytest.raises(UnitPlanError):
            plan_units(args[0], **({"max_unit_sec": args[1]} if len(args) > 1 else {}))


# ---------------- audio assembler ----------------
RATE = 24000


def write_wav(path, ms, rate=RATE, ch=1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * ch * (rate * ms // 1000))


def make_runner(durations, **kw):
    calls = []

    def indextts2_runner(*, text, speaker_id, voice, output_path):
        ms = durations[len(calls)]
        calls.append((text, speaker_id))
        write_wav(output_path, ms, **kw)
        return output_path
    indextts2_runner.calls = calls
    return indextts2_runner


def test_assembler_measured_timestamps(tmp_path):
    r = assemble_unit_audio([L("S1", "甲"), L("S2", "乙")], make_runner([4000, 5000]), tmp_path)
    assert r["total_ms"] == 400 + 4000 + 500 + 5000 + 600
    assert [(c.start_ms, c.end_ms, c.speaker) for c in r["cues"]] == [(400, 4400, "S1"), (4900, 9900, "S2")]
    assert all(c.source == "audio_measured" for c in r["cues"])
    assert r["frames"] == snap_ref2va_frames(10.5) and is_legal_ref2va_frames(r["frames"])
    assert r["cues"][0].to_subtitle_cue().start_ms == 400
    assert not list(tmp_path.glob("*.part"))


def test_assembler_exceeds_15s(tmp_path):
    with pytest.raises(AudioAssemblyError) as e:
        assemble_unit_audio([L("S1", "甲"), L("S2", "乙")], make_runner([7000, 7001]), tmp_path)
    assert e.value.code == "UNIT_AUDIO_EXCEEDS_15S"
    assert not (tmp_path / "U001_audio1.wav").exists()


def test_assembler_exactly_15s_ok(tmp_path):
    r = assemble_unit_audio([L("S1", "甲"), L("S2", "乙")], make_runner([7000, 6500]), tmp_path)
    assert r["total_ms"] == 15000 and r["frames"] == 362


@pytest.mark.parametrize("provider", ["sapi", "edge_tts", "Microsoft Hanhan Desktop", None])
def test_assembler_rejects_non_indextts(tmp_path, provider):
    with pytest.raises(TtsGateError):
        assemble_unit_audio([L("S1", "甲")], make_runner([1000]), tmp_path, provider=provider)


def test_assembler_rejects_sapi_voice(tmp_path):
    with pytest.raises(TtsGateError):
        assemble_unit_audio([dict(L("S1", "甲"), voice="Microsoft Hanhan Desktop")], make_runner([1000]), tmp_path)


def test_assembler_runner_returns_wrong_path(tmp_path):
    src = tmp_path / "orig.wav"
    write_wav(src, 1000)

    def liar(*, text, speaker_id, voice, output_path):
        return src
    with pytest.raises(AudioAssemblyError) as e:
        assemble_unit_audio([L("S1", "甲")], liar, tmp_path)
    assert e.value.code == "TTS_OUTPUT_PATH_MISMATCH"


def test_assembler_empty_and_invalid_output(tmp_path):
    def empty(*, text, speaker_id, voice, output_path):
        Path(output_path).write_bytes(b"")
        return output_path

    def garbage(*, text, speaker_id, voice, output_path):
        Path(output_path).write_bytes(b"not a wav")
        return output_path
    for fn, code in ((empty, "TTS_OUTPUT_EMPTY"), (garbage, "TTS_OUTPUT_INVALID")):
        with pytest.raises(AudioAssemblyError) as e:
            assemble_unit_audio([L("S1", "甲")], fn, tmp_path)
        assert e.value.code == code


def test_assembler_format_mismatch(tmp_path):
    calls = []

    def mixed(*, text, speaker_id, voice, output_path):
        write_wav(output_path, 1000, rate=RATE if not calls else 22050)
        calls.append(1)
        return output_path
    with pytest.raises(AudioAssemblyError) as e:
        assemble_unit_audio([L("S1", "甲"), L("S2", "乙")], mixed, tmp_path)
    assert e.value.code == "WAV_FORMAT_MISMATCH"


def test_assembler_bad_inputs(tmp_path):
    r = make_runner([1000])
    for kw in ({"lines": []}, {"lines": [L("S9", "甲")]}, {"lines": [L("S1", "")]},
               {"lines": [L("S1", "甲")], "unit_id": "../x"}, {"lines": [L("S1", "甲")], "out_dir": tmp_path / "no"}):
        args = {"lines": kw.get("lines"), "runner": r, "out_dir": kw.get("out_dir", tmp_path)}
        if "unit_id" in kw:
            args["unit_id"] = kw["unit_id"]
        with pytest.raises(AudioAssemblyError):
            assemble_unit_audio(**args)


def test_assembler_wav_really_contains_buffers(tmp_path):
    r = assemble_unit_audio([L("S1", "甲")], make_runner([2000]), tmp_path)
    with wave.open(r["audio_path"], "rb") as w:
        assert w.getnframes() == RATE * 3000 // 1000
        data = w.readframes(w.getnframes())
    assert data[: RATE * 2 * 400 // 1000] == b"\x00" * (RATE * 2 * 400 // 1000)


# ---------------- slot budget ----------------
def pics(n, anchor=True):
    out = [{"path": f"refs/p{i}.png", "role": "face_lock"} for i in range(n - (1 if anchor else 0))]
    if anchor:
        out.append({"path": "refs/scene.png", "role": "scene_anchor", "empty_plate": True})
    return out


def test_slots_ok_labels():
    r = build_slot_plan(pictures=pics(5), audios=[{"path": "a/u1.wav"}])
    assert r["slots"]["<Picture 5>"] == "refs/scene.png" and r["slots"]["<Audio 1>"] == "a/u1.wav"
    assert r["total"] == 6


@pytest.mark.parametrize("kw,code", [
    ({"pictures": pics(10)}, "SLOT_LIMIT_EXCEEDED"),
    ({"pictures": pics(2), "videos": [{"path": f"v{i}.mp4"} for i in range(4)]}, "SLOT_LIMIT_EXCEEDED"),
    ({"pictures": pics(2), "audios": [{"path": f"a{i}.wav"} for i in range(4)]}, "SLOT_LIMIT_EXCEEDED"),
    ({"pictures": pics(7), "videos": [{"path": f"v{i}.mp4"} for i in range(3)],
      "audios": [{"path": f"a{i}.wav"} for i in range(3)]}, "TOTAL_LIMIT_EXCEEDED"),
    ({"audios": [{"path": "a.wav"}]}, "AUDIO_ONLY"),
    ({"pictures": pics(3, anchor=False)}, "SCENE_ANCHOR_MISSING"),
    ({"pictures": [{"path": "s10_receipt.png", "role": "scene_anchor"}]}, "SCENE_ANCHOR_NOT_EMPTY_PLATE"),
    ({"pictures": [{"path": "s.png", "role": "scene_anchor", "empty_plate": "yes"}]}, "SCENE_ANCHOR_NOT_EMPTY_PLATE"),
    ({"pictures": pics(2) + [{"path": "x.png", "role": "selfie"}]}, "INVALID_ROLE"),
    ({"pictures": pics(2) + [{"path": "../etc/x.png", "role": "prop"}]}, "PATH_ESCAPE"),
    ({"pictures": pics(2) + [{"path": "a\\..\\..\\x.png", "role": "prop"}]}, "PATH_ESCAPE"),
    ({"pictures": pics(2) + [{"path": "a\x00.png", "role": "prop"}]}, "INVALID_PATH"),
    ({"pictures": pics(2) + [{"path": "a\n.png", "role": "prop"}]}, "INVALID_PATH"),
    ({"pictures": pics(2) + [{"path": "", "role": "prop"}]}, "INVALID_PATH"),
    ({"pictures": pics(2) + [{"path": "REFS/SCENE.png", "role": "prop"}]}, "DUPLICATE_PATH"),
    ({"pictures": "refs/a.png"}, "INVALID_SLOTS"),
])
def test_slots_fail_closed(kw, code):
    with pytest.raises(SlotBudgetError) as e:
        build_slot_plan(**kw)
    assert e.value.code == code


def test_slots_max_total_12_ok():
    r = build_slot_plan(pictures=pics(6), videos=[{"path": f"v{i}.mp4"} for i in range(3)],
                        audios=[{"path": f"a{i}.wav"} for i in range(3)])
    assert r["total"] == 12


def test_slots_root_confinement(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    assert build_slot_plan(pictures=pics(2), root=root)["total"] == 2
    outside = str(tmp_path / "other.png")
    with pytest.raises(SlotBudgetError) as e:
        build_slot_plan(pictures=pics(2) + [{"path": outside, "role": "prop"}], root=root)
    assert e.value.code == "PATH_ESCAPE"
