"""MV 前置作業：人聲偵測、歌詞對齊、鏡頭規劃（純函式，無需實際音檔/ffmpeg）。
"""
from __future__ import annotations

import math
from typing import Any


class MvPreproductionError(ValueError):
    """穩定錯誤碼（``CODE: message``）；REST/MCP 各自映射。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


MAX_ESTIMATED_SHOTS = 5000


def estimated_shot_count(duration_sec: float, bpm: float) -> int:
    """每拍一鏡的預估鏡數（duration_sec*bpm/60 向上取整）。"""
    return math.ceil((duration_sec * bpm) / 60.0)


def detect_vocal_segments(rms_curve: list[float], frame_ms: int = 100, threshold: float = 0.05) -> dict[str, Any]:
    """依 RMS 曲線切分 vocal 與 instrumental 區間；非法輸入 fail-closed 回空。"""
    if not isinstance(rms_curve, list) or len(rms_curve) == 0:
        return {"vocal": [], "instrumental": []}
    if frame_ms <= 0 or threshold < 0:
        return {"vocal": [], "instrumental": []}
    vocal: list[dict[str, float]] = []
    instrumental: list[dict[str, float]] = []
    start = 0
    in_vocal = rms_curve[0] >= threshold
    for i, v in enumerate(rms_curve[1:], 1):
        is_vocal = v >= threshold
        if is_vocal != in_vocal:
            t0 = start * frame_ms / 1000.0
            t1 = i * frame_ms / 1000.0
            (vocal if in_vocal else instrumental).append({"start_sec": t0, "end_sec": t1})
            start = i
            in_vocal = is_vocal
    t0 = start * frame_ms / 1000.0
    t1 = len(rms_curve) * frame_ms / 1000.0
    (vocal if in_vocal else instrumental).append({"start_sec": t0, "end_sec": t1})
    return {"vocal": vocal, "instrumental": instrumental}


def align_lyrics_no_overlap(lyrics: list[str], vocal_segments: list[dict[str, float]], total_duration_sec: float) -> list[dict[str, float]]:
    """歌詞時間對齊：嚴格均分時間窗，相鄰兩句 end_sec <= next.start_sec，絕不重疊。"""
    if not lyrics or not vocal_segments or total_duration_sec <= 0:
        return []
    n = len(lyrics)
    window = total_duration_sec / n
    cues: list[dict[str, float]] = []
    for i, text in enumerate(lyrics):
        start_sec = i * window
        end_sec = min(start_sec + window, total_duration_sec)
        cues.append({"index": i + 1, "text": text, "start_sec": start_sec, "end_sec": end_sec})
    return cues


def plan_mv_shots(duration_sec: float, bpm: float, lyric_cues: list[dict[str, float]], vocal_segments: list[dict[str, float]], character_ids: list[str]) -> dict[str, Any]:
    """依 BPM 拍點與主歌/間奏切鏡，強制 audio_track_mode='original_music_only' 與每鏡出場 character_ids。"""
    if duration_sec <= 0 or bpm <= 0:
        return {"audio_track_mode": "original_music_only", "shots": [], "bpm": bpm}
    # R2 (P2-1)：產出前即拒——預估鏡數超過上限（資源耗盡防護）。
    est = estimated_shot_count(duration_sec, bpm)
    if est > MAX_ESTIMATED_SHOTS:
        raise MvPreproductionError(
            "TOO_MANY_SHOTS",
            f"estimated shots {est} exceeds cap {MAX_ESTIMATED_SHOTS}")
    shots: list[dict[str, Any]] = []
    beat_sec = 60.0 / bpm
    t = 0.0
    shot_index = 1
    chars = character_ids or []
    while t < duration_sec:
        end_sec = min(t + beat_sec, duration_sec)
        chars_for_shot = chars[:2] if chars else []
        shots.append({
            "shot_id": shot_index,
            "start_sec": round(t, 3),
            "end_sec": round(end_sec, 3),
            "character_ids": list(chars_for_shot),
            "audio_track_mode": "original_music_only",
        })
        shot_index += 1
        t = end_sec
    return {"audio_track_mode": "original_music_only", "shots": shots, "bpm": bpm}
