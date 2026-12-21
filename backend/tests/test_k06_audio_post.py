"""K06-B 音訊混音＋字幕引擎測試（純 CPU、零第三方；工單 FILMPRINT-K06-B-AUDIO-SUBTITLE）。

覆蓋：evaluate_gain_db 線性內插/越界/永不拋錯；fade 曲線端點與拒止；Auto-Ducking
（music 被 dialogue 壓低、locked 不變、非 dialogue 區間不變、原 Track 不改動）；
beat grid/snap_to_beat；SRT/VTT 往返（保真度依格式如實断言）；非法時間戳拒止；
shift_subtitles 負時間拒止；SubtitleCue/normalize 驗證。
"""
from __future__ import annotations

import math

import pytest

from app.services.audio_post_engine import (
    AUDIO_TRACK_LOCKED,
    DUCK_ATTACK_SEC,
    DUCK_DB,
    DUCK_RELEASE_SEC,
    AudioPostError,
    SubtitleCue,
    Track,
    apply_auto_ducking,
    compute_beat_grid,
    evaluate_gain_db,
    export_srt,
    export_vtt,
    fade_in,
    fade_out,
    normalize_subtitle_cues,
    parse_srt,
    parse_vtt,
    shift_subtitles,
    snap_to_beat,
)


def _cue(cue_id="c1", start=0, end=1000, text="hello", speaker="", lang=""):
    return SubtitleCue(cue_id=cue_id, start_ms=start, end_ms=end, text=text, speaker=speaker, lang=lang)


# ============================================================ A2 evaluate_gain_db

def test_gain_db_base_volume_only():
    track = Track(id="m1", kind="music", volume_db=-3.5)
    assert evaluate_gain_db(track, 0.0) == -3.5
    assert evaluate_gain_db(track, 999.0) == -3.5


def test_gain_db_linear_interpolation_and_bounds():
    track = Track(id="m1", kind="music", volume_db=0.0,
                  automation=((0.0, 0.0), (2.0, -6.0), (4.0, 0.0)))
    assert evaluate_gain_db(track, 0.0) == 0.0
    assert evaluate_gain_db(track, 1.0) == pytest.approx(-3.0)   # 線性中点
    assert evaluate_gain_db(track, 2.0) == -6.0
    assert evaluate_gain_db(track, 3.0) == pytest.approx(-3.0)
    assert evaluate_gain_db(track, -5.0) == 0.0, "越界持首值"
    assert evaluate_gain_db(track, 100.0) == 0.0, "越界持尾值"
    assert evaluate_gain_db(track, 1.5) == pytest.approx(-4.5)


def test_gain_db_adds_to_volume_db():
    track = Track(id="m1", kind="music", volume_db=-10.0, automation=((0.0, 0.0), (1.0, -6.0)))
    assert evaluate_gain_db(track, 0.5) == pytest.approx(-13.0)


def test_gain_db_never_raises_and_input_unchanged():
    track = Track(id="m1", kind="music", volume_db=-2.0, automation=((0.0, 0.0), (1.0, -6.0)))
    before = track.automation
    for weird in (None, "abc", float("nan"), float("inf"), True, [1, 2], object()):
        result = evaluate_gain_db(track, weird)
        assert isinstance(result, float)
        assert result == pytest.approx(-2.0), f"异常输入 t={weird!r} 应回基准"
    assert track.automation == before, "輸入不可修改"


# ============================================================ A3 fade 曲線

def test_fade_in_endpoints_and_smoothness():
    assert fade_in(0.0, 2.0) == 0.0
    assert fade_in(2.0, 2.0) == 1.0
    assert fade_in(5.0, 2.0) == 1.0, "越界持尾值"
    assert fade_in(1.0, 2.0) == pytest.approx(0.5)  # smoothstep 中点 0.5
    mid_high = fade_in(1.5, 2.0)
    assert 0.5 < mid_high < 1.0, "smoothstep 非線性（前半慢後半快）"


def test_fade_out_endpoints_and_smoothness():
    assert fade_out(2.0, 2.0) == 1.0
    assert fade_out(4.0, 2.0) == 0.0
    assert fade_out(0.0, 2.0) == 1.0, "[duration,2*duration] 之前持 1"
    assert fade_out(100.0, 2.0) == 0.0, "之後持 0"
    assert fade_out(3.0, 2.0) == pytest.approx(0.5)


def test_fade_rejects_bad_units():
    with pytest.raises(AudioPostError):
        fade_in(-0.1, 2.0)
    with pytest.raises(AudioPostError):
        fade_in(1.0, 0.0)
    with pytest.raises(AudioPostError):
        fade_in(1.0, -1.0)
    with pytest.raises(AudioPostError):
        fade_out(-0.1, 2.0)
    with pytest.raises(AudioPostError):
        fade_out(1.0, 0)
    with pytest.raises(AudioPostError):
        fade_in("x", 2.0)


# ============================================================ A4 Auto-Ducking

def test_auto_ducking_ducks_music_within_dialogue():
    music = Track(id="music1", kind="music", volume_db=-4.0)
    dialogue = Track(id="dlg1", kind="dialogue", volume_db=0.0)
    result = apply_auto_ducking([music, dialogue], [(1.0, 3.0)])
    ducked = result[0]
    # dialogue 區间中点：gain = volume_db + DUCK_DB
    assert evaluate_gain_db(ducked, 2.0) == pytest.approx(-4.0 + DUCK_DB)
    # 非 dialogue 區间不变（持首/尾值 0）
    assert evaluate_gain_db(ducked, 0.0) == pytest.approx(-4.0)
    assert evaluate_gain_db(ducked, 10.0) == pytest.approx(-4.0)
    # attack/release 過渡存在（關鍵幀含 0→DUCK_DB 斜率段）
    times = [t for (t, _) in ducked.automation]
    assert 1.0 in times and 3.0 in times
    assert any(t == pytest.approx(1.0 + DUCK_ATTACK_SEC) for t in times)
    assert any(t == pytest.approx(3.0 - DUCK_RELEASE_SEC) for t in times)
    # dialogue 軌本身不变
    assert result[1] is dialogue


def test_auto_ducking_locked_music_unchanged():
    locked_flag = Track(id="music_locked", kind="music", volume_db=-4.0, locked=True)
    locked_id = Track(id=f"music_{AUDIO_TRACK_LOCKED}", kind="music", volume_db=-4.0)
    result = apply_auto_ducking([locked_flag, locked_id], [(1.0, 3.0)])
    assert result[0] is locked_flag, "locked=True 原樣保留（同一實例）"
    assert result[1] is locked_id, "id 含 AUDIO_TRACK_LOCKED 原樣保留"
    assert result[0].automation == () and result[1].automation == ()


def test_auto_ducking_original_tracks_untouched():
    music = Track(id="music1", kind="music", volume_db=-4.0, automation=((0.0, -1.0),))
    original_kf = music.automation
    apply_auto_ducking([music], [(1.0, 2.0)])
    assert music.automation == original_kf, "原 Track 不可改動"
    assert music.volume_db == -4.0


def test_auto_ducking_overlapping_intervals_merged():
    music = Track(id="music1", kind="music", volume_db=0.0)
    result = apply_auto_ducking([music], [(1.0, 2.0), (1.5, 3.0)])
    ducked = result[0]
    # 合併區间 [1,3]：中点 2.0 應為 DUCK_DB（而非兩段 envelope 互扰）
    assert evaluate_gain_db(ducked, 2.0) == pytest.approx(DUCK_DB)
    times = [t for (t, _) in ducked.automation]
    assert times[0] == 1.0 and times[-1] == 3.0


def test_auto_ducking_sub_attack_interval_ducks_and_recovers():
    """K06-D（K06-B QA O1）：< DUCK_ATTACK_SEC 的 dialogue 區間——
    區間內壓低、區間後恢復（原實作 release_start 越界→duck 卡 -6）。"""
    music = Track(id="music1", kind="music", volume_db=0.0, automation=())
    result = apply_auto_ducking([music], [(1.0, 1.03)])
    ducked = result[0]
    assert evaluate_gain_db(ducked, 1.0) == pytest.approx(0.0)
    assert evaluate_gain_db(ducked, 1.02) < 0.0, "區間內必須壓低"
    assert evaluate_gain_db(ducked, 1.05) == pytest.approx(0.0)
    assert evaluate_gain_db(ducked, 1.10) == pytest.approx(0.0)
    assert evaluate_gain_db(ducked, 2.0) == pytest.approx(0.0), "區間後恢復基準（不卡 -6）"
    # 關鍵幀全部 clamp 於 [1.0, 1.03] 且末端回到 (end, 0.0)
    times = [t for (t, _) in ducked.automation]
    assert all(1.0 - 1e-12 <= t <= 1.03 + 1e-12 for t in times)
    assert ducked.automation[-1][0] == pytest.approx(1.03)
    assert ducked.automation[-1][1] == pytest.approx(0.0)


def test_auto_ducking_exactly_50ms_uses_midpoint_branch():
    """K06-FIX-BRIDGE 條件 4（Claude 終審 §3）：恰 50ms 區間（end-start == DUCK_ATTACK_SEC，
    含浮點捨入 1.05-1.0=0.05000000000000004）亦走中點下探——消除 49ms 壓低/50ms 不壓低的不連續。"""
    music = Track(id="music1", kind="music", volume_db=0.0, automation=())
    result = apply_auto_ducking([music], [(1.0, 1.05)])
    ducked = result[0]
    assert evaluate_gain_db(ducked, 1.0) == pytest.approx(0.0)
    assert evaluate_gain_db(ducked, 1.02) < 0.0, "區間內必須壓低（中點下探分支）"
    assert evaluate_gain_db(ducked, 1.05) == pytest.approx(0.0)
    assert evaluate_gain_db(ducked, 2.0) == pytest.approx(0.0)


def test_auto_ducking_rejects_bad_intervals():
    music = Track(id="music1", kind="music")
    with pytest.raises(AudioPostError):
        apply_auto_ducking([music], [(3.0, 1.0)])
    with pytest.raises(AudioPostError):
        apply_auto_ducking([music], [(1.0,)])


# ============================================================ A5 beat grid

def test_compute_beat_grid_basic_and_offset():
    assert compute_beat_grid(120, 0.0, 1.0) == [0.0, 0.5, 1.0]
    beats = compute_beat_grid(60, 1.0, 2.0)
    assert beats[0] == 1.0 and beats[-1] == 3.0 and len(beats) == 3
    assert compute_beat_grid(120, 0.0, 0.4) == [0.0], "duration 内不足一拍"
    with pytest.raises(AudioPostError):
        compute_beat_grid(0, 0.0, 1.0)
    with pytest.raises(AudioPostError):
        compute_beat_grid(120, -1.0, 1.0)
    with pytest.raises(AudioPostError):
        compute_beat_grid(120, 0.0, -1.0)


def test_snap_to_beat_nearest_and_tie():
    track = Track(id="m1", kind="music", bpm=120.0)
    assert snap_to_beat(track, 0.4) == 0.5, "0.4 离 0.5 最近（grid 0,0.5,1.0…）"
    assert snap_to_beat(track, 0.24) == 0.0
    assert snap_to_beat(track, 0.25) == 0.0, "平手取較早者"
    offset_track = Track(id="m2", kind="music", bpm=120.0, beat_offset_sec=0.25)
    assert snap_to_beat(offset_track, 0.75) == pytest.approx(0.75)
    no_bpm = Track(id="m3", kind="music")
    with pytest.raises(AudioPostError) as exc:
        snap_to_beat(no_bpm, 1.0)
    assert exc.value.code == "TRACK_NO_BPM"


# ============================================================ Track 验证

def test_track_validation():
    with pytest.raises(AudioPostError):
        Track(id="t", kind="voice")
    with pytest.raises(TypeError):
        Track(id="", kind="music")
    with pytest.raises(AudioPostError):
        Track(id="t", kind="music", automation=((0.0,),))
    with pytest.raises(AudioPostError):
        Track(id="t", kind="music", bpm=-1.0)
    t = Track(id="t", kind="music", automation=((2.0, -1.0), (0.0, 0.0)))
    assert t.automation == ((0.0, 0.0), (2.0, -1.0)), "建構時排序"


# ============================================================ B 字幕

def test_subtitle_cue_validation():
    cue = _cue(start=100, end=200)
    assert cue.duration_ms == 100
    with pytest.raises(AudioPostError):
        _cue(start=-1, end=100)
    with pytest.raises(AudioPostError):
        _cue(start=100, end=100)
    with pytest.raises(AudioPostError):
        _cue(start=200, end=100)
    with pytest.raises(TypeError):
        SubtitleCue(cue_id="c", start_ms=1.5, end_ms=2, text="x")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        SubtitleCue(cue_id="c", start_ms=True, end_ms=2, text="x")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        SubtitleCue(cue_id=5, start_ms=0, end_ms=1, text="x")  # type: ignore[arg-type]


def test_normalize_subtitle_cues_strict():
    cues = [_cue("a", 0, 100), _cue("b", 100, 200)]
    result = normalize_subtitle_cues(cues)
    assert result == cues and result is not cues, "回傳新列表"
    with pytest.raises(AudioPostError) as exc:
        normalize_subtitle_cues([_cue("b", 100, 200), _cue("a", 0, 100)])
    assert exc.value.code == "SUBTITLE_UNORDERED"
    with pytest.raises(AudioPostError) as exc:
        normalize_subtitle_cues([_cue("a", 0, 150), _cue("b", 100, 200)])
    assert exc.value.code == "SUBTITLE_OVERLAP"


def test_srt_roundtrip_documented_fidelity():
    cues = [_cue("c1", 0, 1500, "第一行\n第二行", speaker="Alice", lang="en"),
            _cue("c2", 1500, 3000, "bye")]
    text = export_srt(cues)
    assert "00:00:00,000 --> 00:00:01,500" in text
    parsed = parse_srt(text)
    assert [(c.start_ms, c.end_ms, c.text) for c in parsed] == \
        [(c.start_ms, c.end_ms, c.text) for c in cues], "時間戳與文字无损"
    assert [c.cue_id for c in parsed] == ["cue1", "cue2"], "SRT cue_id 以序號重生（如實）"
    assert all(c.speaker == "" and c.lang == "" for c in parsed), "SRT speaker/lang 丢弃（如實）"


def test_vtt_roundtrip_full_fidelity():
    cues = [_cue("shot3_c1", 0, 1500, "hello", speaker="Alice", lang="en"),
            _cue("shot3_c2", 1500, 3000, "bye", speaker="Bob")]
    text = export_vtt(cues)
    assert text.startswith("WEBVTT")
    assert "00:00:00.000 --> 00:00:01.500" in text
    assert "<v Alice>hello</v>" in text
    parsed = parse_vtt(text)
    assert [(c.cue_id, c.start_ms, c.end_ms, c.text, c.speaker) for c in parsed] == \
        [(c.cue_id, c.start_ms, c.end_ms, c.text, c.speaker) for c in cues], \
        "VTT cue_id/speaker/時間戳/文字全保留"
    assert all(c.lang == "" for c in parsed), "VTT lang 無 per-cue 標準欄位→丢弃（如實）"


def test_parse_invalid_timestamps_rejected():
    with pytest.raises(AudioPostError):
        parse_srt("1\nnot a timestamp\nhello\n")
    with pytest.raises(AudioPostError):
        parse_vtt("WEBVTT\n\nxx\n")
    with pytest.raises(TypeError):
        parse_srt(123)  # type: ignore[arg-type]


def test_shift_subtitles():
    cues = [_cue("a", 1000, 2000), _cue("b", 2000, 3000)]
    shifted = shift_subtitles(cues, 500)
    assert [(c.start_ms, c.end_ms) for c in shifted] == [(1500, 2500), (2500, 3500)]
    assert shifted[0].cue_id == "a" and shifted[0].text == "hello"
    zero = shift_subtitles(cues, 0)
    assert zero == cues and zero is not cues
    with pytest.raises(AudioPostError):
        shift_subtitles(cues, -1500),  # a.start 1000-1500 < 0
    with pytest.raises(AudioPostError):
        shift_subtitles(cues, "x")  # type: ignore[arg-type]


def test_export_rejects_unsorted_cues():
    with pytest.raises(AudioPostError):
        export_srt([_cue("b", 100, 200), _cue("a", 0, 100)])
    with pytest.raises(AudioPostError):
        export_vtt([_cue("a", 0, 150), _cue("b", 100, 200)])
