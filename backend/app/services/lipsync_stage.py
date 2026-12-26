"""H3-P1-AVQC｜局部對嘴執行器契約（MuseTalk 主、LatentSync 備援；純 stdlib、fail-closed）。

設計原則：
- 消費 ``lipsync_schedule.py`` 的排程輸出（per-speaker intervals），僅針對說話者嘴部區域
  進行局部修補（``region_mode="mouth_only"``），禁止整臉重繪以保護鎖臉與原畫質。
- 從 ``models_index.json`` 解析 ``capability`` 含 ``"lip"`` 的本機權重（優先 MuseTalk，
  備援 LatentSync）；嚴格驗證路徑落在 ``models_root`` 之內，防 ``..``／絕對路徑／symlink 逃逸。
- 無權重、缺 runner 或 runner 產出空檔一律 fail-closed 拋 :class:`LipsyncStageError`。
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_LIPSYNC_FAMILIES: tuple[str, ...] = ("musetalk", "latentsync")
ALLOWED_REGION_MODES = frozenset({"mouth_only"})


class LipsyncStageError(ValueError):
    """局部對嘴階段之 fail-closed 錯誤（附穩定錯誤碼）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class LipsyncModelSpec:
    slot_id: str
    family: str
    relative_path: str
    resolved_path: Path
    sha256: str


def _require_expected_output(produced: Path, expected: Path, source: Path | None, err: type, code: str) -> None:
    """runner 回傳路徑必須解析後等於預期 output_path、不得為輸入原片，且為非空檔（防回傳原片冒充完成）。"""
    try:
        got = produced.resolve()
        want = Path(expected).resolve()
    except OSError as exc:
        raise err(code, f"cannot resolve runner output: {exc}") from exc
    if source is not None and got == Path(source).resolve():
        raise err(code, f"runner returned the input source instead of a new output: {produced}")
    if got != want:
        raise err(code, f"runner output {produced} does not match expected output_path {expected}")
    if not got.is_file() or got.stat().st_size <= 0:
        raise err(code, f"empty/missing output: {produced}")


def _resolve_safe_model_file(models_root: Path, rel_path: Any, *, verify_exists: bool) -> Path:
    if type(rel_path) is not str or not rel_path.strip() or "\x00" in rel_path:
        raise LipsyncStageError("MODEL_PATH_INVALID", f"invalid relative_path: {rel_path!r}")
    rp = Path(rel_path)
    if rp.is_absolute() or rp.drive or ".." in rp.parts:
        raise LipsyncStageError("MODEL_PATH_FORBIDDEN", f"forbidden model path: {rel_path!r}")
    root_resolved = models_root.resolve()
    resolved = (root_resolved / rp).resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise LipsyncStageError("MODEL_PATH_FORBIDDEN", f"path escapes models root: {rel_path!r}") from exc
    if verify_exists and not resolved.is_file():
        raise LipsyncStageError("LIPSYNC_MODEL_FILE_MISSING", f"weights missing on disk: {resolved}")
    return resolved


def resolve_lipsync_model(
    models_index_path: str | Path,
    *,
    preferred_families: Sequence[str] = DEFAULT_LIPSYNC_FAMILIES,
    verify_file_exists: bool = True,
) -> LipsyncModelSpec:
    """從 models_index.json 解析 ``lip`` 模型（預設 MuseTalk 主、LatentSync 備援）。"""
    idx_path = Path(models_index_path)
    if not idx_path.is_file():
        raise LipsyncStageError("MODEL_INDEX_NOT_FOUND", f"models_index not found: {idx_path}")
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LipsyncStageError("MODEL_INDEX_MALFORMED", f"cannot parse models_index: {exc}") from exc

    collected = data.get("collected") if isinstance(data, dict) else None
    if type(collected) is not list:
        raise LipsyncStageError("MODEL_INDEX_MALFORMED", "models_index missing 'collected' list")

    lip_entries: list[dict[str, Any]] = []
    for entry in collected:
        if type(entry) is not dict:
            continue
        caps = entry.get("capability")
        if type(caps) is list and "lip" in caps:
            lip_entries.append(entry)

    if not lip_entries:
        raise LipsyncStageError("LIPSYNC_MODEL_NOT_FOUND", "no 'lip' capability model in models_index")

    chosen: dict[str, Any] | None = None
    for fam in preferred_families:
        fam_lower = str(fam).lower()
        for entry in lip_entries:
            if str(entry.get("family") or "").lower() == fam_lower:
                chosen = entry
                break
        if chosen is not None:
            break

    if chosen is None:
        raise LipsyncStageError(
            "LIPSYNC_MODEL_NOT_FOUND",
            f"no 'lip' model matching preferred_families={list(preferred_families)}",
        )

    models_root = idx_path.parent
    resolved = _resolve_safe_model_file(models_root, chosen.get("relative_path"), verify_exists=verify_file_exists)
    sha = chosen.get("sha256")
    if type(sha) is not str or not sha.strip():
        raise LipsyncStageError("MODEL_INDEX_MALFORMED", "lip model missing sha256")

    return LipsyncModelSpec(
        slot_id=str(chosen.get("slot_id") or ""),
        family=str(chosen.get("family") or "").lower(),
        relative_path=str(chosen["relative_path"]),
        resolved_path=resolved,
        sha256=sha.lower(),
    )


@dataclass(frozen=True)
class LipsyncJob:
    """單段說話區間之局部對嘴工作（強制僅修嘴部區域）。"""

    shot_id: str
    speaker_id: str
    start_ms: float
    end_ms: float
    audio_track_id: str
    video_path: Path
    output_path: Path
    model: LipsyncModelSpec
    region_mode: str = "mouth_only"
    preserve_face_identity: bool = True

    def __post_init__(self) -> None:
        if type(self.shot_id) is not str or not self.shot_id.strip():
            raise LipsyncStageError("INVALID_LIPSYNC_JOB", "shot_id must be non-empty str")
        if type(self.speaker_id) is not str or not self.speaker_id.strip():
            raise LipsyncStageError("INVALID_LIPSYNC_JOB", "speaker_id must be non-empty str")
        for label, val in (("start_ms", self.start_ms), ("end_ms", self.end_ms)):
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise LipsyncStageError("INVALID_LIPSYNC_JOB", f"{label} must be a finite number, got {val!r}")
        if self.start_ms < 0 or self.end_ms <= self.start_ms:
            raise LipsyncStageError("INVALID_LIPSYNC_JOB", f"invalid interval {self.start_ms}..{self.end_ms}")
        if self.region_mode not in ALLOWED_REGION_MODES:
            raise LipsyncStageError(
                "FULL_FACE_REDRAW_FORBIDDEN",
                f"region_mode must be 'mouth_only', got {self.region_mode!r}",
            )
        if self.preserve_face_identity is not True:
            raise LipsyncStageError("FACE_IDENTITY_REQUIRED", "preserve_face_identity must be True")


def build_lipsync_jobs_from_schedule(
    schedule: Mapping[str, Any],
    *,
    video_path_map: Mapping[str, str | Path],
    output_dir: str | Path,
    model: LipsyncModelSpec,
) -> list[LipsyncJob]:
    """消費 ``lipsync_schedule.py`` 的排程輸出（含 ``intervals``），建立局部對嘴任務清單。"""
    if not isinstance(schedule, Mapping):
        raise LipsyncStageError("INVALID_SCHEDULE", "schedule must be a mapping")
    intervals = schedule.get("intervals")
    if type(intervals) is not list or not intervals:
        raise LipsyncStageError("EMPTY_SCHEDULE", "schedule.intervals must be a non-empty list")

    out_root = Path(output_dir)
    jobs: list[LipsyncJob] = []
    for idx, item in enumerate(intervals):
        if not isinstance(item, Mapping):
            raise LipsyncStageError("INVALID_SCHEDULE", f"intervals[{idx}] must be a mapping")
        shot_id = str(item.get("shot_id") or "")
        if shot_id not in video_path_map:
            raise LipsyncStageError("SHOT_VIDEO_MISSING", f"video_path_map missing shot_id={shot_id!r}")
        vid_path = Path(video_path_map[shot_id])
        if not vid_path.is_file():
            raise LipsyncStageError("SHOT_VIDEO_MISSING", f"shot video not found: {vid_path}")
        speaker_id = str(item.get("speaker_id") or "")
        for key in ("start_ms", "end_ms"):
            if key not in item:
                raise LipsyncStageError("INVALID_SCHEDULE", f"intervals[{idx}] missing {key}")
            v = item[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise LipsyncStageError("INVALID_SCHEDULE", f"intervals[{idx}].{key} must be a finite number, got {v!r}")
        start_ms = float(item["start_ms"])
        end_ms = float(item["end_ms"])
        if not (0 <= start_ms < end_ms):
            raise LipsyncStageError("INVALID_SCHEDULE", f"intervals[{idx}] invalid interval {start_ms}..{end_ms}")
        audio_track_id = str(item.get("audio_track_id") or "")
        if not audio_track_id:
            raise LipsyncStageError("INVALID_SCHEDULE", f"intervals[{idx}] missing audio_track_id")
        out_path = out_root / f"{shot_id}_{speaker_id}_{idx:03d}_lipsync.mp4"
        jobs.append(
            LipsyncJob(
                shot_id=shot_id,
                speaker_id=speaker_id,
                start_ms=start_ms,
                end_ms=end_ms,
                audio_track_id=audio_track_id,
                video_path=vid_path,
                output_path=out_path,
                model=model,
                region_mode="mouth_only",
                preserve_face_identity=True,
            )
        )
    return jobs


class LipsyncStage:
    """局部對嘴執行階段（MuseTalk 主、LatentSync 備援；可插拔 runner、fail-closed）。"""

    def __init__(
        self,
        models_index_path: str | Path,
        *,
        preferred_families: Sequence[str] = DEFAULT_LIPSYNC_FAMILIES,
        verify_file_exists: bool = True,
        runner: Callable[[LipsyncJob], Path] | None = None,
    ) -> None:
        self.model = resolve_lipsync_model(
            models_index_path,
            preferred_families=preferred_families,
            verify_file_exists=verify_file_exists,
        )
        self._runner = runner

    def run_schedule(
        self,
        schedule: Mapping[str, Any],
        *,
        video_path_map: Mapping[str, str | Path],
        output_dir: str | Path,
    ) -> list[Path]:
        jobs = build_lipsync_jobs_from_schedule(
            schedule,
            video_path_map=video_path_map,
            output_dir=output_dir,
            model=self.model,
        )
        if self._runner is None:
            raise LipsyncStageError("LIPSYNC_RUNNER_UNCONFIGURED", "lipsync runner is not configured")
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        outputs: list[Path] = []
        for job in jobs:
            try:
                produced = Path(self._runner(job))
            except LipsyncStageError:
                raise
            except Exception as exc:
                raise LipsyncStageError("LIPSYNC_EXECUTION_FAILED", f"lipsync failed for {job.shot_id}: {exc}") from exc
            _require_expected_output(produced, job.output_path, job.video_path, LipsyncStageError, "LIPSYNC_EXECUTION_FAILED")
            outputs.append(produced)
        return outputs
