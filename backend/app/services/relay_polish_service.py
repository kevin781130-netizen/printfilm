"""接力色彩穩定＋段首殘音清理（純參數與時長計算，不實際跑 ffmpeg/cv2）。

移植自 relay_color.py / story_audio_overlap.py / longstory_audio.py 的
純函式邏輯：色彩校準收斂、接縫重疊 120ms 三次曲線合併、段首
殘音偵測（A 類大聲前導 / B 類氣聲前導）。所有輸入非法時
fail-closed 回傳身份/None，不拋例外。
"""
from __future__ import annotations

from typing import Any

# --- Colour calibration parameters (relay_color.py) ---
STORY_GAIN = (0.65, 1.35)
PRESENTER_GAIN = (0.85, 1.15)
STORY_OFFSET = 45.0
PRESENTER_OFFSET = 30.0
STORY_SLOPE = (0.75, 1.25)
PRESENTER_SLOPE = (0.92, 1.08)
STORY_MAX_CHANGE = 28.0
PRESENTER_MAX_CHANGE = 18.0
MIN_STD = 15.0
RESIDUAL_THR = 12.0
KEEP_MEAN_MIN = 0.30
KEEP_COUNT_MIN = 300

# --- Seam overlap audio (story_audio_overlap.py) ---
HEAD_TAIL_MS = 120          # 5760 samples @48k
SAMPLE_RATE = 48000

# --- Head fragment cleanup (longstory_audio.py) ---
FRAME_MS = 50
LOUD = 0.10
QUIET = 0.10
SPEECH = 0.30
PREROLL_CEIL = 0.30
MIN_GAP_MS = 250
MAX_ONLINE_MS = 600
MIN_PREROLL_MS = 250
MAX_PREROLL_MS = 1000


def colour_gain_offset(
    *,
    gain_raw: float,
    offset_raw: float,
    x_std: float,
    x_endpoints: tuple[float, float],
    strategy: str = "presenter",
) -> tuple[float, float]:
    """把 fit_background 算出的斜率/截距收斂到安全範圍；偏色過大或
    結構變動時回傳 identity (1.0, 0.0)，不修改畫面。"""
    if x_std < MIN_STD:
        return (1.0, 0.0)
    low, high = (STORY_GAIN if strategy == "story" else PRESENTER_GAIN)
    limit = STORY_OFFSET if strategy == "story" else PRESENTER_OFFSET
    floor, ceil = (STORY_SLOPE if strategy == "story" else PRESENTER_SLOPE)
    max_change = STORY_MAX_CHANGE if strategy == "story" else PRESENTER_MAX_CHANGE
    fitted_change = max(abs((gain_raw - 1.0) * e + offset_raw) for e in x_endpoints)
    if not (low < gain_raw < high and fitted_change < limit):
        return (1.0, 0.0)
    gain = float(max(floor, min(ceil, gain_raw)))
    change = max(abs((gain - 1.0) * e + offset_raw) for e in x_endpoints)
    amount = min(1.0, max_change / max(change, 1e-6))
    gain = 1.0 + (gain - 1.0) * amount
    offset = float(offset_raw) * amount
    return (gain, offset)


def mix_context_tail(previous: list[float], context: list[float]) -> list[float]:
    """兩段代表同一個縫前時間；120ms 三次曲線合併，不改變時間軸。"""
    count = min(len(previous), len(context), HEAD_TAIL_MS * SAMPLE_RATE // 1000)
    if count <= 0:
        return list(previous)
    tail = previous[-count:]
    head = context[-count:]
    weights = [t * t * (3 - 2 * t) for t in (i / (count - 1) if count > 1 else 0.0 for i in range(count))]
    merged = [t2 * (1.0 - w) + h * w for t2, h, w in zip(tail, head, weights)]
    return previous[:-count] + merged if count < len(previous) else merged


def _loud_fragment(env: list[float], peak: float) -> tuple[float, float] | None:
    """A 類：短促起音(>=LOUD) + >=250ms 靜音 + 後面有台詞。"""
    loud = [e > peak * LOUD for e in env]
    quiet = [e < peak * QUIET for e in env]
    if not (loud[0] or any(loud[1:3])):
        return None
    start = next((i for i in range(3) if loud[i]), 0)
    index = start
    online_ms = 0
    while index < len(env) and loud[index]:
        online_ms += FRAME_MS
        index += 1
    if online_ms == 0 or online_ms > MAX_ONLINE_MS:
        return None
    onset_end = index * FRAME_MS / 1000.0
    gap_ms = 0
    while index < len(env) and quiet[index]:
        gap_ms += FRAME_MS
        index += 1
    if gap_ms < MIN_GAP_MS or index >= len(env):
        return None
    if not any(e > peak * LOUD for e in env[index:]):
        return None
    return (onset_end, index * FRAME_MS / 1000.0)


def detect_head_fragment(envelope: list[float], peak: float) -> dict[str, Any] | None:
    """純函式：從 50ms 包絡偵測段首殘音；沒殘音回傳 None。"""
    if peak <= 0 or not envelope or len(envelope) < 8:
        return None
    loud = _loud_fragment(envelope, peak)
    if loud is not None:
        onset_end, end = loud
        return {"kind": "voice", "onset_end": onset_end, "end": end}
    # B 類氣聲簡化版：整段輕微前導 + 台詞前明顯安靜
    threshold = peak * SPEECH
    start = None
    for i in range(len(envelope) - 1):
        if envelope[i] >= threshold and envelope[i + 1] >= threshold:
            start = i
            break
    if start is None:
        return None
    start_ms = start * FRAME_MS
    if start_ms < MIN_PREROLL_MS or start_ms > MAX_PREROLL_MS:
        return None
    if max(envelope[:start]) > peak * PREROLL_CEIL:
        return None
    body = envelope[: max(0, start - 2)]
    if not body or max(body) <= peak * 0.01:
        return None
    quiet_run = longest = 0
    for value in envelope[:start]:
        if value < peak * QUIET:
            quiet_run += FRAME_MS
            longest = max(longest, quiet_run)
        else:
            quiet_run = 0
    if longest < MIN_GAP_MS:
        return None
    return {"kind": "hiss", "onset_end": start_ms / 1000.0, "end": start_ms / 1000.0}
