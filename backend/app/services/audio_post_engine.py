"""K06-B｜音訊混音計畫引擎＋字幕引擎（二合一；純 Python 標準庫，零新第三方依賴）。

工單 FILMPRINT-K06-B-AUDIO-SUBTITLE（Flint 1.1 派工；R2/L2；純 CPU）。
慣例對齊：local_tts_asr.py 之 SubtitleCue（整數毫秒、TypeError/ValueError）與
SRT 格式（index → 時間戳 → 文字）為**唯讀參考**——本檔為獨立新引擎，不 import、
不修改該檔；timeline_engine.py（K06-A）為禁讀禁碰，本檔未引用。

A. 音訊混音計畫引擎：
- ``Track``（frozen dataclass）：id／kind ∈ {dialogue, music, sfx}／volume_db／
  automation keyframes（(t_sec, gain_db) 有序 tuple）／locked／bpm／beat_offset_sec。
- ``evaluate_gain_db(track, t_sec)``：**volume_db 為基準**，automation 關鍵幀線性內插
  （兩點之間線性、越界持首/尾值）後**疊加**；永不修改輸入、**永不拋錯**。
- ``fade_in``／``fade_out``：smoothstep 曲線；負 t 與 duration<=0 拒止。
- ``apply_auto_ducking``：依 dialogue 區間為 music 生成 ducking 關鍵幀
  （``DUCK_DB``=-6.0，attack/release=``DUCK_ATTACK_SEC``/``DUCK_RELEASE_SEC``=0.05s）；
  **回傳新 Track 列表、不改動原 Track**；locked（locked=True 或 id 含
  ``AUDIO_TRACK_LOCKED``）原樣保留（同一實例）。
- ``compute_beat_grid``／``snap_to_beat``：beat 時間 = offset_sec + k×60/bpm（BPM 語意；詳見 ``compute_beat_grid`` docstring 之偏差說明）；snap 回傳最近 beat。

B. 字幕引擎：
- ``SubtitleCue``（cue_id／start_ms／end_ms／text／speaker／lang；0 <= start_ms < end_ms）。
- ``normalize_subtitle_cues``：**嚴格**——輸入必須已按 start_ms 排序且互不重疊，
  否則拒止（SUBTITLE_UNORDERED／SUBTITLE_OVERLAP）；回傳新列表。
- ``export_srt``／``parse_srt``／``export_vtt``／``parse_vtt``：往返保真度**依格式而異**
  （如實、測試断言）：
  - **VTT**＝全保真：cue_id（WebVTT identifier 行）＋speaker（``<v …>`` voice span）＋
    時間戳＋text；**lang 無 per-cue 標準欄位→丢弃**（如實）。
  - **SRT**＝降保真（業界現實）：僅時間戳＋text；cue_id 以序號重生為 ``cue{i}``、
    speaker／lang 丢弃（如實）。
- ``shift_subtitles``：平移全部時間戳；平移後任一 start_ms < 0 → 拒止。

錯誤型別：``AudioPostError(ValueError)``（帶 ``code``）；型別錯誤拋 ``TypeError``
（工單「raise ValueError/TypeError」語意）。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# 常數（工單建議值）
# ---------------------------------------------------------------------------

AUDIO_TRACK_KINDS: Tuple[str, ...] = ("dialogue", "music", "sfx")
AUDIO_TRACK_LOCKED = "AUDIO_TRACK_LOCKED"  # id 含此字串→不可被自動 ducking 修改
DUCK_DB = -6.0
DUCK_ATTACK_SEC = 0.05
DUCK_RELEASE_SEC = 0.05

_TIME_EPS = 1e-9


class AudioPostError(ValueError):
    """音訊/字幕引擎操作失敗；``code`` 為穩定錯誤碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _require_real(value: Any, what: str, code: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AudioPostError(code, f"{what} 必須是實數（得到 {type(value).__name__}）")
    num = float(value)
    if not math.isfinite(num):
        raise AudioPostError(code, f"{what} 必須是有限數值（得到 {value!r}）")
    return num


def _require_int(value: Any, what: str, code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AudioPostError(code, f"{what} 必須是整數（得到 {type(value).__name__}）")
    return value


def _smoothstep(x: float) -> float:
    """0→1 平滑曲線（x 已 clamp 到 [0,1]）：3x²−2x³。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return x * x * (3.0 - 2.0 * x)


# ---------------------------------------------------------------------------
# A1. Track（frozen；automation 為有序 (t_sec, gain_db) tuple）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Track:
    """音訊軌（不可變）。automation 關鍵幀在建構時排序驗證；evaluate 端另做防御。"""

    id: str
    kind: str
    volume_db: float = 0.0
    automation: Tuple[Tuple[float, float], ...] = ()
    locked: bool = False
    bpm: Optional[float] = None
    beat_offset_sec: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise TypeError("Track.id 必須是非空字串")
        if self.kind not in AUDIO_TRACK_KINDS:
            raise AudioPostError("TRACK_INVALID_KIND",
                                 f"kind 必須是 {AUDIO_TRACK_KINDS}（得到 {self.kind!r}）")
        object.__setattr__(self, "volume_db", _require_real(self.volume_db, "volume_db", "TRACK_INVALID_VOLUME"))
        automation: List[Tuple[float, float]] = []
        for entry in self.automation or ():
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                raise AudioPostError("TRACK_INVALID_AUTOMATION", f"keyframe 必須是 (t_sec, gain_db) 對（得到 {entry!r}）")
            automation.append((_require_real(entry[0], "keyframe t_sec", "TRACK_INVALID_AUTOMATION"),
                               _require_real(entry[1], "keyframe gain_db", "TRACK_INVALID_AUTOMATION")))
        automation.sort(key=lambda pair: pair[0])
        object.__setattr__(self, "automation", tuple(automation))
        object.__setattr__(self, "locked", bool(self.locked))
        if self.bpm is not None:
            object.__setattr__(self, "bpm", _require_real(self.bpm, "bpm", "TRACK_INVALID_BPM"))
            if float(self.bpm) <= 0:
                raise AudioPostError("TRACK_INVALID_BPM", f"bpm 必須 > 0（得到 {self.bpm!r}）")
        object.__setattr__(self, "beat_offset_sec",
                           _require_real(self.beat_offset_sec, "beat_offset_sec", "TRACK_INVALID_BEAT_OFFSET"))


def _duck_locked(track: Track) -> bool:
    """locked=True 或 id 含 AUDIO_TRACK_LOCKED → 不可被自動 ducking 修改。"""
    return bool(track.locked) or AUDIO_TRACK_LOCKED in track.id


# ---------------------------------------------------------------------------
# A2. evaluate_gain_db（永不拋錯）
# ---------------------------------------------------------------------------


def evaluate_gain_db(track: Track, t_sec: Any) -> float:
    """``volume_db`` 為基準＋automation 線性內插（越界持首/尾值）；**永不修改輸入、永不拋錯**。

    防御：t_sec 非數值/非有限→回傳 volume_db；automation 异常条目已於建構時过滤，
    此處再包一層防御（任何例外→volume_db）。
    """
    try:
        if isinstance(t_sec, bool) or not isinstance(t_sec, (int, float)):
            return float(track.volume_db)
        t = float(t_sec)
        if not math.isfinite(t):
            return float(track.volume_db)
        points = track.automation
        if not points:
            return float(track.volume_db)
        if t <= points[0][0]:
            offset = points[0][1]
        elif t >= points[-1][0]:
            offset = points[-1][1]
        else:
            offset = points[-1][1]  # default
            for (t1, g1), (t2, g2) in zip(points, points[1:]):
                if t1 <= t <= t2:
                    span = t2 - t1
                    offset = g1 if span <= _TIME_EPS else g1 + (g2 - g1) * (t - t1) / span
                    break
        return float(track.volume_db) + float(offset)
    except Exception:  # 永不拋錯（工單要求）
        return float(getattr(track, "volume_db", 0.0))


# ---------------------------------------------------------------------------
# A3. Fade 曲線（smoothstep；單位驗證）
# ---------------------------------------------------------------------------


def fade_in(t_sec: Any, duration_sec: Any) -> float:
    """[0, duration] 從 0 平滑到 1（smoothstep）。負 t 或 duration<=0 拒止。"""
    t = _require_real(t_sec, "t_sec", "INVALID_FADE_TIME")
    duration = _require_real(duration_sec, "duration_sec", "INVALID_FADE_DURATION")
    if t < 0.0:
        raise AudioPostError("INVALID_FADE_TIME", f"t_sec 不可為負（得到 {t_sec!r}）")
    if duration <= 0.0:
        raise AudioPostError("INVALID_FADE_DURATION", f"duration_sec 必須 > 0（得到 {duration_sec!r}）")
    return _smoothstep(t / duration)


def fade_out(t_sec: Any, duration_sec: Any) -> float:
    """[duration, 2*duration] 從 1 平滑到 0（smoothstep）。負 t 或 duration<=0 拒止。"""
    t = _require_real(t_sec, "t_sec", "INVALID_FADE_TIME")
    duration = _require_real(duration_sec, "duration_sec", "INVALID_FADE_DURATION")
    if t < 0.0:
        raise AudioPostError("INVALID_FADE_TIME", f"t_sec 不可為負（得到 {t_sec!r}）")
    if duration <= 0.0:
        raise AudioPostError("INVALID_FADE_DURATION", f"duration_sec 必須 > 0（得到 {duration_sec!r}）")
    return 1.0 - _smoothstep((t - duration) / duration)


# ---------------------------------------------------------------------------
# A4. Auto-Ducking
# ---------------------------------------------------------------------------


def _merge_intervals(intervals: Sequence[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """排序＋合併重疊/相接區間（確定性 envelope 的基礎；裁決如實）。"""
    validated: List[Tuple[float, float]] = []
    for item in intervals:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise AudioPostError("INVALID_DUCK_INTERVAL", f"dialogue 區間必須是 (start_sec, end_sec) 對（得到 {item!r}）")
        start = _require_real(item[0], "interval start_sec", "INVALID_DUCK_INTERVAL")
        end = _require_real(item[1], "interval end_sec", "INVALID_DUCK_INTERVAL")
        if end <= start:
            raise AudioPostError("INVALID_DUCK_INTERVAL", f"interval 必須 start < end（得到 {item!r}）")
        validated.append((start, end))
    validated.sort(key=lambda pair: pair[0])
    merged: List[Tuple[float, float]] = []
    for start, end in validated:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _duck_keyframes(start: float, end: float) -> List[Tuple[float, float]]:
    """单个 dialogue 區间的 ducking envelope：0 → DUCK_DB（attack）→ 保持 → 0（release）。

    K06-D 修（K06-B QA O1）：原實作 ``release_start = max(start+attack, end-release)``
    可能 > end，導致 sub-attack 區間（end-start < DUCK_ATTACK_SEC）產生越界關鍵幀、
    duck 卡在 -6 不釋放。修訂：
    - 所有關鍵幀時間嚴格 clamp 於 [start, end]；
    - sub-attack 區間改中點下探 [(start,0), (mid,DUCK_DB), (end,0)]，mid=(start+end)/2；
    - 正常區間保留 attack/release ramp，同時間去重（duck 值優先）；
    - 末端保證回到 (end, 0.0)。K06-FIX-BRIDGE 條件 4 把門檻改 <=＋eps 後，恰 50ms 區間
      走中點下探分支，正常分支（>50ms）的 duck 不再與 end 碰撞（碰撞恢復代碼保留為防御）。
    """
    if end - start <= DUCK_ATTACK_SEC + _TIME_EPS:
        # K06-FIX-BRIDGE 條件 4（Claude 終審 §3）：門檻改 <=＋epsilon——恰 50ms 區間
        # （浮點捨入可能落在兩側）亦走中點下探，消除 49ms 壓低/50ms 不壓低的不連續。
        mid = (start + end) / 2.0
        return [(start, 0.0), (mid, DUCK_DB), (end, 0.0)]
    attack_end = min(start + DUCK_ATTACK_SEC, end)
    release_start = min(max(start + DUCK_ATTACK_SEC, end - DUCK_RELEASE_SEC), end)
    raw = [(start, 0.0), (attack_end, DUCK_DB), (release_start, DUCK_DB), (end, 0.0)]
    out: List[Tuple[float, float]] = []
    for t, g in raw:
        t = min(max(t, start), end)  # 嚴格 clamp
        if out and abs(out[-1][0] - t) <= _TIME_EPS:
            if g == DUCK_DB and out[-1][1] != DUCK_DB:
                out[-1] = (t, DUCK_DB)  # 同時間去重：duck 值優先
            continue
        out.append((t, g))
    if out[-1][0] >= end - _TIME_EPS:
        if out[-1][1] != 0.0:
            out[-1] = (end, 0.0)  # 末端保證回到 (end, 0.0)（恢復優先於 collision duck）
    else:
        out.append((end, 0.0))
    return out


def apply_auto_ducking(tracks: Iterable[Track],
                       dialogue_intervals: Sequence[Tuple[float, float]]) -> List[Track]:
    """依 dialogue 區間為 music 軌生成 ducking attenuation 關鍵幀。

    - **回傳新 Track 列表；原 Track 一律不改動**（frozen dataclass，天然不可變）。
    - locked（``locked=True`` 或 id 含 ``AUDIO_TRACK_LOCKED``）→ **原樣保留**（同一實例）。
    - 非 music（dialogue/sfx）→ 原樣保留。
    - 重疊/相接 dialogue 區間先合併再包络（裁決如實）。
    - music 既有 automation 與 ducking 關鍵幀排序合併；**同 t_sec 時 ducking 值優先**。
    """
    intervals = _merge_intervals(dialogue_intervals)
    result: List[Track] = []
    for track in tracks:
        if not isinstance(track, Track):
            raise TypeError(f"tracks 元素必須是 Track（得到 {type(track).__name__}）")
        if track.kind != "music" or _duck_locked(track):
            result.append(track)
            continue
        duck_kf: List[Tuple[float, float]] = []
        for start, end in intervals:
            duck_kf.extend(_duck_keyframes(start, end))
        # 合併既有 automation 與 ducking（同 t ducking 優先）
        combined = {t: g for (t, g) in track.automation}
        for t, g in duck_kf:
            combined[t] = g
        merged = tuple(sorted(combined.items(), key=lambda pair: pair[0]))
        result.append(Track(id=track.id, kind=track.kind, volume_db=track.volume_db,
                            automation=merged, locked=track.locked,
                            bpm=track.bpm, beat_offset_sec=track.beat_offset_sec))
    return result


# ---------------------------------------------------------------------------
# A5. BPM / Beat Grid
# ---------------------------------------------------------------------------


def compute_beat_grid(bpm: Any, offset_sec: Any, duration_sec: Any) -> List[float]:
    """beat 時間 = offset_sec + k×60/bpm（k=0,1,…），含 [offset, offset+duration] 闭区间。

    **偏差揭露（如實）**：工單压缩公式作「k/bpm」；依 BPM（beats per minute）語意
    实作 k×60/bpm（拍间隔 60/bpm 秒；120bpm→每 0.5s 一拍）。字面 k/bpm 在 120bpm
    意味 120 拍/秒（拍间隔 1/bpm 秒），音乐上不合理——若 Chief/Flint 坚持字面公式请回示。
    """
    rate = _require_real(bpm, "bpm", "INVALID_BPM")
    if rate <= 0:
        raise AudioPostError("INVALID_BPM", f"bpm 必須 > 0（得到 {bpm!r}）")
    offset = _require_real(offset_sec, "offset_sec", "INVALID_BEAT_OFFSET")
    duration = _require_real(duration_sec, "duration_sec", "INVALID_BEAT_DURATION")
    if offset < 0:
        raise AudioPostError("INVALID_BEAT_OFFSET", f"offset_sec 不可為負（得到 {offset_sec!r}）")
    if duration < 0:
        raise AudioPostError("INVALID_BEAT_DURATION", f"duration_sec 不可為負（得到 {duration_sec!r}）")
    beats: List[float] = []
    k = 0
    while True:
        t = offset + k * 60.0 / rate
        if t > offset + duration + _TIME_EPS:
            break
        beats.append(t)
        k += 1
        if k > 1_000_000:  # 防御性上限（防呆，非語意）
            break
    return beats


def snap_to_beat(track: Track, t_sec: Any) -> float:
    """离 t_sec 最近的 beat 時間（track.bpm 必要；平手取較早者；公式同 compute_beat_grid）。"""
    if not isinstance(track, Track):
        raise TypeError(f"track 必須是 Track（得到 {type(track).__name__}）")
    if track.bpm is None:
        raise AudioPostError("TRACK_NO_BPM", f"track {track.id!r} 未设 bpm，無法 snap")
    t = _require_real(t_sec, "t_sec", "INVALID_BEAT_SNAP_TIME")
    offset = track.beat_offset_sec
    rate = float(track.bpm)
    k_lo = int(math.floor((t - offset) * rate / 60.0)) - 1
    candidates = [offset + k * 60.0 / rate for k in range(max(0, k_lo), k_lo + 4)]
    return min(candidates, key=lambda beat: (abs(beat - t), beat))


# ---------------------------------------------------------------------------
# B. 字幕引擎
# ---------------------------------------------------------------------------

_SRT_TS_RE = re.compile(
    r"^(\d{2,}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2,}):(\d{2}):(\d{2}),(\d{3})$")
_VTT_TS_RE = re.compile(
    r"^(\d{2,}):(\d{2}):(\d{2})\.(\d{3})\s*-->\s*(\d{2,}):(\d{2}):(\d{2})\.(\d{3})$")
_VOICE_RE = re.compile(r"^<v\s+([^>]*)>(.*)$")


def _ms_to_srt_time(ms: int) -> str:
    hours, rem = divmod(ms, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _ms_to_vtt_time(ms: int) -> str:
    return _ms_to_srt_time(ms).replace(",", ".")


def _groups_to_ms(groups: Sequence[str]) -> int:
    return ((int(groups[0]) * 60 + int(groups[1])) * 60 + int(groups[2])) * 1000 + int(groups[3])


@dataclass(frozen=True)
class SubtitleCue:
    """字幕 cue（慣例對齊 local_tts_asr：整數毫秒；型別错議 TypeError、值违规 AudioPostError）。"""

    cue_id: str
    start_ms: int
    end_ms: int
    text: str
    speaker: str = ""
    lang: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.cue_id, str):
            raise TypeError("cue_id 必須是字串")
        if not isinstance(self.text, str):
            raise TypeError("text 必須是字串")
        if not isinstance(self.speaker, str):
            raise TypeError("speaker 必須是字串")
        if not isinstance(self.lang, str):
            raise TypeError("lang 必須是字串")
        if isinstance(self.start_ms, bool) or not isinstance(self.start_ms, int):
            raise TypeError("start_ms 必須是整數毫秒")
        if isinstance(self.end_ms, bool) or not isinstance(self.end_ms, int):
            raise TypeError("end_ms 必須是整數毫秒")
        if self.start_ms < 0:
            raise AudioPostError("INVALID_CUE_TIME", f"start_ms 不可為負（得到 {self.start_ms}）")
        if self.end_ms < 0:
            raise AudioPostError("INVALID_CUE_TIME", f"end_ms 不可為負（得到 {self.end_ms}）")
        if self.end_ms <= self.start_ms:
            raise AudioPostError("INVALID_CUE_TIME",
                                 f"end_ms 必須 > start_ms（得到 {self.start_ms}..{self.end_ms}）")

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


def normalize_subtitle_cues(cues: Iterable[SubtitleCue]) -> List[SubtitleCue]:
    """嚴格驗證：輸入必須已按 start_ms 排序且互不重疊；回傳新列表。

    拒止碼：SUBTITLE_UNORDERED（乱序）、SUBTITLE_OVERLAP（重叠）。
    """
    items = list(cues)
    for cue in items:
        if not isinstance(cue, SubtitleCue):
            raise TypeError(f"cues 元素必須是 SubtitleCue（得到 {type(cue).__name__}）")
    for prev, nxt in zip(items, items[1:]):
        if nxt.start_ms < prev.start_ms:
            raise AudioPostError("SUBTITLE_UNORDERED",
                                 f"cue {nxt.cue_id!r}（start={nxt.start_ms}）早於前cue {prev.cue_id!r}"
                                 f"（start={prev.start_ms}）；必須按 start_ms 排序")
        if nxt.start_ms < prev.end_ms:
            raise AudioPostError("SUBTITLE_OVERLAP",
                                 f"cue {nxt.cue_id!r} 與 {prev.cue_id!r} 重疊"
                                 f"（{prev.start_ms}..{prev.end_ms} vs {nxt.start_ms}..{nxt.end_ms}）")
    return list(items)


def _validate_cue_times_srt(start_ms: int, end_ms: int) -> None:
    if start_ms < 0 or end_ms <= start_ms:
        raise AudioPostError("INVALID_CUE_TIME", f"SRT 時間非法：{start_ms}..{end_ms}")


def export_srt(cues: Iterable[SubtitleCue]) -> str:
    """標準 SRT（index → HH:MM:SS,mmm --> HH:MM:SS,mmm → text）。

    **降保真（如實）**：SRT 無 per-cue id/speaker/lang 欄位→cue_id 以序號重生（parse 端
    ``cue{i}``）、speaker／lang 丢弃。测试断言此文档化行为。
    """
    items = normalize_subtitle_cues(cues)
    blocks: List[str] = []
    for index, cue in enumerate(items, start=1):
        blocks.append(f"{index}\n{_ms_to_srt_time(cue.start_ms)} --> {_ms_to_srt_time(cue.end_ms)}\n{cue.text}")
    return "\n\n".join(blocks) + "\n" if blocks else ""


def parse_srt(text: str) -> List[SubtitleCue]:
    """解析標準 SRT。cue_id 重生為 ``cue{i}``（序號）；speaker／lang 為空（如實）。"""
    if not isinstance(text, str):
        raise TypeError("text 必須是字串")
    cues: List[SubtitleCue] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for block in re.split(r"\n\s*\n", normalized.strip()):
        if not block.strip():
            continue
        lines = block.split("\n")
        index_line: Optional[int] = None
        if re.fullmatch(r"\d+", lines[0].strip()):
            index_line = int(lines[0].strip())
            lines = lines[1:]
        if not lines:
            raise AudioPostError("INVALID_SRT", f"缺時間戳行：{block!r}")
        m = _SRT_TS_RE.fullmatch(lines[0].strip())
        if not m:
            raise AudioPostError("INVALID_SRT", f"時間戳格式非法：{lines[0]!r}")
        start_ms = _groups_to_ms(m.groups()[:4])
        end_ms = _groups_to_ms(m.groups()[4:])
        body = "\n".join(lines[1:])
        cue_id = f"cue{index_line}" if index_line is not None else f"cue{len(cues) + 1}"
        cues.append(SubtitleCue(cue_id=cue_id, start_ms=start_ms, end_ms=end_ms, text=body))
    return cues


def export_vtt(cues: Iterable[SubtitleCue]) -> str:
    """WebVTT（cue_id identifier 行＋``<v speaker>`` voice span＋HH:MM:SS.mmm 時間戳）。

    **全保真（如實）**：cue_id／speaker／時間戳／text 往返保留；**lang 無 per-cue 標準
    欄位→丢弃**（測試断言）。
    """
    items = normalize_subtitle_cues(cues)
    blocks: List[str] = ["WEBVTT"]
    for cue in items:
        lines: List[str] = []
        if cue.cue_id:
            lines.append(cue.cue_id)
        lines.append(f"{_ms_to_vtt_time(cue.start_ms)} --> {_ms_to_vtt_time(cue.end_ms)}")
        text_line = f"<v {cue.speaker}>{cue.text}</v>" if cue.speaker else cue.text
        lines.append(text_line)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n" if len(blocks) > 1 else "WEBVTT\n"


def parse_vtt(text: str) -> List[SubtitleCue]:
    """解析 WebVTT：跳过 WEBVTT header 块；cue identifier 行→cue_id；``<v …>``→speaker。"""
    if not isinstance(text, str):
        raise TypeError("text 必須是字串")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", normalized.strip())
    cues: List[SubtitleCue] = []
    seq = 0
    for block in blocks:
        if not block.strip():
            continue
        first = block.split("\n")[0].strip()
        if first == "WEBVTT" or first.startswith(("WEBVTT ", "kind:", "lang:", "NOTE")):
            continue
        lines = block.split("\n")
        cue_id: Optional[str] = None
        if len(lines) > 1 and not _VTT_TS_RE.fullmatch(lines[0].strip()):
            cue_id = lines[0].strip()
            lines = lines[1:]
        if not lines:
            raise AudioPostError("INVALID_VTT", f"缺時間戳行：{block!r}")
        m = _VTT_TS_RE.fullmatch(lines[0].strip())
        if not m:
            raise AudioPostError("INVALID_VTT", f"時間戳格式非法：{lines[0]!r}")
        start_ms = _groups_to_ms(m.groups()[:4])
        end_ms = _groups_to_ms(m.groups()[4:])
        seq += 1
        body_lines = lines[1:]
        speaker = ""
        if body_lines:
            first_body = body_lines[0].strip()
            vm = _VOICE_RE.fullmatch(first_body)
            if vm:
                speaker = vm.group(1).strip()
                rest = vm.group(2)
                rest = rest[: -len("</v>")] if rest.endswith("</v>") else rest
                body_lines = [rest] + body_lines[1:]
        text = "\n".join(body_lines)
        cues.append(SubtitleCue(cue_id=cue_id or f"vtt{seq}", start_ms=start_ms, end_ms=end_ms,
                                text=text, speaker=speaker))
    return cues


def shift_subtitles(cues: Iterable[SubtitleCue], offset_ms: Any) -> List[SubtitleCue]:
    """平移全部時間戳 offset_ms；平移後任一 start_ms < 0 → 拒止（ValueError 族）。"""
    offset = _require_int(offset_ms, "offset_ms", "INVALID_SHIFT_OFFSET")
    items = normalize_subtitle_cues(cues)
    shifted: List[SubtitleCue] = []
    for cue in items:
        start = cue.start_ms + offset
        if start < 0:
            raise AudioPostError("INVALID_SHIFT_RESULT",
                                 f"cue {cue.cue_id!r} 平移後 start_ms={start} < 0；拒止")
        shifted.append(SubtitleCue(cue_id=cue.cue_id, start_ms=start,
                                   end_ms=cue.end_ms + offset, text=cue.text,
                                   speaker=cue.speaker, lang=cue.lang))
    return shifted


__all__ = [
    "AUDIO_TRACK_KINDS",
    "AUDIO_TRACK_LOCKED",
    "AudioPostError",
    "DUCK_ATTACK_SEC",
    "DUCK_DB",
    "DUCK_RELEASE_SEC",
    "SubtitleCue",
    "Track",
    "apply_auto_ducking",
    "compute_beat_grid",
    "evaluate_gain_db",
    "export_srt",
    "export_vtt",
    "fade_in",
    "fade_out",
    "normalize_subtitle_cues",
    "parse_srt",
    "parse_vtt",
    "shift_subtitles",
    "snap_to_beat",
]
