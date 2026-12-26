"""K06-A｜Frame-Accurate 時間軸引擎（純 Python 標準庫＋fractions.Fraction，零新第三方依賴）。

設計原則（工單 FILMPRINT-K06-A-TIMELINE-ENGINE）：
- **整數 frame＋有理數 FPS**：所有 clip 位置與長度嚴格以整數 frame 儲存；秒數與 timecode
  經 ``Fraction`` 精確換算（24/1、25/1、30/1、24000/1001＝23.976、30000/1001＝29.97），
  非整數 FPS 長序列**零累積漂移**（有理數算術，無浮點累加）。
- **多軌與鎖定軌保護**：video／dialogue／music／sfx／subtitle；鎖定軌（``locked=True``）
  對任何新增／剪輯／刪除／移動一律拒止 ``TRACK_LOCKED``。
- **專業剪輯操作**：add_clip／cut_clip（原位刪除留空）／split_clip（指定 frame 拆兩段）／
  trim_clip（調整 in/out）／ripple_delete（刪除＋左移後續未鎖定 clip）／
  slide_clip（移動＋防重疊 ``CLIP_OVERLAP``）。
- **確定性 Undo/Redo＋digest**：快照堆疊（拒止操作不入堆疊）；``compute_timeline_digest()``
  ＝canonical JSON（sort_keys／compact／ASCII）SHA-256，與插入順序无关。
- 純函式核心、不修改既有模組（audio_driven_timeline.py 為毫秒級旁白佈局規劃，不同域，
  本檔為全新獨立引擎，未重複開發、未依賴 production_*/director_core/*）。

Timecode 慣例（如實）：**non-drop-frame**，FF 欄以 ``nominal_tc_fps = floor(fps + 1/2)``
為每 timecode 秒之 frame 數（24000/1001→24、30000/1001→30、整數 FPS→其值）；小時欄
不進位（>23 時繼續計算，供長序列）；``frames_from_timecode`` 為精確反函式（roundtrip）。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import warnings
from copy import deepcopy
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any, Dict, List, Optional

TRACK_TYPES: tuple[str, ...] = ("video", "dialogue", "music", "sfx", "subtitle")

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
_TIMECODE_RE = re.compile(r"^(\d+):(\d{2}):(\d{2}):(\d{2})$")


class TimelineError(ValueError):
    """時間軸操作失敗；``code`` 為穩定錯誤碼（TRACK_LOCKED／CLIP_OVERLAP／…）。"""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


def _check_id(value: Any, what: str, code: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise TimelineError(code, f"{what} 必須符合 [A-Za-z0-9][A-Za-z0-9_.-]{{0,63}}（得到 {value!r}）")
    return value


def _check_int(value: Any, what: str, code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TimelineError(code, f"{what} 必須是整數（得到 {type(value).__name__}）")
    return value


# ---------------------------------------------------------------------------
# Timebase：整數 frame＋有理數 FPS
# ---------------------------------------------------------------------------


class Timebase:
    """有理數 FPS 時間基。``Timebase(24000, 1001)``＝23.976fps；``Timebase(30)``＝30fps。

    所有換算走 ``Fraction`` 精確算術：``frames_to_seconds`` 回傳精確有理數（非浮點近似）。
    """

    def __init__(self, fps_num: int, fps_den: int = 1) -> None:
        n = _check_int(fps_num, "fps_num", "INVALID_TIMEBASE")
        d = _check_int(fps_den, "fps_den", "INVALID_TIMEBASE")
        if n <= 0 or d <= 0:
            raise TimelineError("INVALID_TIMEBASE", f"fps 必須為正有理數（得到 {n}/{d}）")
        self.fps = Fraction(n, d)
        # 归一到最简分数存储（48/2 → 24/1）：等价 timebase 相等、digest 一致
        self.fps_num = self.fps.numerator
        self.fps_den = self.fps.denominator

    @property
    def seconds_per_frame(self) -> Fraction:
        return Fraction(self.fps_den, self.fps_num)

    @property
    def nominal_tc_fps(self) -> int:
        """timecode FF 欄之每 timecode 秒 frame 數（non-drop-frame 慣例）。"""
        return int(self.fps + Fraction(1, 2))

    def frames_to_seconds(self, frames: int) -> Fraction:
        """整數 frame → **精確有理數秒**（零漂移核心）。"""
        f = _check_int(frames, "frames", "INVALID_FRAME")
        if f < 0:
            raise TimelineError("INVALID_FRAME", f"frames 不可為負（得到 {f}）")
        return Fraction(f * self.fps_den, self.fps_num)

    def frames_to_seconds_float(self, frames: int) -> float:
        """整數 frame → float 秒（僅供顯示/比較容差用途；精確值用 frames_to_seconds）。"""
        return float(self.frames_to_seconds(frames))

    def seconds_to_frames(self, seconds: Any, *, mode: str = "floor") -> int:
        """有理數/整數秒 → 整數 frame（mode: floor|round|ceil；精確算術後取整）。

        K06-FIX-BRIDGE 條件 3：float 輸入觸發 UserWarning（二進位近似 → ±1 frame 捨入風險，
        Claude 終審實測約 46% 邊界少一幀）；**回傳值行為不變**——精確值請使用 Fraction。
        """
        if isinstance(seconds, bool):
            raise TimelineError("INVALID_SECONDS", "seconds 不可為 bool")
        if isinstance(seconds, float):
            warnings.warn("float 秒轉換可能有 ±1 frame 捨入風險；精確值請使用 Fraction",
                          UserWarning, stacklevel=2)
        try:
            value = seconds if isinstance(seconds, Fraction) else Fraction(seconds)
        except (TypeError, ValueError):
            raise TimelineError("INVALID_SECONDS", f"seconds 必須是有理數（得到 {seconds!r}）") from None
        if value < 0:
            raise TimelineError("INVALID_SECONDS", f"seconds 不可為負（得到 {seconds}）")
        raw = value * self.fps  # Fraction 精確
        if mode == "floor":
            return math.floor(raw)
        if mode == "round":
            return math.floor(raw + Fraction(1, 2))  # half-up
        if mode == "ceil":
            return math.ceil(raw)
        raise TimelineError("INVALID_ROUND_MODE", f"mode 必須是 floor|round|ceil（得到 {mode!r}）")

    def timecode(self, frames: int) -> str:
        """整數 frame → ``HH:MM:SS:FF``（non-drop-frame；小時欄可 >23）。"""
        f = _check_int(frames, "frames", "INVALID_FRAME")
        if f < 0:
            raise TimelineError("INVALID_FRAME", f"frames 不可為負（得到 {f}）")
        tc = self.nominal_tc_fps
        ff = f % tc
        total_seconds = f // tc
        return f"{total_seconds // 3600:02d}:{(total_seconds // 60) % 60:02d}:{total_seconds % 60:02d}:{ff:02d}"

    def frames_from_timecode(self, timecode: str) -> int:
        """``HH:MM:SS:FF`` → 整數 frame（精確反函式；roundtrip 恒等）。"""
        m = _TIMECODE_RE.fullmatch(str(timecode).strip()) if isinstance(timecode, str) else None
        if not m:
            raise TimelineError("INVALID_TIMECODE", f"timecode 格式必須為 HH:MM:SS:FF（得到 {timecode!r}）")
        hh, mm, ss, ff = (int(g) for g in m.groups())
        tc = self.nominal_tc_fps
        if mm > 59 or ss > 59 or ff >= tc:
            raise TimelineError("INVALID_TIMECODE",
                                f"timecode 欄位超range（mm/ss≤59、ff<{tc}；得到 {timecode!r}）")
        return (hh * 3600 + mm * 60 + ss) * tc + ff

    def __eq__(self, other: Any) -> bool:
        return isinstance(other, Timebase) and self.fps_num == other.fps_num and self.fps_den == other.fps_den

    def __hash__(self) -> int:
        return hash((self.fps_num, self.fps_den))

    def __repr__(self) -> str:
        return f"Timebase({self.fps_num}/{self.fps_den})"


# ---------------------------------------------------------------------------
# Track / Clip
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Track:
    track_id: str
    track_type: str
    locked: bool = False


@dataclass(frozen=True)
class Clip:
    """不可變 clip；所有修改經 ``replace`` 产生新实例（快照/undo 安全）。

    不变量：``duration_frames > 0``；``source_out_frame`` 给定时
    ``duration_frames == source_out_frame - source_in_frame``。
    """

    clip_id: str
    track_id: str
    start_frame: int
    duration_frames: int
    source_in_frame: int = 0
    source_out_frame: Optional[int] = None
    name: str = ""

    @property
    def end_frame(self) -> int:
        return self.start_frame + self.duration_frames

    def to_dict(self) -> dict[str, Any]:
        return {
            "clip_id": self.clip_id,
            "track_id": self.track_id,
            "start_frame": self.start_frame,
            "duration_frames": self.duration_frames,
            "source_in_frame": self.source_in_frame,
            "source_out_frame": self.source_out_frame,
            "name": self.name,
        }


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------


class Timeline:
    """Frame-accurate 多軌時間軸（確定性 undo/redo＋digest）。"""

    def __init__(self, timebase: Timebase, *, name: str = "timeline") -> None:
        if not isinstance(timebase, Timebase):
            raise TimelineError("INVALID_TIMEBASE", "timebase 必須是 Timebase 实例")
        self._timebase = timebase
        self._name = str(name)
        self._tracks: Dict[str, Track] = {}
        self._clips: Dict[str, Clip] = {}
        self._undo: List[dict[str, Any]] = []
        self._redo: List[dict[str, Any]] = []

    # ---- 访问器 ----
    @property
    def timebase(self) -> Timebase:
        return self._timebase

    @property
    def name(self) -> str:
        return self._name

    def tracks(self) -> List[Track]:
        return sorted(self._tracks.values(), key=lambda t: t.track_id)

    def clips(self, track_id: Optional[str] = None) -> List[Clip]:
        items = [c for c in self._clips.values() if track_id is None or c.track_id == track_id]
        return sorted(items, key=lambda c: (c.track_id, c.start_frame, c.clip_id))

    def get_track(self, track_id: str) -> Track:
        track = self._tracks.get(track_id)
        if track is None:
            raise TimelineError("TRACK_NOT_FOUND", f"軌道 {track_id!r} 不存在")
        return track

    def get_clip(self, clip_id: str) -> Clip:
        clip = self._clips.get(clip_id)
        if clip is None:
            raise TimelineError("CLIP_NOT_FOUND", f"clip {clip_id!r} 不存在")
        return clip

    def frames_to_seconds(self, frames: int) -> Fraction:
        return self._timebase.frames_to_seconds(frames)

    def timecode(self, frames: int) -> str:
        return self._timebase.timecode(frames)

    # ---- 軌道 ----
    def add_track(self, track_id: str, track_type: str, *, locked: bool = False) -> Track:
        _check_id(track_id, "track_id", "INVALID_TRACK_ID")
        if track_type not in TRACK_TYPES:
            raise TimelineError("TRACK_INVALID_TYPE",
                                f"track_type 必須是 {TRACK_TYPES}（得到 {track_type!r}）")
        if track_id in self._tracks:
            raise TimelineError("TRACK_EXISTS", f"軌道 {track_id!r} 已存在")
        track = Track(track_id=track_id, track_type=track_type, locked=bool(locked))
        self._push_state()  # K06-D 修（K06-A QA O1）：軌道操作納入 undo 面（驗證後、變更前）
        self._tracks[track_id] = track
        return track

    def lock_track(self, track_id: str, *, locked: bool = True) -> Track:
        track = self.get_track(track_id)
        updated = replace(track, locked=bool(locked))
        self._push_state()  # K06-D 修（K06-A QA O1）：鎖定操作納入 undo 面（驗證後、變更前）
        self._tracks[track_id] = updated
        return updated

    def _require_unlocked(self, track_id: str) -> Track:
        track = self.get_track(track_id)
        if track.locked:
            raise TimelineError("TRACK_LOCKED", f"軌道 {track_id!r} 已鎖定，禁止新增／剪輯／刪除／移動")
        return track

    # ---- 幾何 ----
    def _find_overlap(self, track_id: str, start: int, duration: int,
                      exclude_clip_id: Optional[str] = None) -> Optional[Clip]:
        end = start + duration
        for clip in self._clips.values():
            if clip.track_id != track_id or clip.clip_id == exclude_clip_id:
                continue
            if start < clip.end_frame and clip.start_frame < end:
                return clip
        return None

    def _push_state(self) -> None:
        """变更前快照入 undo 堆叠、清空 redo（仅在所有验证通过后呼叫）。"""
        self._undo.append({"tracks": deepcopy(self._tracks), "clips": deepcopy(self._clips)})
        self._redo.clear()

    def _snapshot(self) -> dict[str, Any]:
        return {"tracks": deepcopy(self._tracks), "clips": deepcopy(self._clips)}

    def _restore(self, state: dict[str, Any]) -> None:
        self._tracks = deepcopy(state["tracks"])
        self._clips = deepcopy(state["clips"])

    # ---- 剪輯操作 ----
    def add_clip(self, track_id: str, clip_id: str, start_frame: int, duration_frames: int,
                 *, source_in_frame: int = 0, source_out_frame: Optional[int] = None,
                 name: str = "") -> Clip:
        _check_id(clip_id, "clip_id", "INVALID_CLIP_ID")
        track = self._require_unlocked(track_id)
        start = _check_int(start_frame, "start_frame", "INVALID_FRAME")
        duration = _check_int(duration_frames, "duration_frames", "INVALID_DURATION")
        if start < 0:
            raise TimelineError("INVALID_FRAME", f"start_frame 不可為負（得到 {start}）")
        if duration <= 0:
            raise TimelineError("INVALID_DURATION", f"duration_frames 必須 > 0（得到 {duration}）")
        src_in = _check_int(source_in_frame, "source_in_frame", "INVALID_SOURCE_RANGE")
        if src_in < 0:
            raise TimelineError("INVALID_SOURCE_RANGE", f"source_in_frame 不可為負（得到 {src_in}）")
        if source_out_frame is not None:
            src_out = _check_int(source_out_frame, "source_out_frame", "INVALID_SOURCE_RANGE")
            if src_out <= src_in:
                raise TimelineError("INVALID_SOURCE_RANGE",
                                    f"source_out_frame({src_out}) 必須 > source_in_frame({src_in})")
            if src_out - src_in != duration:
                raise TimelineError("INVALID_SOURCE_RANGE",
                                    f"duration({duration}) 必須等於 source_out−source_in({src_out - src_in})")
        else:
            src_out = src_in + duration
        if clip_id in self._clips:
            raise TimelineError("CLIP_EXISTS", f"clip {clip_id!r} 已存在")
        overlap = self._find_overlap(track_id, start, duration)
        if overlap is not None:
            raise TimelineError("CLIP_OVERLAP",
                                f"與既有 clip {overlap.clip_id!r}（軌 {track_id} "
                                f"[{overlap.start_frame},{overlap.end_frame})）重疊",
                                conflicting_clip_id=overlap.clip_id)
        clip = Clip(clip_id=clip_id, track_id=track_id, start_frame=start, duration_frames=duration,
                    source_in_frame=src_in, source_out_frame=src_out, name=str(name))
        self._push_state()
        self._clips[clip_id] = clip
        return clip

    def cut_clip(self, clip_id: str) -> Clip:
        """原位刪除、**留空**（不移動其他 clip）。鎖定軌→TRACK_LOCKED。"""
        clip = self.get_clip(clip_id)
        self._require_unlocked(clip.track_id)
        self._push_state()
        del self._clips[clip_id]
        return clip

    def split_clip(self, clip_id: str, split_frame: int, *, new_clip_id: Optional[str] = None) -> tuple[Clip, Clip]:
        """於 ``split_frame`` 拆成兩段（原 clip 保留左段；右段为新 id）。"""
        clip = self.get_clip(clip_id)
        self._require_unlocked(clip.track_id)
        frame = _check_int(split_frame, "split_frame", "INVALID_FRAME")
        if not (clip.start_frame < frame < clip.end_frame):
            raise TimelineError("SPLIT_NOT_INSIDE",
                                f"split_frame({frame}) 必須严格位於 ({clip.start_frame},{clip.end_frame}) 之内")
        right_id = new_clip_id if new_clip_id is not None else f"{clip_id}_split"
        _check_id(right_id, "new_clip_id", "INVALID_CLIP_ID")
        if right_id in self._clips:
            raise TimelineError("CLIP_EXISTS", f"clip {right_id!r} 已存在")
        left_dur = frame - clip.start_frame
        right_dur = clip.end_frame - frame
        src_mid = clip.source_in_frame + left_dur
        left = replace(clip, duration_frames=left_dur, source_out_frame=src_mid)
        right = Clip(clip_id=right_id, track_id=clip.track_id, start_frame=frame, duration_frames=right_dur,
                     source_in_frame=src_mid, source_out_frame=clip.source_out_frame, name=clip.name)
        self._push_state()
        self._clips[clip_id] = left
        self._clips[right_id] = right
        return left, right

    def trim_clip(self, clip_id: str, *, source_in_frame: Optional[int] = None,
                  source_out_frame: Optional[int] = None) -> Clip:
        """調整 in/out。頭剪（in 变大）→ start 右移 delta、duration 縮短；頭剪反向→左移；
        尾剪（out）→ duration 調整。结果須满足 start>=0、duration>0、無重疊。"""
        clip = self.get_clip(clip_id)
        self._require_unlocked(clip.track_id)
        if source_in_frame is None and source_out_frame is None:
            raise TimelineError("INVALID_TRIM", "trim_clip 至少需要 source_in_frame 或 source_out_frame")
        src_in, src_out = clip.source_in_frame, clip.source_out_frame
        if src_out is None:
            raise TimelineError("INVALID_TRIM", f"clip {clip_id!r} 為開放尾端，無法 trim")
        if source_in_frame is not None:
            new_in = _check_int(source_in_frame, "source_in_frame", "INVALID_SOURCE_RANGE")
            if new_in < 0:
                raise TimelineError("INVALID_SOURCE_RANGE", f"source_in_frame 不可為負（得到 {new_in}）")
            if new_in >= src_out:
                raise TimelineError("INVALID_SOURCE_RANGE",
                                    f"source_in_frame({new_in}) 必須 < source_out_frame({src_out})")
            src_in = new_in
        if source_out_frame is not None:
            new_out = _check_int(source_out_frame, "source_out_frame", "INVALID_SOURCE_RANGE")
            if new_out <= src_in:
                raise TimelineError("INVALID_SOURCE_RANGE",
                                    f"source_out_frame({new_out}) 必須 > source_in_frame({src_in})")
            src_out = new_out
        duration = src_out - src_in
        in_delta = src_in - clip.source_in_frame
        start = clip.start_frame + in_delta
        if start < 0:
            raise TimelineError("INVALID_FRAME", f"頭剪後 start_frame({start}) 不可為負")
        overlap = self._find_overlap(clip.track_id, start, duration, exclude_clip_id=clip_id)
        if overlap is not None:
            raise TimelineError("CLIP_OVERLAP",
                                f"trim 後與 clip {overlap.clip_id!r} 重疊", conflicting_clip_id=overlap.clip_id)
        updated = replace(clip, start_frame=start, duration_frames=duration,
                          source_in_frame=src_in, source_out_frame=src_out)
        self._push_state()
        self._clips[clip_id] = updated
        return updated

    def ripple_delete(self, clip_id: str) -> Clip:
        """刪除並左移後續 clip（同軌；鎖定軌已在入口 TRACK_LOCKED 整筆拒絕——
        後續 clip 與被刪 clip 同軌，故不存在「跨軌鎖定後續」情形）。"""
        clip = self.get_clip(clip_id)
        self._require_unlocked(clip.track_id)
        followers = [c for c in self._clips.values()
                     if c.track_id == clip.track_id and c.start_frame >= clip.end_frame]
        self._push_state()
        del self._clips[clip_id]
        for follower in followers:
            shifted = replace(follower, start_frame=follower.start_frame - clip.duration_frames)
            self._clips[follower.clip_id] = shifted
        return clip

    def slide_clip(self, clip_id: str, new_start_frame: int) -> Clip:
        """移動 clip 至新位置；重疊→CLIP_OVERLAP。"""
        clip = self.get_clip(clip_id)
        self._require_unlocked(clip.track_id)
        start = _check_int(new_start_frame, "new_start_frame", "INVALID_FRAME")
        if start < 0:
            raise TimelineError("INVALID_FRAME", f"new_start_frame 不可為負（得到 {start}）")
        overlap = self._find_overlap(clip.track_id, start, clip.duration_frames, exclude_clip_id=clip_id)
        if overlap is not None:
            raise TimelineError("CLIP_OVERLAP",
                                f"slide 後與 clip {overlap.clip_id!r} 重疊", conflicting_clip_id=overlap.clip_id)
        updated = replace(clip, start_frame=start)
        self._push_state()
        self._clips[clip_id] = updated
        return updated

    # ---- Undo / Redo ----
    def undo(self) -> dict[str, Any]:
        if not self._undo:
            raise TimelineError("UNDO_STACK_EMPTY", "undo 堆叠為空")
        current = self._snapshot()
        previous = self._undo.pop()
        self._redo.append(current)
        self._restore(previous)
        return {"undone": True, "undo_depth": len(self._undo), "redo_depth": len(self._redo)}

    def redo(self) -> dict[str, Any]:
        if not self._redo:
            raise TimelineError("REDO_STACK_EMPTY", "redo 堆叠為空")
        current = self._snapshot()
        following = self._redo.pop()
        self._undo.append(current)
        self._restore(following)
        return {"redone": True, "undo_depth": len(self._undo), "redo_depth": len(self._redo)}

    @property
    def undo_depth(self) -> int:
        return len(self._undo)

    @property
    def redo_depth(self) -> int:
        return len(self._redo)

    # ---- digest ----
    def compute_timeline_digest(self) -> str:
        """Canonical JSON SHA-256（sort_keys／compact／ASCII；與插入順序无关）。"""
        payload = {
            "timebase": [self._timebase.fps_num, self._timebase.fps_den],
            "tracks": [{"track_id": t.track_id, "track_type": t.track_type, "locked": bool(t.locked)}
                       for t in self.tracks()],
            "clips": [c.to_dict() for c in sorted(self._clips.values(), key=lambda c: c.clip_id)],
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = [
    "TRACK_TYPES",
    "Clip",
    "Timebase",
    "Timeline",
    "TimelineError",
    "Track",
]
