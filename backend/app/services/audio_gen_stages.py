"""H3-P1-AVQC｜AI 配樂（ACE-Step）與鏡級 Foley 音效（MMAudio）生成契約（純 stdlib、fail-closed）。

- 從 ``models_index.json`` 解析 ``capability`` 含 ``"music"``（預設 ACE-Step）與 ``"foley"``（預設 MMAudio）權重；
  所有路徑嚴格防 ``..``、絕對路徑、symlink/junction 逃逸（``Path.resolve().relative_to(models_root.resolve())``）。
- 透過可插拔 runner 生成 BGM 與鏡級 Foley SFX，並組裝成相容現有 ``audio_post_engine.py``
  （-14 LUFS 基準＋``apply_auto_ducking``）之音軌清單。
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.audio_post_engine import Track, apply_auto_ducking

ALLOWED_AUDIO_CAPABILITIES = frozenset({"music", "foley"})
TARGET_LOUDNESS_LUFS = -14.0
MIN_TARGET_LUFS = -30.0
MAX_TARGET_LUFS = 0.0


class AudioGenError(ValueError):
    """音訊生成階段之 fail-closed 錯誤（附穩定錯誤碼）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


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


@dataclass(frozen=True)
class AudioModelSpec:
    slot_id: str
    capability: str
    family: str
    relative_path: str
    resolved_path: Path
    sha256: str


def _resolve_safe_audio_model_file(models_root: Path, rel_path: Any, *, verify_exists: bool) -> Path:
    if type(rel_path) is not str or not rel_path.strip() or "\x00" in rel_path:
        raise AudioGenError("MODEL_PATH_INVALID", f"invalid relative_path: {rel_path!r}")
    rp = Path(rel_path)
    if rp.is_absolute() or rp.drive or ".." in rp.parts:
        raise AudioGenError("MODEL_PATH_FORBIDDEN", f"forbidden model path: {rel_path!r}")
    root_resolved = models_root.resolve()
    resolved = (root_resolved / rp).resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise AudioGenError("MODEL_PATH_FORBIDDEN", f"path escapes models root: {rel_path!r}") from exc
    if verify_exists and not resolved.is_file():
        raise AudioGenError("AUDIO_MODEL_FILE_MISSING", f"audio model weights missing: {resolved}")
    return resolved


def resolve_audio_model(
    models_index_path: str | Path,
    *,
    capability: str,
    preferred_family: str | None = None,
    verify_file_exists: bool = True,
) -> AudioModelSpec:
    """從 models_index.json 解析 ``music``（ACE-Step）或 ``foley``（MMAudio）模型。"""
    if capability not in ALLOWED_AUDIO_CAPABILITIES:
        raise AudioGenError("INVALID_CAPABILITY", f"capability must be in {sorted(ALLOWED_AUDIO_CAPABILITIES)}")
    idx_path = Path(models_index_path)
    if not idx_path.is_file():
        raise AudioGenError("MODEL_INDEX_NOT_FOUND", f"models_index not found: {idx_path}")
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise AudioGenError("MODEL_INDEX_MALFORMED", f"cannot parse models_index: {exc}") from exc

    collected = data.get("collected") if isinstance(data, dict) else None
    if type(collected) is not list:
        raise AudioGenError("MODEL_INDEX_MALFORMED", "models_index missing 'collected' list")

    candidates = [
        e for e in collected
        if type(e) is dict and type(e.get("capability")) is list and capability in e["capability"]
    ]
    if not candidates:
        raise AudioGenError("AUDIO_MODEL_NOT_FOUND", f"no model with capability={capability!r}")

    chosen: dict[str, Any] | None = None
    if preferred_family is not None:
        pf = preferred_family.lower()
        for e in candidates:
            if str(e.get("family") or "").lower() == pf:
                chosen = e
                break
        if chosen is None:
            raise AudioGenError("AUDIO_MODEL_NOT_FOUND", f"no {capability!r} model with family={preferred_family!r}")
    else:
        chosen = candidates[0]

    resolved = _resolve_safe_audio_model_file(
        idx_path.parent,
        chosen.get("relative_path"),
        verify_exists=verify_file_exists,
    )
    sha = chosen.get("sha256")
    if type(sha) is not str or not sha.strip():
        raise AudioGenError("MODEL_INDEX_MALFORMED", "audio model missing sha256")

    return AudioModelSpec(
        slot_id=str(chosen.get("slot_id") or ""),
        capability=capability,
        family=str(chosen.get("family") or "").lower(),
        relative_path=str(chosen["relative_path"]),
        resolved_path=resolved,
        sha256=sha.lower(),
    )


@dataclass(frozen=True)
class BgmRequest:
    track_id: str
    prompt: str
    duration_sec: float
    output_path: Path
    bpm: float | None = None

    def __post_init__(self) -> None:
        if type(self.track_id) is not str or not self.track_id.strip():
            raise AudioGenError("INVALID_BGM_REQUEST", "track_id must be non-empty str")
        if type(self.prompt) is not str or not self.prompt.strip():
            raise AudioGenError("INVALID_BGM_REQUEST", "prompt must be non-empty str")
        if isinstance(self.duration_sec, bool) or not isinstance(self.duration_sec, (int, float)) or not math.isfinite(self.duration_sec) or self.duration_sec <= 0:
            raise AudioGenError("INVALID_BGM_REQUEST", "duration_sec must be finite positive number")


@dataclass(frozen=True)
class FoleyCue:
    shot_id: str
    start_sec: float
    duration_sec: float
    prompt: str
    output_path: Path

    def __post_init__(self) -> None:
        if type(self.shot_id) is not str or not self.shot_id.strip():
            raise AudioGenError("INVALID_FOLEY_CUE", "shot_id must be non-empty str")
        if type(self.prompt) is not str or not self.prompt.strip():
            raise AudioGenError("INVALID_FOLEY_CUE", "prompt must be non-empty str")
        for label, val in (("start_sec", self.start_sec), ("duration_sec", self.duration_sec)):
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise AudioGenError("INVALID_FOLEY_CUE", f"{label} must be finite number")
        if self.start_sec < 0 or self.duration_sec <= 0:
            raise AudioGenError("INVALID_FOLEY_CUE", f"invalid foley timing start={self.start_sec}, dur={self.duration_sec}")


@dataclass(frozen=True)
class GeneratedAudioAsset:
    track_id: str
    kind: str  # "music" | "sfx"
    path: Path
    model_slot: str
    start_sec: float = 0.0
    duration_sec: float = 0.0
    bpm: float | None = None


class BgmStage:
    """ACE-Step 本機 AI 配樂生成階段（fail-closed）。"""

    def __init__(
        self,
        models_index_path: str | Path,
        *,
        preferred_family: str | None = "ace_step",
        verify_file_exists: bool = True,
        runner: Callable[[BgmRequest, AudioModelSpec], Path] | None = None,
    ) -> None:
        self.model = resolve_audio_model(
            models_index_path,
            capability="music",
            preferred_family=preferred_family,
            verify_file_exists=verify_file_exists,
        )
        self._runner = runner

    def generate(self, req: BgmRequest) -> GeneratedAudioAsset:
        if self._runner is None:
            raise AudioGenError("BGM_RUNNER_UNCONFIGURED", "BGM runner is not configured")
        req.output_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            produced = Path(self._runner(req, self.model))
        except AudioGenError:
            raise
        except Exception as exc:
            raise AudioGenError("BGM_EXECUTION_FAILED", f"ACE-Step runner failed: {exc}") from exc
        _require_expected_output(produced, req.output_path, None, AudioGenError, "BGM_EXECUTION_FAILED")
        return GeneratedAudioAsset(
            track_id=req.track_id,
            kind="music",
            path=produced,
            model_slot=self.model.slot_id,
            start_sec=0.0,
            duration_sec=float(req.duration_sec),
            bpm=req.bpm,
        )


class FoleyStage:
    """MMAudio 鏡級 Foley 音效生成階段（fail-closed）。"""

    def __init__(
        self,
        models_index_path: str | Path,
        *,
        preferred_family: str | None = "mmaudio",
        verify_file_exists: bool = True,
        runner: Callable[[FoleyCue, AudioModelSpec], Path] | None = None,
    ) -> None:
        self.model = resolve_audio_model(
            models_index_path,
            capability="foley",
            preferred_family=preferred_family,
            verify_file_exists=verify_file_exists,
        )
        self._runner = runner

    def generate_batch(self, cues: Sequence[FoleyCue]) -> list[GeneratedAudioAsset]:
        if not cues:
            raise AudioGenError("EMPTY_FOLEY_CUES", "at least one FoleyCue is required")
        if self._runner is None:
            raise AudioGenError("FOLEY_RUNNER_UNCONFIGURED", "Foley runner is not configured")
        assets: list[GeneratedAudioAsset] = []
        for idx, cue in enumerate(cues):
            cue.output_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                produced = Path(self._runner(cue, self.model))
            except AudioGenError:
                raise
            except Exception as exc:
                raise AudioGenError("FOLEY_EXECUTION_FAILED", f"MMAudio runner failed for {cue.shot_id}: {exc}") from exc
            _require_expected_output(produced, cue.output_path, None, AudioGenError, "FOLEY_EXECUTION_FAILED")
            assets.append(
                GeneratedAudioAsset(
                    track_id=f"sfx_{cue.shot_id}_{idx:02d}",
                    kind="sfx",
                    path=produced,
                    model_slot=self.model.slot_id,
                    start_sec=float(cue.start_sec),
                    duration_sec=float(cue.duration_sec),
                )
            )
        return assets


def build_audio_post_mix_plan(
    *,
    bgm_assets: Sequence[GeneratedAudioAsset],
    foley_assets: Sequence[GeneratedAudioAsset],
    dialogue_intervals: Sequence[tuple[float, float]] = (),
    target_lufs: float = TARGET_LOUDNESS_LUFS,
) -> dict[str, Any]:
    """將生成之 BGM／Foley 資產組裝成相容 ``audio_post_engine.py``（-14 LUFS＋auto-ducking）的混音軌清單。"""
    if (
        isinstance(target_lufs, bool)
        or not isinstance(target_lufs, (int, float))
        or not math.isfinite(target_lufs)
        or not (MIN_TARGET_LUFS <= target_lufs <= MAX_TARGET_LUFS)
    ):
        raise AudioGenError(
            "INVALID_TARGET_LUFS",
            f"target_lufs must be finite in [{MIN_TARGET_LUFS}, {MAX_TARGET_LUFS}], got {target_lufs!r}",
        )
    tracks: list[Track] = [Track(id="dialogue_main", kind="dialogue", volume_db=0.0)]
    for bgm in bgm_assets:
        tracks.append(Track(id=bgm.track_id, kind="music", volume_db=-8.0, bpm=bgm.bpm))
    for sfx in foley_assets:
        tracks.append(Track(id=sfx.track_id, kind="sfx", volume_db=-4.0))

    ducked = apply_auto_ducking(tracks, list(dialogue_intervals)) if dialogue_intervals else list(tracks)
    return {
        "target_lufs": float(target_lufs),
        "tracks": ducked,
        "assets": [
            {
                "track_id": a.track_id,
                "kind": a.kind,
                "path": str(a.path),
                "model_slot": a.model_slot,
                "start_sec": a.start_sec,
                "duration_sec": a.duration_sec,
            }
            for a in (*bgm_assets, *foley_assets)
        ],
    }
