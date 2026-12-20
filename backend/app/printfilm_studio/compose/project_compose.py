"""專案內成片合成（MCP ``production_compose_video`` 的實作）。

安全規則（fail-closed，錯誤碼固定、訊息不透露專案外檔案是否存在）：
  * 片段與輸出路徑只接受「相對於專案媒體根目錄」的路徑，或位於該根目錄內的絕對路徑，
    或 ``/static/generated/p{id}/…`` 形式的本機 URL（僅限正式根目錄）；
  * 片段不得為空、``.``、``..``，不得含反斜線／冒號／百分號／NUL，不得以空白或句點結尾；
  * 從根目錄逐層 lstat，符號連結與 Windows reparse point（junction）一律拒絕；
  * 輸出必須是尚不存在的 ``.mp4``，父目錄須已存在；``.timeline.json`` 與暫存檔同樣不得已存在；
  * 片段 ≥2、≤64；寬高／幀率必須一致、音訊有無必須一致；任何不一致不拼接、不吞錯。
"""
from __future__ import annotations

import json
import stat
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

MAX_SEGMENTS = 64
SEGMENT_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm"}
_FORBIDDEN = "\\:%\x00"
_SEAM_MIN_MS, _SEAM_MAX_MS = 1, 120
DEFAULT_SEAM_MS = 3  # 無模型 context 時的爆音修補視窗（來源固定 144 樣本＝3ms）


class ComposeError(ValueError):
    """code 為穩定機器碼；message 不含專案外路徑資訊。"""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


def _bad_part(part: str) -> bool:
    return part in {"", ".", ".."} or any(c in part for c in _FORBIDDEN) or part.endswith((" ", "."))


def _is_link(info: Any) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _parts_under_root(root: Path, value: str, project_id: int) -> list[str]:
    # 不 strip：首尾空白本身即非法（_bad_part 一致拒绝），避免 "a.mp4 " 被洗白成合法路径。
    text = str(value or "")
    if not text or "\x00" in text:
        raise ComposeError("INVALID_PROJECT_PATH", "path must be inside the current project media directory")
    if text.startswith("/static/"):
        prefix = f"/static/generated/p{int(project_id)}/"
        if not text.startswith(prefix):
            raise ComposeError("INVALID_PROJECT_PATH", "path must be inside the current project media directory")
        return text.removeprefix(prefix).split("/")
    candidate = Path(text)
    if candidate.is_absolute() or (len(text) > 1 and text[1] == ":"):
        try:
            return list(candidate.relative_to(root).parts)
        except ValueError:
            raise ComposeError("INVALID_PROJECT_PATH", "path must be inside the current project media directory") from None
    if any(c in text for c in "\\:%"):
        raise ComposeError("INVALID_PROJECT_PATH", "path must be inside the current project media directory")
    return text.split("/")


def resolve_project_media(root: Path, project_id: int, value: str, *, must_exist: bool, suffixes: set[str]) -> Path:
    """回傳專案根目錄內的路徑（片段：既有一般檔案；輸出：父目錄存在、檔案尚不存在）。"""
    root = Path(root).resolve()
    err = ComposeError("INVALID_PROJECT_PATH", "path must be inside the current project media directory")
    parts = _parts_under_root(root, value, project_id)
    if not parts or any(_bad_part(p) for p in parts):
        raise err
    candidate = root
    try:
        for index, part in enumerate(parts):
            candidate = candidate / part
            last = index == len(parts) - 1
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                if last and not must_exist:
                    break
                raise err from None
            if _is_link(info):
                raise err
            if last:
                if not stat.S_ISREG(info.st_mode):
                    raise err
            elif not stat.S_ISDIR(info.st_mode):
                raise err
        if must_exist:
            if candidate.resolve(strict=True) != candidate:
                raise err
        elif candidate.exists() or candidate.is_symlink():
            raise ComposeError("OUTPUT_EXISTS", "output file already exists; refusing to overwrite")
    except OSError:
        raise err from None
    if candidate.suffix.lower() not in suffixes:
        raise ComposeError("INVALID_PROJECT_PATH", f"unsupported file type; expected one of {sorted(suffixes)}")
    return candidate


def probe_summary(ffprobe: str, path: Path) -> dict[str, Any]:
    try:
        raw = subprocess.run(
            [str(ffprobe), "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(path)],
            capture_output=True, check=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
        data = json.loads(raw)
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        raise ComposeError("PROBE_FAILED", f"ffprobe could not read the media file: {type(exc).__name__}") from None
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise ComposeError("PROBE_FAILED", "file has no video stream")
    try:
        frames = int(video.get("nb_read_frames") or video.get("nb_frames"))
        fps = Fraction(video["r_frame_rate"])
    except (TypeError, ValueError, KeyError, ZeroDivisionError):
        raise ComposeError("PROBE_FAILED", "cannot determine exact frame count / frame rate") from None
    if frames <= 0 or fps <= 0:
        raise ComposeError("PROBE_FAILED", "invalid frame count or frame rate")
    return {
        "width": int(video["width"]), "height": int(video["height"]),
        "fps": str(fps), "frames": frames, "video_codec": video.get("codec_name"),
        "has_audio": audio is not None,
        "audio_codec": (audio or {}).get("codec_name"),
        "audio_sample_rate": int((audio or {}).get("sample_rate") or 0) or None,
        "duration_sec": float(frames / fps),
        "format_duration_sec": float((data.get("format") or {}).get("duration") or 0) or None,
    }


def compose_project_video(
    *, root: Path, project_id: int, segments: list[Any], output: str,
    seam_ms: int | None, ffmpeg: str, ffprobe: str,
) -> dict[str, Any]:
    if not isinstance(segments, list) or not segments:
        raise ComposeError("EMPTY_SEGMENTS", "segments must be a non-empty list")
    if len(segments) < 2:
        raise ComposeError("TOO_FEW_SEGMENTS", "at least 2 segments are required to compose")
    if len(segments) > MAX_SEGMENTS:
        raise ComposeError("TOO_MANY_SEGMENTS", f"at most {MAX_SEGMENTS} segments are allowed")
    if not all(isinstance(s, str) for s in segments):
        raise ComposeError("INVALID_PROJECT_PATH", "every segment must be a path string")
    seam = DEFAULT_SEAM_MS if seam_ms is None else seam_ms
    if isinstance(seam, bool) or not isinstance(seam, int) or not (_SEAM_MIN_MS <= seam <= _SEAM_MAX_MS):
        raise ComposeError("INVALID_SEAM_MS", f"seam_ms must be an integer in [{_SEAM_MIN_MS}, {_SEAM_MAX_MS}]")

    paths = [resolve_project_media(root, project_id, s, must_exist=True, suffixes=SEGMENT_SUFFIXES) for s in segments]
    out = resolve_project_media(root, project_id, output, must_exist=False, suffixes={".mp4"})
    if out in paths:
        raise ComposeError("OUTPUT_IS_SEGMENT", "output must differ from every segment")
    for sidecar in (out.with_suffix(".timeline.json"), out.with_suffix(".joining.mp4"), out.with_suffix(".joining.f32")):
        if sidecar.exists() or sidecar.is_symlink():
            raise ComposeError("OUTPUT_EXISTS", "output sidecar file already exists; refusing to overwrite")

    probes = [probe_summary(ffprobe, p) for p in paths]
    first = probes[0]
    for index, probe in enumerate(probes[1:], start=1):
        for key in ("width", "height", "fps", "has_audio"):
            if probe[key] != first[key]:
                raise ComposeError("SEGMENT_SPEC_MISMATCH", f"segment {index} differs from segment 0 in {key}")

    from .story_concat import concat_native

    try:
        timeline = concat_native([str(p) for p in paths], out, ffmpeg, ffprobe=ffprobe, seam_samples=seam * 48)
    except ComposeError:
        raise
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        # 不吞錯：保留錯誤類型與訊息（訊息由 story_concat 組成，不含專案外路徑）。
        raise ComposeError("COMPOSE_FAILED", f"{type(exc).__name__}: {exc}"[:1200]) from None

    summary = probe_summary(ffprobe, out)
    expected = sum(p["frames"] for p in probes)
    if summary["frames"] != expected:
        out.unlink(missing_ok=True)
        out.with_suffix(".timeline.json").unlink(missing_ok=True)
        raise ComposeError("VERIFY_FAILED", f"output frame count {summary['frames']} != expected {expected}")
    if first["has_audio"] and not summary["has_audio"]:
        out.unlink(missing_ok=True)
        out.with_suffix(".timeline.json").unlink(missing_ok=True)
        raise ComposeError("VERIFY_FAILED", "output has no audio stream")
    return {
        "output_path": str(out),
        "timeline_path": str(out.with_suffix(".timeline.json")),
        "segment_count": len(paths),
        "expected_frames": expected,
        "seam_ms": seam,
        "audio_join": sorted({e.get("audio_join") for e in timeline if e.get("audio_join")}),
        "verification": summary,
        "timeline": timeline,
    }
