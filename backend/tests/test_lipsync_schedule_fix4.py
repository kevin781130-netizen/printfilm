"""FP180-A11-FIX4 CPU 合約測試（只追加）：補 REQA4 指出的存活突變／空洞測試。

每個測試都釘死「錯誤碼」並使用帶 narration 的真實 Shot，避免因其他前置檢查
（例如 narration 空白）而空過。對應：F02/F03/F11、F06、F08、M20、M48、M62(merge)、
M72、M74、M75；M18（speech>duration）為不可達等價突變，不測。
"""
from __future__ import annotations

import math

import pytest

from app.models import Shot
from app.services.lipsync_schedule import (
    DialogueLine,
    LipsyncError,
    ScenePlan,
    build_schedule,
    dialogue_from_shot,
    merge_per_speaker,
    validate_dialogue_duration,
)


def _narr_shot(shot_id=1, narration="你好", overlay=""):
    return Shot(id=shot_id, duration=4.0, audio_url="a.mp3",
                narration=narration, overlay_subtitle=overlay)


def _scene(shot_id, lines, offset_ms=0.0):
    return ScenePlan(shot_id=shot_id, duration_ms=4000.0, audio_start_ms=0.0,
                     audio_end_ms=4000.0, audio_track_id="a.mp3",
                     dialogues=tuple(lines), offset_ms=offset_ms)


def _dl(shot_id=1, speaker="a", start=0.0, end=500.0, **kw):
    return DialogueLine(shot_id=shot_id, speaker_id=speaker, text="x",
                        start_ms=start, end_ms=end, **kw)


def _code(fn, *args, **kwargs):
    with pytest.raises(LipsyncError) as ctx:
        fn(*args, **kwargs)
    return ctx.value.code


NON_FINITE = [float("nan"), float("inf"), -float("inf"), 10 ** 400, -(10 ** 400)]
NON_NUMERIC = [True, False, "100", [1], {"a": 1}]


# ---------- F02/F03/F11：dialogue_from_shot 入口（帶 narration，確實走到數值驗證） ----------

@pytest.mark.parametrize("bad", NON_FINITE)
def test_dfs_start_end_non_finite_code(bad):
    assert _code(dialogue_from_shot, _narr_shot(), "a", bad, 1000) == "LIPSYNC_NON_FINITE"
    assert _code(dialogue_from_shot, _narr_shot(), "a", 0, bad) == "LIPSYNC_NON_FINITE"


@pytest.mark.parametrize("bad", NON_NUMERIC + [None])
def test_dfs_start_end_non_numeric_code(bad):
    assert _code(dialogue_from_shot, _narr_shot(), "a", bad, 1000) == "LIPSYNC_NON_NUMERIC"
    assert _code(dialogue_from_shot, _narr_shot(), "a", 0, bad) == "LIPSYNC_NON_NUMERIC"


@pytest.mark.parametrize("bad", NON_FINITE)
def test_dfs_subtitle_times_non_finite_code(bad):
    assert _code(dialogue_from_shot, _narr_shot(), "a", 0, 1000, subtitle_start_ms=bad) == "LIPSYNC_NON_FINITE"
    assert _code(dialogue_from_shot, _narr_shot(), "a", 0, 1000, subtitle_end_ms=bad) == "LIPSYNC_NON_FINITE"


@pytest.mark.parametrize("bad", NON_NUMERIC)
def test_dfs_subtitle_times_non_numeric_code(bad):
    assert _code(dialogue_from_shot, _narr_shot(), "a", 0, 1000, subtitle_start_ms=bad) == "LIPSYNC_NON_NUMERIC"
    assert _code(dialogue_from_shot, _narr_shot(), "a", 0, 1000, subtitle_end_ms=bad) == "LIPSYNC_NON_NUMERIC"


def test_dfs_valid_numbers_returned_as_floats():
    line = dialogue_from_shot(_narr_shot(), "a", 100, 900, subtitle_start_ms=50, subtitle_end_ms=1000)
    assert (line.start_ms, line.end_ms, line.subtitle_start_ms, line.subtitle_end_ms) == (100.0, 900.0, 50.0, 1000.0)
    assert all(isinstance(v, float) for v in (line.start_ms, line.end_ms, line.subtitle_start_ms, line.subtitle_end_ms))


# ---------- M74：_shot_id 拒 bool／非 str-int／空白 ----------

@pytest.mark.parametrize("bad", [True, False, None, 1.5, [1], {"a": 1}, "", "   "])
def test_shot_id_invalid_rejected_everywhere(bad):
    shot = Shot(id=bad, duration=4.0, audio_url="a.mp3", narration="你好") if not isinstance(bad, (list, dict)) \
        else type("S", (), {"id": bad, "narration": "你好", "overlay_subtitle": ""})()
    assert _code(dialogue_from_shot, shot, "a", 0, 100) == "LIPSYNC_INVALID_SHOT_ID"
    scene = ScenePlan(shot_id=bad, duration_ms=4000.0, audio_start_ms=0.0, audio_end_ms=4000.0,
                      audio_track_id="a.mp3", dialogues=(_dl(shot_id=bad),))
    assert _code(build_schedule, scene) == "LIPSYNC_INVALID_SHOT_ID"
    assert _code(validate_dialogue_duration, scene) == "LIPSYNC_INVALID_SHOT_ID"


# ---------- F08：merge 對 shot_id 型別（含不可雜湊）fail-closed，不洩漏裸 TypeError ----------

@pytest.mark.parametrize("bad", [True, 1.5, None, [1], {"a": 1}])
def test_merge_bad_shot_id_contract_error(bad):
    scene = ScenePlan(shot_id=bad, duration_ms=4000.0, audio_start_ms=0.0, audio_end_ms=4000.0,
                      audio_track_id="a.mp3", dialogues=(_dl(shot_id=bad),))
    assert _code(merge_per_speaker, [scene], speaker_references={"a": "r"}) == "LIPSYNC_INVALID_SHOT_ID"


# ---------- F06：scenes 非序列（含 generator 靜默變空排程的洞） ----------

def test_merge_scenes_must_be_list_or_tuple():
    good = _scene(1, [_dl()])
    refs = {"a": "r"}
    for bad in ("abc", b"abc", None, 5, {"k": good}, {good}, iter([good]), (s for s in [good])):
        assert _code(merge_per_speaker, bad, speaker_references=refs) == "LIPSYNC_INVALID_SCENES"
    assert _code(merge_per_speaker, [None], speaker_references=refs) == "LIPSYNC_INVALID_SCENES"
    assert _code(merge_per_speaker, [good, "x"], speaker_references=refs) == "LIPSYNC_INVALID_SCENES"
    assert len(merge_per_speaker((good,), speaker_references=refs).entries) == 1
    assert len(merge_per_speaker([good], speaker_references=refs).entries) == 1


# ---------- M20：build_schedule 同時刻以 speaker_id 排序（決定性） ----------

def test_build_schedule_tie_break_by_speaker_id():
    for order in (("b", "a", "c"), ("c", "b", "a"), ("a", "c", "b")):
        scene = _scene(1, [_dl(speaker=s, start=0.0, end=500.0) for s in order])
        assert [e.speaker_id for e in build_schedule(scene).entries] == ["a", "b", "c"]


# ---------- M48：輸入鍵（partial mapping）路徑的預設值 ----------

def test_first_batch_partial_input_keys_use_defaults():
    scene = _scene(1, [_dl()])
    p = build_schedule(scene, first_batch={"dtype": "bf16"}).entries[0].provider_params
    assert (p["dtype"], float(p["guidance_scale_first_batch"]), float(p["unet_cfg"])) == ("bf16", 1.0, 1.0)
    assert float(p["first_batch_leading_silence_ms"]) == 0.0 and float(p["preroll_padding_ms"]) == 0.0
    assert float(p["boundary_padding_ms"]) == 0.0
    p = build_schedule(scene, first_batch={"unet_cfg": 2.0}).entries[0].provider_params
    assert (p["dtype"], float(p["guidance_scale_first_batch"]), float(p["unet_cfg"])) == ("fp32", 1.0, 2.0)
    p = build_schedule(scene, first_batch={"guidance_scale": 2.5}).entries[0].provider_params
    assert (p["dtype"], float(p["guidance_scale_first_batch"]), float(p["unet_cfg"])) == ("fp32", 2.5, 1.0)
    p = build_schedule(scene, first_batch={"padding_ms": 80}).entries[0].provider_params
    assert float(p["preroll_padding_ms"]) == float(p["boundary_padding_ms"]) == 80.0
    assert float(p["guidance_scale_first_batch"]) == 1.0
    p = merge_per_speaker([scene], speaker_references={"a": "r"},
                          first_batch={"dtype": "bf16"}).entries[0].provider_params
    assert float(p["guidance_scale_first_batch"]) == 1.0 and p["dtype"] == "bf16"


# ---------- M62（merge 路徑）：字幕起訖／字幕文字獨立並傳遞到 entry ----------

def test_merge_and_build_propagate_independent_subtitle_fields():
    line = _dl(start=100.0, end=600.0, subtitle_text="字幕", subtitle_start_ms=-30.0, subtitle_end_ms=700.0)
    scene = _scene(1, [line])
    for entry in (build_schedule(scene).entries[0],
                  merge_per_speaker([scene], speaker_references={"a": "r"}).entries[0]):
        assert (entry.line_start_ms, entry.line_end_ms) == (100.0, 600.0)
        assert (entry.subtitle_start_ms, entry.subtitle_end_ms) == (-30.0, 700.0)
        assert entry.subtitle_text == "字幕"
    # 缺省＝沿用對白區間與對白文字
    default = _scene(2, [_dl(shot_id=2, start=100.0, end=600.0)])
    for entry in (build_schedule(default).entries[0],
                  merge_per_speaker([default], speaker_references={"a": "r"}).entries[0]):
        assert (entry.subtitle_start_ms, entry.subtitle_end_ms) == (100.0, 600.0) and entry.subtitle_text == "x"


# ---------- M72：speaker_references 鍵／值檢查（含錯誤碼） ----------

@pytest.mark.parametrize("bad_key", [" a", "a ", "\ta", "", "  ", 5, None])
def test_references_bad_keys_rejected(bad_key):
    scene = _scene(1, [_dl()])
    assert _code(merge_per_speaker, [scene], speaker_references={bad_key: "r"}) == "LIPSYNC_INVALID_REFERENCES"


@pytest.mark.parametrize("bad_value", ["", "   ", None, 5, ["r"]])
def test_references_bad_values_rejected(bad_value):
    scene = _scene(1, [_dl()])
    assert _code(merge_per_speaker, [scene], speaker_references={"a": bad_value}) == "LIPSYNC_MISSING_SPEAKER_REFERENCE"


def test_references_non_mapping_and_missing_speaker():
    scene = _scene(1, [_dl()])
    for bad in (["a"], "a", 5):
        assert _code(merge_per_speaker, [scene], speaker_references=bad) == "LIPSYNC_INVALID_REFERENCES"
    assert _code(merge_per_speaker, [scene], speaker_references={"zzz": "r"}) == "LIPSYNC_MISSING_SPEAKER_REFERENCE"


# ---------- M75：validate_dialogue_duration 使用預設 40ms 容差（字幕 −30 過、−41 拒） ----------

def test_validate_dialogue_duration_uses_default_tolerance():
    ok = _scene(1, [_dl(start=100.0, end=600.0, subtitle_start_ms=-30.0, subtitle_end_ms=700.0)])
    speech_ms, shot_ms = validate_dialogue_duration(ok)
    assert (speech_ms, shot_ms) == (500.0, 4000.0)
    edge = _scene(1, [_dl(start=100.0, end=600.0, subtitle_start_ms=-40.0, subtitle_end_ms=4040.0)])
    assert validate_dialogue_duration(edge) == (500.0, 4000.0)
    bad = _scene(1, [_dl(start=100.0, end=600.0, subtitle_start_ms=-41.0, subtitle_end_ms=700.0)])
    assert _code(validate_dialogue_duration, bad) == "LIPSYNC_SUBTITLE_OUTSIDE_AUDIO"
    bad_end = _scene(1, [_dl(start=100.0, end=600.0, subtitle_start_ms=0.0, subtitle_end_ms=4041.0)])
    assert _code(validate_dialogue_duration, bad_end) == "LIPSYNC_SUBTITLE_OUTSIDE_AUDIO"
    assert math.isclose(speech_ms, 500.0)


# ---------- 輸出鍵 mapping 分支（含至少一個輸出專屬鍵）：驗證不可被輸入鍵路徑遮蔽 ----------

def _fb(mapping):
    return build_schedule(_scene(1, [_dl()]), first_batch=mapping)


@pytest.mark.parametrize("extra", [{"dtype": "fp16"}, {"dtype": ["fp32"]}, {"dtype": None}, {"dtype": "FP32"}])
def test_output_key_mapping_bad_dtype_rejected(extra):
    assert _code(_fb, {"preroll_padding_ms": 0.0, **extra}) == "LIPSYNC_INVALID_FIRST_BATCH"


@pytest.mark.parametrize("bad", [0, 0.0])
def test_output_key_mapping_unet_cfg_and_guidance_must_be_positive(bad):
    assert _code(_fb, {"boundary_padding_ms": 0.0, "unet_cfg": bad}) == "LIPSYNC_INVALID_FIRST_BATCH"
    assert _code(_fb, {"guidance_scale_first_batch": bad}) == "LIPSYNC_INVALID_GUIDANCE_SCALE"


def test_output_key_mapping_negative_values_rejected():
    assert _code(_fb, {"boundary_padding_ms": 0.0, "unet_cfg": -1}) == "LIPSYNC_NEGATIVE"
    assert _code(_fb, {"guidance_scale_first_batch": -1}) == "LIPSYNC_NEGATIVE"


def test_output_key_mapping_missing_fields_filled_with_defaults():
    p = _fb({"guidance_scale_first_batch": 2.0}).entries[0].provider_params
    assert float(p["guidance_scale_first_batch"]) == 2.0
    assert (p["dtype"], float(p["unet_cfg"])) == ("fp32", 1.0)
    assert float(p["first_batch_leading_silence_ms"]) == float(p["preroll_padding_ms"]) == float(p["boundary_padding_ms"]) == 0.0
    full = _fb({"first_batch_leading_silence_ms": 10.0, "preroll_padding_ms": 20.0, "boundary_padding_ms": 30.0,
                "guidance_scale_first_batch": 1.5, "dtype": "bf16", "unet_cfg": 3.0}).entries[0].provider_params
    assert [full[k] for k in ("first_batch_leading_silence_ms", "preroll_padding_ms", "boundary_padding_ms",
                              "guidance_scale_first_batch", "dtype", "unet_cfg")] == [10.0, 20.0, 30.0, 1.5, "bf16", 3.0]
    assert set(_fb({}).entries[0].provider_params) == set(full)  # 三種路徑鍵集合一致
    q = _fb({"preroll_padding_ms": 20.0}).entries[0].provider_params  # 不含 guidance／dtype／unet_cfg
    assert (float(q["guidance_scale_first_batch"]), q["dtype"], float(q["unet_cfg"])) == (1.0, "fp32", 1.0)
    assert float(q["preroll_padding_ms"]) == 20.0 and float(q["boundary_padding_ms"]) == 0.0
    for ambiguous in ({"dtype": "bf16"}, {"unet_cfg": 2.0}, {"dtype": "bf16", "unet_cfg": 2.0}):
        r = _fb(ambiguous).entries[0].provider_params  # 輸入／輸出兩鍵集共有的鍵不得回半套參數
        assert float(r["guidance_scale_first_batch"]) == 1.0 and set(r) == set(full)


def test_empty_first_batch_defaults_exact():
    p = _fb({}).entries[0].provider_params
    assert (float(p["guidance_scale_first_batch"]), p["dtype"], float(p["unet_cfg"])) == (1.0, "fp32", 1.0)
    assert float(p["first_batch_leading_silence_ms"]) == float(p["preroll_padding_ms"]) == float(p["boundary_padding_ms"]) == 0.0


# ---------- speaker_id 前後空白（行內，非 references） ----------

@pytest.mark.parametrize("speaker", [" a", "a ", "\ta"])
def test_dialogue_speaker_id_whitespace_rejected(speaker):
    scene = _scene(1, [_dl(speaker=speaker)])
    assert _code(build_schedule, scene) in ("LIPSYNC_INVALID_SPEAKER_ID", "LIPSYNC_CONTROL_OR_ZERO_WIDTH")
    assert _code(build_schedule, _scene(1, [_dl(speaker=" a ")])) == "LIPSYNC_INVALID_SPEAKER_ID"
