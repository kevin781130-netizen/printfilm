"""H3-P1-AVQC｜可機器驗收之短劇審美品質門檻（Aesthetic QC Gate；純 stdlib、fail-closed）。

嚴格執行全部 7 維度工業短劇門檻，任一不達標回 ``status="FAIL"`` 並列出需局部重抽的
``failed_shots`` 與精確原因代碼：
1. 靜圖推拉（Ken Burns）佔比 <= 10%
2. VLM 審美評分（qwen3vl）>= 7.0 且手部 YOLO 異常 == 0
3. 鎖臉相似度 >= 0.60
4. 平均鏡長 2.0–4.0s、單鏡最長 <= 6.0s
5. 有對白鏡口型同步誤差 <= 80ms
6. 聲音自然度 >= 3.5 且嚴禁 SAPI、響度 -14 ± 1 LUFS
7. 成片規格 >= 1080p、>= 24fps、>= 8Mbps
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.services.tts_production_gate import PRODUCTION_PROVIDERS, TtsGateError, assert_no_system_voice

MAX_STILL_RATIO = 0.10
MIN_VLM_AESTHETIC_SCORE = 7.0
MAX_HAND_YOLO_ANOMALIES = 0
MIN_FACE_SIMILARITY = 0.60
MIN_AVG_SHOT_SEC = 2.0
MAX_AVG_SHOT_SEC = 4.0
MAX_SINGLE_SHOT_SEC = 6.0
MAX_LIPSYNC_ERROR_MS = 80.0
MIN_VOICE_NATURALNESS = 3.5
TARGET_LUFS = -14.0
LUFS_TOLERANCE = 1.0
MIN_WIDTH = 1920
MIN_HEIGHT = 1080
MIN_FPS = 24.0
MIN_BITRATE_KBPS = 8000.0

# 嚴格白名單（與 H3-P0-B tts_production_gate.PRODUCTION_PROVIDERS 對齊）；其餘一律 FAIL。
ALLOWED_TTS_ENGINES = frozenset({"indextts2"})  # 基線；實際以 tts_engine_registry 已啟用集合為準
VIDEO_RENDERS = frozenset({"i2v", "fl2va", "ref2va"})
STILL_RENDERS = frozenset({"ken_burns"})
# Ref2VA 原生單元（H3-REF2VA-B2）：單元 5.0–15.0s、單元內自切 2–5 鏡；節奏以「內部鏡數」計。
REF2VA_RENDER = "ref2va"
REF2VA_MIN_UNIT_SEC = 5.0
REF2VA_MAX_UNIT_SEC = 15.0
REF2VA_MIN_INTERNAL_SHOTS = 2
REF2VA_MAX_INTERNAL_SHOTS = 5
REQUIRED_SUBTITLE_SOURCE = "audio_measured"


def _finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _plain_int(val: Any) -> int | None:
    return val if type(val) is int else None


@dataclass(frozen=True)
class AestheticQcVerdict:
    status: str  # "PASS" | "FAIL"
    reasons: tuple[str, ...] = field(default_factory=tuple)
    failed_shots: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reasons": list(self.reasons),
            "failed_shots": list(self.failed_shots),
            "metrics": dict(self.metrics),
        }


def evaluate_aesthetic_qc(
    report: Any, *, allowed_tts_engines: frozenset[str] = PRODUCTION_PROVIDERS,
) -> AestheticQcVerdict:
    """以 fail-closed 語意對短劇成片與分鏡指標做審美 QC 判決。"""
    if not isinstance(report, Mapping):
        return AestheticQcVerdict("FAIL", ("INVALID_REPORT",))

    reasons: list[str] = []
    failed_shots: list[dict[str, Any]] = []

    shots = report.get("shots")
    if type(shots) is not list or not shots:
        return AestheticQcVerdict("FAIL", ("MISSING_SHOTS",))

    total_sec = 0.0
    still_sec = 0.0
    valid_shot_count = 0
    effective_shot_count = 0
    has_ref2va = False

    for idx, shot in enumerate(shots):
        if not isinstance(shot, Mapping):
            failed_shots.append({"shot_id": f"shot_{idx}", "reasons": ["INVALID_SHOT_RECORD"]})
            continue
        sid = str(shot.get("shot_id") or f"shot_{idx}")
        shot_reasons: list[str] = []

        dur = _finite_float(shot.get("duration_sec"))
        if dur is None or dur <= 0:
            shot_reasons.append("INVALID_DURATION")
        else:
            valid_shot_count += 1
            total_sec += dur
            render = shot.get("render")
            if render == REF2VA_RENDER:
                internal = _plain_int(shot.get("internal_shot_count"))
                if not REF2VA_MIN_UNIT_SEC <= dur <= REF2VA_MAX_UNIT_SEC:
                    shot_reasons.append("REF2VA_UNIT_DURATION_OUT_OF_RANGE")
                if internal is None or not REF2VA_MIN_INTERNAL_SHOTS <= internal <= REF2VA_MAX_INTERNAL_SHOTS:
                    shot_reasons.append("REF2VA_INTERNAL_SHOTS_INVALID")
                    effective_shot_count += 1
                else:
                    effective_shot_count += internal
            else:
                effective_shot_count += 1
                if dur > MAX_SINGLE_SHOT_SEC:
                    shot_reasons.append("SHOT_TOO_LONG")
            if type(render) is not str or render not in VIDEO_RENDERS | STILL_RENDERS:
                shot_reasons.append("UNKNOWN_RENDER")
                still_sec += dur  # fail-closed: unknown render counts as still
            elif render in STILL_RENDERS:
                still_sec += dur

        vlm = _finite_float(shot.get("vlm_aesthetic_score"))
        if vlm is None or vlm < MIN_VLM_AESTHETIC_SCORE:
            shot_reasons.append("LOW_VLM_AESTHETIC_SCORE")

        hand_anomalies = _plain_int(shot.get("hand_yolo_anomalies"))
        if hand_anomalies is None or hand_anomalies < 0 or hand_anomalies > MAX_HAND_YOLO_ANOMALIES:
            shot_reasons.append("HAND_YOLO_ANOMALY")

        if shot.get("has_character", True) is not False:
            face_sim = _finite_float(shot.get("face_similarity"))
            if face_sim is None or face_sim < MIN_FACE_SIMILARITY:
                shot_reasons.append("LOW_FACE_SIMILARITY")

        if isinstance(shot, Mapping) and shot.get("render") == REF2VA_RENDER:
            has_ref2va = True
            if shot.get("has_dialogue") is True and shot.get("speaker_on_screen") is not True:
                # Ref2VA 對白單元：缺 speaker_on_screen 或非 True 一律 fail-closed。
                shot_reasons.append("SPEAKER_NOT_ON_SCREEN")
        if "speaker_on_screen" in shot and shot.get("speaker_on_screen") is not True:
            shot_reasons.append("SPEAKER_NOT_ON_SCREEN")
        if "subtitle_source" in shot and shot.get("subtitle_source") != REQUIRED_SUBTITLE_SOURCE:
            shot_reasons.append("SUBTITLE_SOURCE_NOT_MEASURED")

        has_dialogue = shot.get("has_dialogue")
        if type(has_dialogue) is not bool:
            shot_reasons.append("INVALID_HAS_DIALOGUE")
        elif has_dialogue:
            lip_err = _finite_float(shot.get("lipsync_error_ms"))
            if lip_err is None or lip_err < 0 or lip_err > MAX_LIPSYNC_ERROR_MS:
                shot_reasons.append("LIPSYNC_ERROR_EXCEEDED")

        if shot_reasons:
            failed_shots.append({"shot_id": sid, "reasons": shot_reasons})

    if failed_shots:
        reasons.append("SHOT_QC_FAILED")

    still_ratio = (still_sec / total_sec) if total_sec > 0 else 1.0
    avg_shot_sec = (total_sec / effective_shot_count) if effective_shot_count > 0 else 0.0
    if (has_ref2va or "subtitle_source" in report) and report.get("subtitle_source") != REQUIRED_SUBTITLE_SOURCE:
        # 含 Ref2VA 單元的報告必填 subtitle_source="audio_measured"（缺欄 fail-closed）。
        reasons.append("SUBTITLE_SOURCE_NOT_MEASURED")

    if still_ratio > MAX_STILL_RATIO:
        reasons.append("STILL_RATIO_EXCEEDED")
    if not (MIN_AVG_SHOT_SEC <= avg_shot_sec <= MAX_AVG_SHOT_SEC):
        reasons.append("AVG_SHOT_LENGTH_OUT_OF_RANGE")

    # Audio QC
    audio = report.get("audio")
    if not isinstance(audio, Mapping):
        reasons.append("AUDIO_METRICS_MISSING")
    else:
        raw_engine = audio.get("tts_engine")
        tts_engine = raw_engine.strip().lower() if type(raw_engine) is str else ""
        try:
            assert_no_system_voice(tts_engine)
        except TtsGateError:
            tts_engine = ""
        if not tts_engine or tts_engine not in allowed_tts_engines:
            reasons.append("FORBIDDEN_TTS_ENGINE")
        nat = _finite_float(audio.get("voice_naturalness"))
        if nat is None or nat < MIN_VOICE_NATURALNESS:
            reasons.append("LOW_VOICE_NATURALNESS")
        lufs = _finite_float(audio.get("loudness_lufs"))
        if lufs is None or abs(lufs - TARGET_LUFS) > LUFS_TOLERANCE:
            reasons.append("LOUDNESS_OUT_OF_RANGE")

    # Delivery QC
    delivery = report.get("delivery")
    if not isinstance(delivery, Mapping):
        reasons.append("DELIVERY_METRICS_MISSING")
    else:
        w = _plain_int(delivery.get("width"))
        h = _plain_int(delivery.get("height"))
        fps = _finite_float(delivery.get("fps"))
        br = _finite_float(delivery.get("bitrate_kbps"))
        # 橫式 1920x1080 與直式 1080x1920 皆可：短邊 >= 1080 且長邊 >= 1920。
        if w is None or h is None or min(w, h) < MIN_HEIGHT or max(w, h) < MIN_WIDTH:
            reasons.append("RESOLUTION_BELOW_1080P")
        if fps is None or fps < MIN_FPS:
            reasons.append("FPS_BELOW_24")
        if br is None or br < MIN_BITRATE_KBPS:
            reasons.append("BITRATE_BELOW_8MBPS")

    status = "PASS" if not reasons and not failed_shots else "FAIL"
    return AestheticQcVerdict(
        status=status,
        reasons=tuple(dict.fromkeys(reasons)),
        failed_shots=tuple(failed_shots),
        metrics={
            "shot_count": valid_shot_count,
            "effective_shot_count": effective_shot_count,
            "total_sec": round(total_sec, 3),
            "still_sec": round(still_sec, 3),
            "still_ratio": round(still_ratio, 4),
            "avg_shot_sec": round(avg_shot_sec, 3),
        },
    )
