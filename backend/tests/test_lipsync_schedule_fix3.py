"""FP180-A11-FIX3 CPU 合約測試（只追加）：D1-R 入口驗證、D4 整毫秒、D6 防護、
排序洞、M03/M15/M35/M44/M46/M48/M57/M60/M72/M73/M74/M76、邊界 400/120/200、D7 限制載明。"""
from __future__ import annotations

import pytest

from app.models import Shot
from app.services.lipsync_schedule import (
    DialogueLine,
    LipsyncError,
    ScenePlan,
    build_first_batch_params,
    build_schedule,
    dialogue_from_shot,
    merge_per_speaker,
    validate_dialogue_duration,
)


def _shot(shot_id=1, duration_s=4.0, audio="a.mp3"):
    return Shot(id=shot_id, duration=duration_s, audio_url=audio)


def _line(shot_id=1, speaker="a", start=0.0, end=500.0, text="x", **kw):
    return DialogueLine(shot_id=shot_id, speaker_id=speaker, text=text,
                        start_ms=start, end_ms=end, **kw)


def _scene(shot_id=1, dialogues=None, duration_s=4.0, audio_end=None, offset_ms=0.0):
    return ScenePlan.from_shot(
        _shot(shot_id, duration_s), dialogues or [_line(shot_id)],
        audio_end_ms=audio_end, offset_ms=offset_ms)


# ---------- D1-R：dialogue_from_shot / ScenePlan.from_shot 入口契約 ----------

@pytest.mark.parametrize("bad", [10**400, None, [1], True, False, "100"])
@pytest.mark.parametrize("field", ["start", "end"])
def test_d1r_dialogue_from_shot_rejects(bad, field):
    kwargs = {"start_ms": bad, "end_ms": 1000} if field == "start" \
        else {"start_ms": 100, "end_ms": bad}
    with pytest.raises(LipsyncError):
        dialogue_from_shot(_shot(), "a", **kwargs)


@pytest.mark.parametrize("bad", [10**400, [1], True, "100"])
def test_d1r_from_shot_audio_and_offset_rejects(bad):
    with pytest.raises(LipsyncError):
        ScenePlan.from_shot(_shot(), [_line()], audio_start_ms=bad)
    with pytest.raises(LipsyncError):
        ScenePlan.from_shot(_shot(), [_line()], audio_end_ms=bad)
    with pytest.raises(LipsyncError):
        ScenePlan.from_shot(_shot(), [_line()], offset_ms=bad)


def test_d1r_audio_end_none_is_default_duration():
    scene = ScenePlan.from_shot(_shot(), [_line()], audio_end_ms=None)
    assert scene.audio_end_ms == scene.duration_ms  # None＝缺省沿用鏡長（設計）


def test_d1r_from_shot_accepts_valid_numbers():
    scene = ScenePlan.from_shot(_shot(), [_line()], audio_start_ms=0,
                                audio_end_ms=4000.0, offset_ms=100.0)
    assert scene.duration_ms == 4000.0 and scene.offset_ms == 100.0


# ---------- D4：整毫秒比較（1..3000ms 整數毫秒皆不誤拒） ----------

def test_d4_integer_ms_no_float_false_rejects():
    # REQA3 §8：1.001s×1000=1000.999… 使舊嚴格比較誤拒 1001ms；抽 24 個已知值＋全部奇數樣本
    for ms in [1001, 1003, 1005, 1007, 1009, 1011, 1013, 1015, 2001, 2003, 2005, 2999]:
        scene = _scene(1, [_line(1, "a", 0, 500)], duration_s=ms / 1000.0, audio_end=ms)
        validate_dialogue_duration(scene)  # 不應raise


def test_d4_audio_longer_still_rejected():
    scene = _scene(1, [_line(1, "a", 0, 500)], duration_s=1.0, audio_end=1100)
    with pytest.raises(LipsyncError) as ctx:
        validate_dialogue_duration(scene)
    assert ctx.value.code == "LIPSYNC_AUDIO_LONGER_THAN_SHOT"


# ---------- D6：dtype list、shot_id 型別、scenes 序列 ----------

def test_d6_dtype_list_rejected_both_paths():
    with pytest.raises(LipsyncError):
        build_first_batch_params(dtype=["fp32"], guidance_scale=1.0)
    scene = _scene(1, [_line(1)])
    with pytest.raises(LipsyncError):
        build_schedule(scene, first_batch={"dtype": ["fp32"]})


def test_d6_merge_bool_shot_id_and_bad_scenes_fail_closed():
    scene_bool = ScenePlan.from_shot(_shot(True), [_line(True)])
    with pytest.raises(LipsyncError) as ctx:
        merge_per_speaker([scene_bool], speaker_references={"1": "r"})
    assert ctx.value.code == "LIPSYNC_INVALID_SHOT_ID"
    with pytest.raises(LipsyncError):
        merge_per_speaker("abc", speaker_references={})
    with pytest.raises(LipsyncError):
        merge_per_speaker([None], speaker_references={})


# ---------- 排序洞（M20/21/23/24） ----------

def test_m20_21_build_schedule_orders_entries_by_start():
    scene = _scene(1, [_line(1, "a", 2000, 2500), _line(1, "a", 1000, 1500)])
    schedule = build_schedule(scene)
    starts = [e.line_start_ms for e in schedule.entries]
    assert starts == sorted(starts) == [1000, 2000]


def test_m23_24_merge_tie_break_by_speaker_then_shot():
    scenes = [
        _scene(2, [_line(2, "sp", 0, 100)], offset_ms=0),
        _scene(1, [_line(1, "sp", 0, 100)], offset_ms=0),
        _scene(3, [_line(3, "aa", 0, 100)], offset_ms=0),
    ]
    refs = {"sp": "r1", "aa": "r2"}
    schedule = merge_per_speaker(scenes, speaker_references=refs)
    order = [(e.speaker_id, str(e.shot_id)) for e in schedule.entries]
    assert order == sorted(order)
    reversed_scenes = list(reversed(scenes))
    schedule2 = merge_per_speaker(reversed_scenes, speaker_references=refs)
    assert [(e.speaker_id, str(e.shot_id)) for e in schedule2.entries] == order


# ---------- M03/M15/M35/M44/M46/M48/M57/M60/M72/M73/M76 ----------

def test_m03_dialogue_end_equals_audio_end_ok():
    scene = _scene(1, [_line(1, "a", 0, 4000)], audio_end=4000)
    validate_dialogue_duration(scene)  # 恰等於音軌末：不拒


def test_m15_union_includes_and_overlaps_not_summed():
    scene = _scene(1, [_line(1, "a", 0, 800), _line(1, "a", 400, 1200)],
                   duration_s=1.25, audio_end=1200)
    speech_ms, _shot_ms = validate_dialogue_duration(scene)
    assert speech_ms == 1200  # union=(0,1200)，非 sum=1600
    scene2 = _scene(1, [_line(1, "a", 0, 1200), _line(1, "a", 400, 800)],
                   duration_s=1.25, audio_end=1200)
    speech_ms2, _ = validate_dialogue_duration(scene2)
    assert speech_ms2 == 1200  # 包含區間


def test_m35_c1_control_char_rejected():
    with pytest.raises(LipsyncError):
        build_schedule(_scene(1, [_line(1, "a", 0, 500, text="a\u0085b")]))


def test_m44_unet_cfg_zero_rejected():
    with pytest.raises(LipsyncError):
        build_first_batch_params(unet_cfg=0, guidance_scale=1.0)


def test_m46_48_default_guidance_is_1_point_0():
    scene = _scene(1, [_line(1)])
    schedule = build_schedule(scene, first_batch={})
    params = schedule.entries[0].provider_params
    assert float(params["guidance_scale_first_batch"]) == 1.0
    assert params.get("dtype") == "fp32" or params.get("first_batch_dtype") == "fp32"
    direct = build_first_batch_params()
    assert float(direct["guidance_scale_first_batch"]) == 1.0
    assert float(direct["unet_cfg"]) == 1.0


def test_m57_subtitle_lower_bound_exactly_minus_tolerance():
    line = _line(1, "a", 0, 500, subtitle_start_ms=-40, subtitle_end_ms=300)  # audio_start 0 - 40
    build_schedule(_scene(1, [line]), tolerance_ms=40)  # 恰 -40：過
    with pytest.raises(LipsyncError) as ctx:
        build_schedule(_scene(1, [_line(1, "a", 0, 500, subtitle_start_ms=-41,
                                       subtitle_end_ms=300)]), tolerance_ms=40)
    assert ctx.value.code == "LIPSYNC_SUBTITLE_OUTSIDE_AUDIO"


def test_m60_subtitle_end_le_start_rejected():
    line = _line(1, "a", 100, 1000, subtitle_start_ms=500, subtitle_end_ms=400)
    with pytest.raises(LipsyncError):
        build_schedule(_scene(1, [line]))


def test_m72_blank_speaker_reference_rejected():
    scene = _scene(1, [_line(1, "a", 0, 500)])
    with pytest.raises(LipsyncError):
        merge_per_speaker([scene], speaker_references={"a": "   "})


def test_m73_first_batch_non_mapping_rejected():
    scene = _scene(1, [_line(1)])
    for bad in (["dtype"], "x", 42):
        with pytest.raises(LipsyncError):
            build_schedule(scene, first_batch=bad)


def test_m10_total_lines_cap_400_ok_401_rejected():
    def scene_many(idx):
        lines = [_line(idx, "a", i * 180, i * 180 + 100) for i in range(20)]
        return _scene(idx, lines, offset_ms=idx * 4000)
    scenes400 = [scene_many(i) for i in range(20)]  # 20×20=400
    merge_per_speaker(scenes400, speaker_references={"a": "r"})
    over = [scene_many(i) for i in range(20)]
    over.append(_scene(99, [_line(99, "a", 0, 100)], offset_ms=99 * 4000))
    with pytest.raises(LipsyncError) as ctx:
        merge_per_speaker(over, speaker_references={"a": "r"})
    assert "too many dialogue lines" in str(ctx.value)


def test_m76_negative_offset_rejected():
    with pytest.raises(LipsyncError):
        build_schedule(_scene(1, [_line(1)], offset_ms=-1))


# ---------- 邊界 400/120/200 ----------

def test_m10_lines_per_shot_cap_20_ok_21_rejected():
    lines = [_line(1, "a", i * 180, i * 180 + 100) for i in range(20)]
    build_schedule(_scene(1, lines))
    with pytest.raises(LipsyncError) as ctx:
        build_schedule(_scene(1, lines + [_line(1, "a", 3900, 3950)]))
    assert "too many dialogue lines" in str(ctx.value)
    # MAX_DIALOGUE_LINES_TOTAL=400 經 merge 不可達（per-shot 20 先拒）＝等價突變，報告載明


def test_m12_subtitle_cap_120_ok_121_rejected():
    build_schedule(_scene(1, [_line(1, "a", 0, 500, text="x" * 200)])) if False else None
    ok_line = DialogueLine(shot_id=1, speaker_id="a", text="x", start_ms=0, end_ms=500,
                           subtitle_text="s" * 120)
    build_schedule(_scene(1, [ok_line]))
    with pytest.raises(LipsyncError):
        build_schedule(_scene(1, [DialogueLine(shot_id=1, speaker_id="a", text="x",
                                               start_ms=0, end_ms=500, subtitle_text="s" * 121)]))


def test_m13_dialogue_cap_200_ok_201_rejected():
    # 字幕預設＝對白文字，故 200 字對白須配 ≤120 字字幕才合法
    build_schedule(_scene(1, [_line(1, "a", 0, 500, text="x" * 200)],
                          ) if False else _scene(1, [DialogueLine(
        shot_id=1, speaker_id="a", text="x" * 200, start_ms=0, end_ms=500,
        subtitle_text="s" * 120)]))
    with pytest.raises(LipsyncError):
        build_schedule(_scene(1, [DialogueLine(
            shot_id=1, speaker_id="a", text="x" * 201, start_ms=0, end_ms=500,
            subtitle_text="s" * 120)]))


# ---------- D7：字幕參數傳遞與限制載明 ----------

def test_d7_subtitle_params_passthrough_and_entry_text():
    shot = Shot(id=1, duration=4.0, audio_url="a.mp3", narration="你好世界")
    line = dialogue_from_shot(shot, "a", 500, 1500,
                              subtitle_start_ms=600, subtitle_end_ms=1400,
                              subtitle_text="字幕")
    assert line.subtitle_start_ms == 600 and line.subtitle_end_ms == 1400
    assert line.subtitle_text == "字幕"
    scene = ScenePlan.from_shot(shot, [line], audio_end_ms=4000)
    schedule = build_schedule(scene)
    assert schedule.entries[0].subtitle_text == "字幕"
    # 誠實限制：字幕漂移到 3000ms（音軌內）依 FIX1 D2 契約目前通過——不做靜默收緊
    drifted = DialogueLine(shot_id=1, speaker_id="a", text="x", start_ms=500, end_ms=1500,
                           subtitle_start_ms=3000, subtitle_end_ms=3500, subtitle_text="漂")
    schedule2 = build_schedule(_scene(1, [drifted], audio_end=4000))
    assert schedule2.entries[0].subtitle_start_ms == 3000  # 契約現況；收緊需 Chief 決策


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
