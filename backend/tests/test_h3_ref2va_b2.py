"""H3-REF2VA-B2 tests: six-field compiler/lint, native Ref2VA executor, QC ref2va upgrade, 0-black-border post."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from app.services.aesthetic_qc_gate import evaluate_aesthetic_qc
from app.services.cinema_post_pipeline import CinemaPostError, DeliverySpec, build_cinema_post_argv
from app.services.h3_ref2va_executor import (
    Ref2vaError, build_ref2va_payload, frames_for_seconds, is_legal_frame_count, run_ref2va,
)
from app.services.h3_six_field_compiler import (
    FIELDS, MAX_PROMPT_CHARS, SixFieldError, compile_six_field_prompt, lint_six_field_prompt,
)

SPEC = {
    "subjects": [
        {"n": 1, "kind": "character", "source_picture": 1, "speaker": "S1",
         "description": "a young woman with long dark hair and a blue cardigan"},
        {"n": 2, "kind": "character", "source_picture": 2, "speaker": "S2",
         "description": "a middle-aged man in a grey suit"},
        {"n": 3, "kind": "environment", "source_picture": 3,
         "description": "a quiet night-time office with warm desk lamps"},
    ],
    "audios": [{"n": 1, "role": "the complete dialogue track spoken by <Subject 1> (S1) and <Subject 2> (S2)"}],
    "summary": "<Subject 1> and <Subject 2> talk in <Subject 3>, with <Audio 1> driving speech and lip movement.",
    "style_opening": "The video has a restrained cinematic look with soft practical lighting.",
    "shots": [
        {"text": "A medium two-shot in <Subject 3>. <Subject 1> (S1) leans forward and says <d>[Chinese] 你好，你終於來了。</d> while <Subject 2> listens."},
        {"at": "00:05.000", "text": "A close-up of <Subject 2> (S2), who answers <d>[Chinese] 我來晚了。</d> as <Audio 1> continues."},
    ],
}


def spec(**over):
    s = copy.deepcopy(SPEC)
    s.update(over)
    return s


@pytest.fixture(scope="module")
def prompt() -> str:
    return compile_six_field_prompt(SPEC)


def code(fn, *a, **kw) -> str:
    with pytest.raises((SixFieldError, Ref2vaError)) as ei:
        fn(*a, **kw)
    return ei.value.code


# ---------------------------------------------------------------- compiler / lint
def test_compile_emits_six_fields_in_order_and_passes_lint(prompt):
    idx = [prompt.index(f"\n{f}:") if f != FIELDS[0] else prompt.index(f"{f}:") for f in FIELDS]
    assert idx == sorted(idx) and prompt.startswith("subject_definitions:")
    rep = lint_six_field_prompt(prompt)
    assert rep["ok"] and rep["shots"] == 2 and "Audio 1" in rep["labels"]
    assert "No additional non-diegetic music is introduced." in prompt
    assert "[reference generation + audio reuse]" in prompt


def test_compile_is_deterministic():
    assert compile_six_field_prompt(SPEC) == compile_six_field_prompt(copy.deepcopy(SPEC))


def test_missing_and_misordered_and_duplicate_fields(prompt):
    assert code(lint_six_field_prompt, prompt.replace("non_diegetic_music:", "music:")) == "FIELD_MISSING"
    a, b = prompt.index("summary:"), prompt.index("retention_analysis:")
    swapped = prompt[:a] + prompt[b:prompt.index("detailed_description:")] + prompt[a:b] + prompt[prompt.index("detailed_description:"):]
    assert code(lint_six_field_prompt, swapped) == "FIELD_ORDER_OR_DUPLICATE"
    assert code(lint_six_field_prompt, prompt + "\nsummary: again") == "FIELD_ORDER_OR_DUPLICATE"
    assert code(lint_six_field_prompt, "intro\n" + prompt) == "TEXT_BEFORE_FIRST_FIELD"


def test_length_boundary_7000(prompt):
    pad = MAX_PROMPT_CHARS - len(prompt)
    assert pad > 0
    ok = prompt + " " + "x" * (pad - 1)
    assert len(ok) == MAX_PROMPT_CHARS and lint_six_field_prompt(ok)["ok"]
    assert code(lint_six_field_prompt, ok + "x") == "PROMPT_TOO_LONG"


@pytest.mark.parametrize("bad", [None, b"x", 5, ["a"]])
def test_non_string_prompt_rejected(bad):
    assert code(lint_six_field_prompt, bad) == "PROMPT_NOT_STRING"


def test_crlf_and_nul_rejected(prompt):
    assert code(lint_six_field_prompt, prompt.replace("\n", "\r\n")) == "PROMPT_BAD_CHARS"
    assert code(lint_six_field_prompt, prompt + "\x00") == "PROMPT_BAD_CHARS"


def test_undefined_and_out_of_range_labels(prompt):
    assert code(lint_six_field_prompt, prompt.replace("as <Audio 1> continues", "as <Audio 2> continues")) == "LABEL_UNDEFINED"
    assert code(lint_six_field_prompt, prompt.replace("<Subject 3> (S", "<Subject 4> (S", 1).replace("<Picture 3>", "<Picture 10>")) in {"LABEL_OUT_OF_RANGE", "LABEL_UNDEFINED"}
    assert code(lint_six_field_prompt, prompt, picture_count=2) == "LABEL_OUT_OF_RANGE"
    assert code(lint_six_field_prompt, prompt, audio_count=0) == "LABEL_OUT_OF_RANGE"


def test_defined_label_must_be_retained_and_used(prompt):
    lines = prompt.split("\n")
    no_ret = "\n".join(l for l in lines if not l.startswith("<Subject 3>: "))
    assert code(lint_six_field_prompt, no_ret) == "LABEL_NOT_RETAINED"
    s = spec(summary="Two people talk, with <Audio 1> driving speech.")
    s["shots"] = [{"text": "A wide shot where <Subject 1> (S1) speaks <d>[Chinese] 好</d> to <Subject 2> (S2) as <Audio 1> plays."}]
    assert code(compile_six_field_prompt, s) == "LABEL_UNUSED"


def test_retention_must_not_carry_speaker_ids_and_needs_valid_markers(prompt):
    assert code(lint_six_field_prompt, prompt.replace("<Subject 1>: fully_preserved", "<Subject 1> (S1): fully_preserved")) == "RETENTION_HAS_SPEAKER_ID"
    assert code(lint_six_field_prompt, prompt.replace("<Audio 1>: fully_copy", "<Audio 1>: fully_preserved")) == "RETENTION_MARKER_INVALID"
    assert code(lint_six_field_prompt, prompt.replace("<Subject 2>: fully_preserved", "<Subject 2>: fully_copy")) == "RETENTION_MARKER_INVALID"


@pytest.mark.parametrize("marker", ["[单角色]", "[固定镜头]", "[双角色+场景][角色1发声]"])
def test_chinese_internal_markers_leak_blocked(prompt, marker):
    assert code(lint_six_field_prompt, prompt.replace("restrained cinematic look", f"restrained {marker} look")) == "INTERNAL_MARKER_LEAK"


def test_chinese_inside_dialogue_is_allowed(prompt):
    assert "你好" in prompt and lint_six_field_prompt(prompt)["ok"]


@pytest.mark.parametrize("neg", ["Negative prompt: blur", "Do not show any text.", "Avoid watermarks.", "No subtitles appear.",
                                 "Never cut away.", "low quality, bad anatomy", "It must not flicker."])
def test_negative_prompt_language_blocked(prompt, neg):
    assert code(lint_six_field_prompt, prompt.replace("soft practical lighting.", f"soft practical lighting. {neg}")) == "NEGATIVE_PROMPT_LANGUAGE"


def test_shot_numbering_and_timestamps(prompt):
    assert code(lint_six_field_prompt, prompt.replace("[Shot 2] At 00:05.000", "[Shot 3] At 00:05.000")) == "SHOT_NUMBERING"
    assert code(lint_six_field_prompt, prompt.replace("[Shot 2] At 00:05.000, ", "[Shot 2] ")) == "SHOT_TIMESTAMP_MISSING"
    s = spec(shots=SPEC["shots"] + [{"at": "00:04.000", "text": "A wide shot of <Subject 3> and <Subject 1> with <Audio 1>."}])
    assert code(compile_six_field_prompt, s) == "SHOT_TIMESTAMP_NOT_INCREASING"
    assert code(lint_six_field_prompt, prompt.replace("[Shot 1]", "[Shot 0]")) == "SHOT_NUMBERING"


def test_speaker_ids_follow_first_vocal_order():
    s = spec()
    s["shots"][0]["text"] = s["shots"][0]["text"].replace("(S1)", "(S2)")
    s["shots"][1]["text"] = s["shots"][1]["text"].replace("(S2)", "(S1)")
    assert code(compile_six_field_prompt, s) == "SPEAKER_ID_ORDER"


def test_scene_subject_cannot_speak_and_spec_validation():
    s = spec()
    s["subjects"][2]["speaker"] = "S3"
    assert code(compile_six_field_prompt, s) == "SPEC_INVALID"
    assert code(compile_six_field_prompt, spec(summary="ok\nsummary: injected")) == "SPEC_INVALID"
    assert code(compile_six_field_prompt, spec(task_types=["nonsense"])) == "SPEC_INVALID"
    assert code(compile_six_field_prompt, spec(shots=[{"at": "00:01.000", "text": "x"}])) == "SPEC_INVALID"
    assert code(compile_six_field_prompt, spec(subjects=[])) == "SPEC_INVALID"
    bad = spec()
    bad["audios"][0]["relation"] = "fully_preserved"
    assert code(compile_six_field_prompt, bad) == "SPEC_INVALID"
    dup = spec()
    dup["subjects"][1]["n"] = 1
    assert code(compile_six_field_prompt, dup) == "SPEC_INVALID"


def test_scene_definition_with_speaker_id_caught_by_lint(prompt):
    bad = prompt.replace("<Subject 3> is an environment", "<Subject 3> (S3) is an environment")
    assert code(lint_six_field_prompt, bad) == "SCENE_SUBJECT_HAS_SPEAKER_ID"


# ---------------------------------------------------------------- executor
IMGS = ["a1.png", "a2.png", "scene.webp"]


def payload(**kw):
    base = dict(prompt=compile_six_field_prompt(SPEC), images=IMGS, audios=["mix.wav"], length=124)
    base.update(kw)
    return build_ref2va_payload(**base)


def test_payload_uses_native_node_with_dotted_autogrow_keys():
    p = payload()
    nodes = p["prompt"]
    ref = [n for n in nodes.values() if n["class_type"] == "MiniMaxH3ReferenceToVideo"]
    assert len(ref) == 1
    ins = ref[0]["inputs"]
    assert ins["length"] == 124 and ins["width"] == 1344 and ins["ref_image_size"] == "match"
    assert [k for k in ins if k.startswith("ref_images.")] == [f"ref_images.ref_image_{i}" for i in range(3)]
    assert "ref_audios.ref_audio_0" in ins and "ref_videos.ref_video_0" not in ins
    assert nodes[ins["ref_images.ref_image_1"][0]]["inputs"]["image"] == "a2.png"
    assert nodes["109"]["class_type"] == "SaveVideo" and nodes["108"]["inputs"]["fps"] == 24
    assert p["meta"] == {"length": 124, "seconds": 5.167, "images": 3, "videos": 0, "audios": 1, "width": 1344, "height": 768}


def test_video_and_video_audio_pairing_keys():
    spec2 = copy.deepcopy(SPEC)
    spec2["videos"] = [{"n": 1, "role": "the previous unit tail used only for pacing continuity"}]
    spec2["audios"].append({"n": 2, "role": "the soundtrack of <Video 1>, referenced for continuity", "relation": "weak_reference"})
    spec2["shots"][1]["text"] += " The pacing follows <Video 1> and <Audio 2>."
    spec2["summary"] += " <Video 1> gives pacing."
    pr = compile_six_field_prompt(spec2)
    p = build_ref2va_payload(prompt=pr, images=IMGS, videos=["tail.mp4"], video_audios=["tail.wav"], audios=["mix.wav"], length=141)
    ins = p["prompt"]["100"]["inputs"]
    assert "ref_videos.ref_video_0" in ins and "ref_video_audios.ref_video_audio_0" in ins
    assert code(build_ref2va_payload, prompt=pr, images=IMGS, video_audios=["tail.wav"], audios=["mix.wav"]) == "F-001"


@pytest.mark.parametrize("n,ok", [(124, True), (141, True), (294, True), (362, True), (123, False), (125, False),
                                  (22, False), (379, False), (107, False), (124.0, False), (True, False), ("124", False)])
def test_legal_frame_counts(n, ok):
    assert is_legal_frame_count(n) is ok
    if not ok:
        assert code(payload, length=n) == "F-003"


def test_frames_for_seconds():
    assert frames_for_seconds(12) == 294 and frames_for_seconds(5.0) == 124 and frames_for_seconds(1.0) == 124
    assert frames_for_seconds(15.0) == 362
    for bad in (15.1, 0, -1, True, float("nan"), "5"):
        assert code(frames_for_seconds, bad) == "F-003"


def test_slot_limits_and_mixed_total():
    pr = compile_six_field_prompt(SPEC)
    assert code(build_ref2va_payload, prompt=pr, images=[f"i{i}.png" for i in range(10)]) == "F-001"
    assert code(build_ref2va_payload, prompt=pr, images=IMGS, videos=[f"v{i}.mp4" for i in range(4)]) == "F-001"
    assert code(build_ref2va_payload, prompt=pr, images=IMGS, audios=[f"a{i}.wav" for i in range(4)]) == "F-001"
    assert code(build_ref2va_payload, prompt=pr, images=[f"i{i}.png" for i in range(9)],
                videos=[f"v{i}.mp4" for i in range(3)], audios=["a.wav"]) == "F-010"


def test_audio_needs_image_or_video_anchor():
    assert code(build_ref2va_payload, prompt=compile_six_field_prompt(SPEC), audios=["a.wav"]) == "F-005"


@pytest.mark.parametrize("name", ["../a.png", "C:/a.png", "/a.png", "x/../a.png", "a.exe", "a.png ", "", "dir//a.png", ".png.", "a\x00.png", 5, None])
def test_media_names_fail_closed(name):
    assert code(payload, images=[name, "a2.png", "scene.webp"]) == "F-002"


def test_prompt_lint_failure_and_unreferenced_slot():
    assert code(payload, prompt="subject_definitions: only") == "F-006"
    assert code(payload, images=IMGS + ["extra.png"]) == "F-011"


@pytest.mark.parametrize("kw", [dict(width=1000), dict(width=128), dict(height=96), dict(width=3232), dict(width=3200, height=256),
                                dict(width=1344.0), dict(height=True)])
def test_canvas_validation(kw):
    assert code(payload, **kw) == "F-004"


@pytest.mark.parametrize("kw", [dict(seed=True), dict(seed=-1), dict(steps=0), dict(steps=101), dict(ref_image_size="x"),
                                dict(filename_prefix="../x"), dict(filename_prefix="a b"), dict(unet_name="../m.safetensors")])
def test_param_validation(kw):
    assert code(payload, **kw) == "F-009"


def _good_runner(p, part: Path):
    part.write_bytes(b"VIDEO")


def test_run_ok_is_atomic(tmp_path: Path):
    dst = tmp_path / "unit.mp4"
    rep = run_ref2va(payload(), dst, runner=_good_runner)
    assert rep == {"dst": "unit.mp4", "bytes": 5, "length": 124}
    assert [p.name for p in tmp_path.iterdir()] == ["unit.mp4"]


def test_run_fail_closed_paths(tmp_path: Path):
    p = payload()
    assert code(run_ref2va, p, tmp_path / "a.mp4", runner=None) == "F-007"
    assert code(run_ref2va, p, tmp_path / "a.mp4", runner=lambda *_: None) == "F-008"
    assert code(run_ref2va, p, tmp_path / "z.mp4", runner=lambda _p, part: part.write_bytes(b"")) == "F-008"
    assert not (tmp_path / "z.mp4.part").exists() and not (tmp_path / "z.mp4").exists()

    def boom(*_):
        (tmp_path / "b.mp4.part").write_bytes(b"half")
        raise RuntimeError("comfy died")

    assert code(run_ref2va, p, tmp_path / "b.mp4", runner=boom) == "F-012"
    (tmp_path / "c.mp4").write_bytes(b"old")
    assert code(run_ref2va, p, tmp_path / "c.mp4", runner=_good_runner) == "F-013"
    assert (tmp_path / "c.mp4").read_bytes() == b"old"
    assert code(run_ref2va, p, tmp_path / "d.mov", runner=_good_runner) == "F-013"
    assert code(run_ref2va, p, tmp_path / "nodir" / "e.mp4", runner=_good_runner) == "F-013"
    assert sorted(x.name for x in tmp_path.iterdir()) == ["c.mp4"]


def test_run_rejects_malformed_or_tampered_payload(tmp_path: Path):
    assert code(run_ref2va, {}, tmp_path / "a.mp4", runner=_good_runner) == "F-014"
    assert code(run_ref2va, "x", tmp_path / "a.mp4", runner=_good_runner) == "F-014"
    p = payload()
    del p["prompt"]["109"]
    assert code(run_ref2va, p, tmp_path / "a.mp4", runner=_good_runner) == "F-014"
    q = payload()
    q["prompt"]["100"]["inputs"]["length"] = 125
    assert code(run_ref2va, q, tmp_path / "a.mp4", runner=_good_runner) == "F-003"


# ---------------------------------------------------------------- QC
def _unit(i, dur=12.0, **kw):
    s = {"shot_id": f"U{i}", "duration_sec": dur, "render": "ref2va", "internal_shot_count": 4, "vlm_aesthetic_score": 8.0,
         "hand_yolo_anomalies": 0, "has_character": True, "face_similarity": 0.8, "has_dialogue": True,
         "lipsync_error_ms": 40.0, "speaker_on_screen": True}
    s.update(kw)
    return s


def _report(units=None, **over):
    r = {"shots": units or [_unit(i) for i in range(3)],
         "audio": {"tts_engine": "indextts2", "voice_naturalness": 4.3, "loudness_lufs": -14.0},
         "delivery": {"width": 1920, "height": 1080, "fps": 24, "bitrate_kbps": 9000},
         "subtitle_source": "audio_measured"}
    r.update(over)
    return r


def _reasons(rep):
    v = evaluate_aesthetic_qc(rep)
    return v, {x for s in v.failed_shots for x in s["reasons"]} | set(v.reasons)


def test_qc_accepts_ref2va_units_using_internal_shots_for_pacing():
    v, why = _reasons(_report())
    assert v.status == "PASS", why
    assert v.metrics["effective_shot_count"] == 12 and v.metrics["avg_shot_sec"] == 3.0


@pytest.mark.parametrize("dur,bad", [(5.0, False), (15.0, False), (4.9, True), (15.1, True), (0.5, True)])
def test_qc_ref2va_unit_duration_boundaries(dur, bad):
    units = [_unit(0, dur, internal_shot_count=3 if dur < 6 else 5), _unit(1, 12.0), _unit(2, 12.0)]
    _, why = _reasons(_report(units))
    assert ("REF2VA_UNIT_DURATION_OUT_OF_RANGE" in why) is bad


@pytest.mark.parametrize("cnt", [None, 1, 6, True, "3", 3.0, 0, -2])
def test_qc_ref2va_internal_shot_count_must_be_plain_int_2_to_5(cnt):
    u = _unit(0, internal_shot_count=cnt)
    if cnt is None:
        del u["internal_shot_count"]
    _, why = _reasons(_report([u, _unit(1), _unit(2)]))
    assert "REF2VA_INTERNAL_SHOTS_INVALID" in why


def test_qc_old_long_shot_rule_unchanged_for_other_renders():
    u = [_unit(0, 6.1, render="fl2va"), _unit(1), _unit(2)]
    u[0].pop("internal_shot_count")
    _, why = _reasons(_report(u))
    assert "SHOT_TOO_LONG" in why
    _, why2 = _reasons(_report())
    assert "SHOT_TOO_LONG" not in why2


def test_qc_ref2va_slow_internal_pacing_fails_average():
    units = [_unit(i, 15.0, internal_shot_count=2) for i in range(3)]
    _, why = _reasons(_report(units))
    assert "AVG_SHOT_LENGTH_OUT_OF_RANGE" in why


@pytest.mark.parametrize("val", [False, None, "yes", 1, 0])
def test_qc_speaker_on_screen_must_be_true_when_provided(val):
    u = [_unit(0, speaker_on_screen=val), _unit(1), _unit(2)]
    v, why = _reasons(_report(u))
    assert v.status == "FAIL" and "SPEAKER_NOT_ON_SCREEN" in why


def test_qc_speaker_on_screen_required_for_ref2va_dialogue():
    # B3: Ref2VA 對白單元缺 speaker_on_screen 一律 fail-closed（原 B2 為選填）。
    u = [_unit(i) for i in range(3)]
    for x in u:
        del x["speaker_on_screen"]
    v, why = _reasons(_report(u))
    assert v.status == "FAIL" and "SPEAKER_NOT_ON_SCREEN" in why


@pytest.mark.parametrize("val", ["manual", "", None, "AUDIO_MEASURED", "audio_measured ", 1, True])
def test_qc_subtitle_source_must_be_audio_measured(val):
    v, why = _reasons(_report(subtitle_source=val))
    assert v.status == "FAIL" and "SUBTITLE_SOURCE_NOT_MEASURED" in why
    u = [_unit(0, subtitle_source=val), _unit(1), _unit(2)]
    assert "SUBTITLE_SOURCE_NOT_MEASURED" in _reasons(_report(u))[1]


def test_qc_subtitle_source_audio_measured_passes():
    assert _reasons(_report(subtitle_source="audio_measured"))[0].status == "PASS"
    u = [_unit(i, subtitle_source="audio_measured") for i in range(3)]
    r = _report(u)
    del r["subtitle_source"]
    assert _reasons(r)[0].status == "FAIL"  # B3: ref2va 報告缺 subtitle_source -> FAIL
    assert _reasons(_report(u))[0].status == "PASS"


# ---------------------------------------------------------------- cinema post: 0 black border + audio copy
@pytest.fixture
def media(tmp_path: Path) -> Path:
    m = tmp_path / "in.mp4"
    m.write_bytes(b"x")
    return m


def _vf(argv):
    return argv[argv.index("-vf") + 1]


def test_scale_crop_replaces_pad_for_zero_black_border(media, tmp_path):
    vf = _vf(build_cinema_post_argv(media, tmp_path / "o.mp4"))
    assert "force_original_aspect_ratio=increase" in vf and "crop=1920:1080" in vf
    assert "pad=" not in vf and "decrease" not in vf
    assert vf.index("scale=1920:1080") < vf.index("crop=1920:1080")
    vf2 = _vf(build_cinema_post_argv(media, tmp_path / "o.mp4", delivery=DeliverySpec(width=2560, height=1440)))
    assert "crop=2560:1440" in vf2


def test_1872_wide_source_math_has_no_bars():
    # scale-to-cover: 1872x1080 -> height-fit would leave 24px bars; 'increase' scales width to 1920 then crops height
    sw, sh, tw, th = 1872, 1080, 1920, 1080
    k = max(tw / sw, th / sh)
    assert round(sw * k) >= tw and round(sh * k) >= th


def test_audio_copy_is_lossless_and_default_still_aac(media, tmp_path):
    a = build_cinema_post_argv(media, tmp_path / "o.mp4", audio_copy=True)
    assert a[a.index("-c:a") + 1] == "copy" and "-b:a" not in a and "-ar" not in a
    d = build_cinema_post_argv(media, tmp_path / "o.mp4")
    assert d[d.index("-c:a") + 1] == "aac" and "-b:a" in d and d[d.index("-ar") + 1] == "48000"
    for bad in (1, "yes", None):
        with pytest.raises(CinemaPostError):
            build_cinema_post_argv(media, tmp_path / "o.mp4", audio_copy=bad)
