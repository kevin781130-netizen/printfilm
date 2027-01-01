"""CutPilot handoff builder（無字幕輸出層）：產生 100% 對齊 CutPilot 匯入器的契約文件。

契約來源（唯讀檢視 ``D:\\AI\\wt-cutpilot-fp-handoff\\cutpilot\\handoff.py``）：
- ``schema_version`` 必為整數 ``1``（不是字串標籤）；
- 必填 ``project_id``／``sequence_id``／``source_revision``（非空字串 ≤128）＋非空 ``model_metadata``；
- ``source``：相對 MP4 路徑（禁磁碟/根/反斜線/``..``）、``fps_num``/``fps_den``、
  ``frame_count``、``duration_ticks == frame_count × ticks_per_frame``、``width``/``height``、
  ``caption_state == "clean"``、``sha256`` 必須等於母帶檔實際位元組雜湊；
- ``shots``：以 tick 網格**連續且唯一**覆蓋整支母帶（start==cursor、結尾==duration）；
- ``dialogue``：cue 需落在宣告的 shot 內，``timing_source ∈ {audio_measured, asr_aligned, manual}``，
  ``word_spans`` 逐字時間軸；
- tick 網格常數：CutPilot ``TICKS_PER_SECOND = 120_000``（fps 24 → 5,000 tick/幀）。

本模組為純函式＋明確例外（fail-closed）；母帶串接另見 :func:`concat_shots_to_master`。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

HANDOFF_NAME = "cutpilot_handoff.json"
HANDOFF_SCHEMA_VERSION = 1
TICKS_PER_SECOND = 120_000  # 鏡像 CutPilot editor_core.time；來源：唯讀檢視
MAX_HANDOFF_BYTES = 4 * 1024 * 1024
TIMING_SOURCES = frozenset({"audio_measured", "asr_aligned", "manual"})
_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{1,128}\Z")


class CutpilotHandoffError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _err(code: str, message: str) -> None:
    raise CutpilotHandoffError(code, message)


def _slug(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        _err("BAD_ID", f"{field} must match [A-Za-z0-9_-]{{1,128}} without trailing newline")
    return value


def _text(value: Any, field: str, limit: int = 2048) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        _err("BAD_TEXT", f"{field} must be a non-empty string <= {limit} chars")
    return value


def _int(value: Any, field: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        _err("BAD_INT", f"{field} must be an int >= {minimum}")
    return value


def ticks_per_frame(fps_num: int, fps_den: int) -> int:
    fps_num, fps_den = _int(fps_num, "fps_num", 1), _int(fps_den, "fps_den", 1)
    total = TICKS_PER_SECOND * fps_den
    if fps_num <= 0 or total % fps_num:
        _err("BAD_FPS", f"frame rate {fps_num}/{fps_den} is not representable on the tick grid")
    return total // fps_num


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _shot_ticks(shots: Any, step: int, total_ticks: int) -> list[dict[str, Any]]:
    if not isinstance(shots, list) or not shots:
        _err("SHOTS_INVALID", "shots must be a non-empty list")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    cursor = 0
    for raw in shots:
        if not isinstance(raw, dict):
            _err("SHOTS_INVALID", "each shot must be an object")
        shot_id = _slug(raw.get("shot_id"), "shot_id")
        if shot_id in seen:
            _err("DUPLICATE", f"shot_id {shot_id!r} duplicated")
        seen.add(shot_id)
        duration = raw.get("duration_sec")
        if type(duration) not in (int, float) or isinstance(duration, bool) or duration <= 0:
            _err("SHOTS_INVALID", f"shot {shot_id!r} duration_sec must be > 0")
        span = round(float(duration) * TICKS_PER_SECOND)
        if span <= 0 or span % step:
            _err("OFF_GRID", f"shot {shot_id!r} duration is off the tick frame grid")
        start, end = cursor, cursor + span
        if end > total_ticks:
            _err("SHOTS_INVALID", "shots exceed the master duration")
        out.append({"shot_id": shot_id, "start_tick": start, "end_tick": end})
        cursor = end
    if cursor != total_ticks:
        _err("SHOTS_INVALID", f"shots must cover the master exactly: covered {cursor}/{total_ticks} ticks")
    return out


def _cues_ticks(dialogue: Any, shot_index: dict[str, tuple[int, int]]) -> list[dict[str, Any]]:
    if dialogue is None:
        return []
    if not isinstance(dialogue, list):
        _err("DIALOGUE_INVALID", "dialogue must be a list")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    cursor = 0
    for raw in dialogue:
        if not isinstance(raw, dict):
            _err("DIALOGUE_INVALID", "each cue must be an object")
        cue_id = _slug(raw.get("cue_id"), "cue_id")
        if cue_id in seen:
            _err("DUPLICATE", f"cue_id {cue_id!r} duplicated")
        seen.add(cue_id)
        shot_id = _slug(raw.get("shot_id"), "cue.shot_id")
        if shot_id not in shot_index:
            _err("DANGLING_REF", f"cue {cue_id!r} references unknown shot {shot_id!r}")
        shot_start, shot_end = shot_index[shot_id]
        start = _int(raw.get("start_tick"), "cue.start_tick")
        end = _int(raw.get("end_tick"), "cue.end_tick", 1)
        if not shot_start <= start < end <= shot_end or start % 1:
            _err("DIALOGUE_INVALID", f"cue {cue_id!r} must sit inside its shot on the tick grid")
        if start < cursor:
            _err("DIALOGUE_INVALID", "dialogue cues must not overlap (start before previous end)")
        text = _text(raw.get("text"), "cue.text")
        lang = _text(raw.get("lang"), "cue.lang", 32)
        if not all(part.isalpha() for part in lang.split("-")) or not lang.replace("-", "").isascii():
            _err("DIALOGUE_INVALID", f"cue {cue_id!r} lang must be an ASCII language tag")
        timing = _text(raw.get("timing_source"), "cue.timing_source", 32)
        if timing not in TIMING_SOURCES:
            _err("DIALOGUE_INVALID", f"cue {cue_id!r} timing_source must be one of {sorted(TIMING_SOURCES)}")
        speaker = _slug(raw.get("speaker_id"), "cue.speaker_id")
        words: list[dict[str, Any]] = []
        word_cursor = start
        for raw_word in raw.get("word_spans") or []:
            if not isinstance(raw_word, dict):
                _err("DIALOGUE_INVALID", "each word span must be an object")
            w_start = _int(raw_word.get("start_tick"), "word.start_tick")
            w_end = _int(raw_word.get("end_tick"), "word.end_tick", 1)
            if not word_cursor <= w_start < w_end <= end:
                _err("DIALOGUE_INVALID", f"word span out of order in cue {cue_id!r}")
            words.append({"start_tick": w_start, "end_tick": w_end,
                          "text": _text(raw_word.get("text"), "word.text", 512)})
            word_cursor = w_end
        out.append({"cue_id": cue_id, "shot_id": shot_id, "start_tick": start,
                    "end_tick": end, "text": text, "lang": lang,
                    "speaker_id": speaker, "timing_source": timing, "word_spans": words})
        cursor = end
    return out


def build_cutpilot_handoff(
    *,
    project_id: Any,
    sequence_id: Any,
    source_revision: Any,
    model_metadata: Any,
    master_path: Any,
    master_name: str,
    fps_num: int,
    fps_den: int,
    width: int,
    height: int,
    shots: list[dict[str, Any]],
    dialogue: list[dict[str, Any]] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """組出可直接通過 CutPilot ``load_handoff`` 的 handoff 文件（fail-closed）。

    ``master_path`` 必須指向**已存在的無字幕母帶 MP4**（``sha256`` 由實際位元組計算）；
    ``shots`` 的 ``duration_sec`` 總和必須恰好等於母帶時長並落在 tick 幀網格上。
    """
    _slug(str(project_id), "project_id")
    sequence = _slug(sequence_id, "sequence_id")
    revision = _slug(source_revision, "source_revision")
    if not isinstance(model_metadata, dict) or not model_metadata:
        _err("BAD_METADATA", "model_metadata must be a non-empty object")
    width, height = _int(width, "width", 1), _int(height, "height", 1)
    step = ticks_per_frame(fps_num, fps_den)
    master = Path(master_path)
    if not master.is_file():
        _err("MISSING_MASTER", f"clean-feed master not found: {master.name}")
    # 母帶總 tick：由 shots 宣告值加總推出（必須整除幀網格）
    declared = sum(s.get("duration_sec") if isinstance(s, dict) else None for s in shots or [])
    if type(declared) not in (int, float) or declared <= 0:
        _err("SHOTS_INVALID", "shots must carry positive duration_sec values")
    total_ticks = int(round(float(declared) * TICKS_PER_SECOND))
    if total_ticks <= 0 or total_ticks % step:
        _err("OFF_GRID", "master duration is off the tick frame grid")
    shot_rows = _shot_ticks(shots, step, total_ticks)
    cue_rows = _cues_ticks(dialogue, {s["shot_id"]: (s["start_tick"], s["end_tick"]) for s in shot_rows})
    doc: dict[str, Any] = {
        "schema_version": HANDOFF_SCHEMA_VERSION,
        "project_id": str(project_id),
        "sequence_id": sequence,
        "source_revision": revision,
        "title": _text(title, "title", 200) if title is not None else None,
        "model_metadata": dict(model_metadata),
        "source": {
            "path": _text(master_name, "source.path", 256),
            "fps_num": fps_num,
            "fps_den": fps_den,
            "frame_count": total_ticks // step,
            "duration_ticks": total_ticks,
            "width": width,
            "height": height,
            "caption_state": "clean",
            "sha256": sha256_file(master),
        },
        "shots": shot_rows,
        "dialogue": cue_rows,
    }
    if doc["title"] is None:
        doc.pop("title")
    if len(json.dumps(doc).encode("utf-8")) > MAX_HANDOFF_BYTES:
        _err("TOO_LARGE", "handoff exceeds CutPilot size limit")
    return doc


def write_cutpilot_handoff(directory: Path, doc: dict[str, Any]) -> Path:
    """原子寫出 ``cutpilot_handoff.json``（LF、UTF-8、tmp+replace）。"""
    target = Path(directory) / HANDOFF_NAME
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, target)
    return target


def concat_shots_to_master(shot_paths: list[str], out_path: Path, *, ffmpeg: str = "ffmpeg") -> Path:
    """以 ffmpeg concat demuxer 把逐鏡 MP4 串成無字幕母帶（-c copy；編碼參數需一致）。"""
    if not shot_paths:
        _err("CONCAT_EMPTY", "no shot files to concatenate")
    missing = [p for p in shot_paths if not Path(p).is_file()]
    if missing:
        _err("CONCAT_MISSING", f"missing shot files: {missing[:3]}")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    listing = out_path.parent / f".concat-{out_path.stem}.txt"
    listing.write_text(
        "".join(f"file '{str(Path(p).as_posix()).replace(chr(39), chr(39) * 2)}'\n" for p in shot_paths),
        encoding="utf-8")
    try:
        # Keep the concat timeline at PTS 0 instead of rebasing it to the
        # first packet (AAC encoder priming can have a negative timestamp).
        proc = subprocess.run(
            [ffmpeg, "-nostdin", "-v", "error", "-copyts", "-f", "concat", "-safe", "0",
             "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(out_path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        _err("CONCAT_FAILED", f"ffmpeg concat failed: {exc}")
    finally:
        listing.unlink(missing_ok=True)
    if proc.returncode != 0 or not out_path.is_file():
        _err("CONCAT_FAILED", f"ffmpeg concat rc={proc.returncode}: {(proc.stderr or '')[:200]}")
    return out_path
