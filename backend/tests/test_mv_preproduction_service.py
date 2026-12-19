"""mv_preproduction_service 單元測試：人聲偵測、歌詞對齊（無重疊）、MV 鏡頭規劃。
"""
from app.services.mv_preproduction_service import (
    align_lyrics_no_overlap,
    detect_vocal_segments,
    plan_mv_shots,
)


def test_detect_vocal_segments_basic():
    rms = [0.01, 0.02, 0.8, 0.9, 0.01, 0.02, 0.85]
    r = detect_vocal_segments(rms, frame_ms=100, threshold=0.05)
    assert len(r["vocal"]) >= 1
    assert r["vocal"][0]["start_sec"] < r["vocal"][0]["end_sec"]


def test_detect_vocal_segments_illegal_input():
    assert detect_vocal_segments([], 100, 0.05) == {"vocal": [], "instrumental": []}
    assert detect_vocal_segments("not a list", 100, 0.05) == {"vocal": [], "instrumental": []}
    assert detect_vocal_segments([0.1], 0, 0.05) == {"vocal": [], "instrumental": []}


def test_align_lyrics_no_overlap_strict():
    lyrics = ["第一句", "第二句", "第三句"]
    vs = [{"start_sec": 0.0, "end_sec": 3.0}]
    cues = align_lyrics_no_overlap(lyrics, vs, 3.0)
    assert len(cues) == 3
    for i in range(len(cues) - 1):
        assert cues[i]["end_sec"] <= cues[i + 1]["start_sec"], f"overlap at {i}: {cues[i]} vs {cues[i+1]}"
    assert cues[0]["start_sec"] == 0.0
    assert cues[-1]["end_sec"] == 3.0


def test_align_lyrics_empty():
    assert align_lyrics_no_overlap([], [{"start_sec": 0.0, "end_sec": 1.0}], 1.0) == []
    assert align_lyrics_no_overlap(["a"], [], 1.0) == []
    assert align_lyrics_no_overlap(["a"], [{"start_sec": 0.0, "end_sec": 1.0}], 0.0) == []


def test_plan_mv_shots_original_music_only():
    r = plan_mv_shots(6.0, 120.0, [{"index": 1, "text": "a", "start_sec": 0.0, "end_sec": 1.0}], [], ["c1", "c2"])
    assert r["audio_track_mode"] == "original_music_only"
    assert r["bpm"] == 120.0
    assert len(r["shots"]) >= 1
    for s in r["shots"]:
        assert s["audio_track_mode"] == "original_music_only"
        assert "character_ids" in s
        assert s["start_sec"] < s["end_sec"]


def test_plan_mv_shots_illegal_input():
    r = plan_mv_shots(0.0, 120.0, [], [], [])
    assert r["audio_track_mode"] == "original_music_only"
    assert r["shots"] == []
