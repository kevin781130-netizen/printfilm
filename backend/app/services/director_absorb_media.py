"""Local media operations for the director extensions."""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import tempfile
import threading
from fractions import Fraction
from pathlib import Path
from typing import Sequence
from urllib.parse import quote

from app.services import cutpilot_handoff as handoff
from app.services import director_state as state
from app.services.blocking.runner import VIDEO_NAME

_EXPORT_LOCK = threading.Lock()
_BLOCKING_LOCK = threading.Lock()
_MAX_BLOCKING_IMPORTS = 64
_LIVE_WHITEBOX_EXPORTS = Path("D:/AI/tmp/L2_LIVE_PLAY/exports")
_LIVE_WHITEBOX_NAME = re.compile(r"wbox_shot([1-9][0-9]*)_[0-9A-Za-z_-]+\.mp4")


def _publish_live_clips(folder: Path, shot_no: int) -> None:
    # Slice 2 writes wbox_shot<N>_<timestamp>.mp4 after encoding completes.
    for path in sorted(_LIVE_WHITEBOX_EXPORTS.glob(f"wbox_shot{shot_no}_*.mp4"), reverse=True)[:_MAX_BLOCKING_IMPORTS]:
        target = folder / path.name
        if not _LIVE_WHITEBOX_NAME.fullmatch(path.name) or target.exists() or path.is_symlink():
            continue
        try:
            if not path.is_file() or not path.stat().st_size or path.resolve().parent != _LIVE_WHITEBOX_EXPORTS.resolve():
                continue
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".blocking_", dir=folder) as staging:
                copy = Path(staging) / target.name
                shutil.copyfile(path, copy)
                copy.replace(target)
        except OSError:
            # An unavailable local export must not hide Blender clips.
            continue


class MediaUnavailable(RuntimeError):
    pass


def _probe(path):
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise MediaUnavailable("ffprobe is not available")
    try:
        result = subprocess.run([ffprobe, "-v", "error", "-protocol_whitelist", "file",
                                 "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,flac,ogg,aac,aiff",
                                 "-show_streams", "-show_format", "-of", "json", str(path)],
                                capture_output=True, check=True, timeout=30)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("Could not probe media") from exc


def _duration(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Invalid media duration")
    return seconds


def _detect_bpm(path):
    try:
        import librosa

        samples, rate = librosa.load(path, sr=22050, duration=60)
        tempo, _ = librosa.beat.beat_track(y=samples, sr=rate)
        bpm = float(tempo.reshape(-1)[0] if hasattr(tempo, "reshape") else tempo)
        if 30 <= bpm <= 300:
            return bpm
    except Exception:
        # Optional analysis can be unavailable, or an audio codec can be unsupported.
        pass
    return None


def analyze_audio(path, bpm_hint):
    probe = _probe(path)
    if not any(stream["codec_type"] == "audio" for stream in probe.get("streams", [])):
        raise ValueError("An audio stream is required")
    duration = _duration(probe.get("format", {}).get("duration", "nan"))
    detected = _detect_bpm(path) if bpm_hint is None else None
    bpm = bpm_hint or detected or 120.0
    bar = 4 * 60 / bpm
    targets = [duration * fraction for fraction in (0.17, 0.45, 0.83)]
    boundaries = [round(target / bar) * bar for target in targets]
    if not 0 < boundaries[0] < boundaries[1] < boundaries[2] < duration:
        boundaries = targets
    return {"duration_s": duration, "bpm": round(bpm, 2),
            "bpm_source": "hint" if bpm_hint is not None else "detected" if detected else "default",
            "intro_s": 0.0, "verse_s": boundaries[0], "chorus_s": boundaries[1], "outro_s": boundaries[2]}


def _video(probe):
    video = next((stream for stream in probe.get("streams", []) if stream["codec_type"] == "video"), None)
    if video is None:
        raise ValueError("Missing video stream")
    return video


def _video_seconds(probe, video):
    return _duration(video.get("duration") or probe.get("format", {}).get("duration", "nan"))


def _script_shots(workspace):
    shots = workspace.get("shots")
    if not isinstance(shots, list):
        return {}
    return {
        item.get("shot_no", item.get("shotNo", index)): item
        for index, item in enumerate(shots, start=1)
        if isinstance(item, dict) and type(item.get("shot_no", item.get("shotNo", index))) is int
    }


def _dialogue_cues(shot, shot_id, start, span):
    dialogues = shot.get("dialogues", shot.get("dialogue"))
    if not isinstance(dialogues, list):
        return []
    lines = [item for item in dialogues if isinstance(item, dict)
             and isinstance(item.get("text"), str) and item["text"].strip()]
    cues = []
    for index, line in enumerate(lines):
        role = line.get("role_slot", line.get("roleSlot", 1))
        role = role if type(role) is int and 1 <= role <= 3 else 1
        cue_start = start + span * index // len(lines)
        cue_end = start + span * (index + 1) // len(lines)
        if cue_end > cue_start:
            cues.append({"cue_id": f"{shot_id}_line_{index + 1}", "shot_id": shot_id,
                         "start_tick": cue_start, "end_tick": cue_end, "text": line["text"].strip()[:2048],
                         "lang": "und", "speaker_id": f"role{role}", "timing_source": "manual"})
    return cues


def _replace_published(source: Path, target: Path) -> None:
    """W4207：單檔替換（可注入，供測試模擬發布失敗）。"""
    source.replace(target)


def _backup_target(target: Path) -> Path | None:
    """W4211／W4215：備份單一舊檔（可注入，供測試模擬備份失敗）；無舊檔回 None，回備份路徑。
    寫到一半失敗（部分 .bak）時立刻 unlink 該半成品並重拋，絕不殘留不完整備份。"""
    if not target.is_file():
        return None
    backup = target.with_name(target.name + ".bak")
    try:
        shutil.copyfile(target, backup)
    except OSError:
        backup.unlink(missing_ok=True)
        raise
    return backup


def _publish_with_rollback(pairs: Sequence[tuple[Path, Path]]) -> None:
    """W4207／W4211：兩階段發布，不留半套。

    階段一：先完成全部現有舊檔的備份——若任一備份失敗，立刻清理所有已建 .bak
    並拋 MediaUnavailable，絕不進入階段二替換原檔；
    階段二：再逐檔替換——若任一替換失敗，完整從備份回滾所有已替換檔並清理 .bak。
    """
    backups: list[Path | None] = [None] * len(pairs)
    # ---- 階段一：備份 ----
    try:
        for i, (_, target) in enumerate(pairs):
            backups[i] = _backup_target(target)
    except OSError as exc:
        for backup in backups:
            if backup is not None:
                backup.unlink(missing_ok=True)
        raise MediaUnavailable(f"export backup failed (no replacement performed): {exc}") from exc
    # ---- 階段二：替換 ----
    done: list[int] = []
    try:
        for i, (source, target) in enumerate(pairs):
            try:
                _replace_published(source, target)
            except OSError as exc:
                for j in reversed(done):
                    old_target = pairs[j][1]
                    if backups[j] is not None:
                        shutil.copyfile(backups[j], old_target)
                    else:
                        old_target.unlink(missing_ok=True)
                raise MediaUnavailable(f"export publish failed (rolled back): {exc}") from exc
            done.append(i)
    finally:
        for backup in backups:
            if backup is not None:
                backup.unlink(missing_ok=True)


def export_master(root: Path, project_id: int):
    status = state.status(root, project_id)
    master = state.assembled_path(root, project_id)
    if not master.is_file():
        raise ValueError("Assembled video is required before exporting")
    workspace = state.load_workspace(root, project_id) or {}
    if workspace.get("no_subtitles", workspace.get("noSubtitles")) is False or workspace.get("burnSubtitles") is True:
        raise ValueError("The workspace requests subtitles; assemble a clean master first")
    if status["assembled_stale"] or not status["shots"]:
        raise ValueError("Assemble the current shots before exporting")
    script = _script_shots(workspace)
    folder = master.parent / "master"
    folder.mkdir(parents=True, exist_ok=True)
    with _EXPORT_LOCK, tempfile.TemporaryDirectory(prefix=".export_", dir=folder) as staging:
        staged = Path(staging) / master.name
        shutil.copyfile(master, staged)
        probe = _probe(staged)
        if any(stream["codec_type"] == "subtitle" for stream in probe.get("streams", [])):
            raise ValueError("The assembled video contains a subtitle stream")
        video = _video(probe)
        fps = Fraction(video["avg_frame_rate"])
        step = handoff.ticks_per_frame(fps.numerator, fps.denominator)
        frame_count = int(video.get("nb_frames") or round(_video_seconds(probe, video) * fps))
        shot_frames = []
        for shot in status["shots"]:
            path = state.resolve_shot_path(root, project_id, shot["shot_no"])
            shot_probe = _probe(path)
            shot_frames.append(max(1, round(_video_seconds(shot_probe, _video(shot_probe)) * fps)))
        difference = frame_count - sum(shot_frames)
        if abs(difference) > len(shot_frames) or shot_frames[-1] + difference <= 0:
            raise ValueError("Assembled video duration does not match the current shot files")
        shot_frames[-1] += difference
        shots, cues, assets = [], [], []
        offset = 0
        for shot, frames in zip(status["shots"], shot_frames, strict=True):
            number = shot["shot_no"]
            shot_id = f"shot_{number:03d}"
            duration = float(frames / fps)
            shots.append({"shot_id": shot_id, "duration_sec": duration})
            assets.append({"shot_id": shot_id, "duration_s": duration, "url": shot["url"]})
            span = frames * step
            cues.extend(_dialogue_cues(script.get(number, {}), shot_id, offset, span))
            offset += span
        doc = handoff.build_cutpilot_handoff(
            project_id=project_id, sequence_id=f"director-{project_id}", source_revision=f"export-{master.stat().st_mtime_ns}",
            model_metadata={"director_shots": assets, "no_subtitles": True, "dialogue_timing": "estimated"},
            master_path=staged, master_name=staged.name, fps_num=fps.numerator, fps_den=fps.denominator,
            width=video["width"], height=video["height"], shots=shots, dialogue=cues,
        )
        manifest = handoff.write_cutpilot_handoff(Path(staging), doc)
        # W4203：在同一 _EXPORT_LOCK＋暫存目錄內抽「真正的最後一幀」；母帶／handoff／end_frame 全部
        # 成功後才一起原子發布，任一失敗則暫存整体丢弃（不留下半套新產物、舊 handoff 不被覆寫）。
        end_staged = _extract_end_frame(staged, Path(staging), frame_count)
        # W4207：發布三檔（母帶、handoff、end_frame）——先備份舊檔，任一替換失敗即完整回滾，
        # 還原所有舊檔不留半套（失败以 MediaUnavailable fail-closed）。
        try:
            _publish_with_rollback([(staged, folder / staged.name),
                                    (manifest, folder / manifest.name),
                                    (end_staged, folder / "episode_end_frame.png")])
        except OSError as exc:
            raise MediaUnavailable(f"master export publish failed (rolled back): {exc}") from exc
    return {"master_video_url": state.static_url(project_id, "master", master.name),
            "handoff_url": state.static_url(project_id, "master", handoff.HANDOFF_NAME),
            "end_frame_url": state.static_url(project_id, "master", "episode_end_frame.png"),
            "shot_count": len(shots)}


def _extract_end_frame(master: Path, staging: Path, frame_count: int) -> Path:
    """W4203：抽母帶「真正的最後一幀」（select=eq(n,last_idx)，last_idx=frame_count-1）到暫存目錄。
    fail-closed：ffmpeg 缺失、執行失敗或無產出皆拋 MediaUnavailable（呼叫端不發布任何半套產物）。"""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise MediaUnavailable("ffmpeg not found for end-frame extraction")
    last_idx = max(0, frame_count - 1)
    target = staging / "episode_end_frame.png"
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-y", "-i", str(master),
             "-vf", f"select=eq(n\\,{last_idx})", "-fps_mode", "passthrough",
             "-frames:v", "1", "-update", "1", str(target)],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        target.unlink(missing_ok=True)
        raise MediaUnavailable("end-frame extraction failed") from exc
    if result.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        target.unlink(missing_ok=True)
        raise MediaUnavailable("end-frame extraction produced no image")
    return target


def blocking_clips(root: Path, project_id: int, source: Path, shot_no: int | None = None):
    folder = state.project_dir(root, project_id) / "blocking"
    if not folder.resolve().is_relative_to(root):
        raise ValueError("Blocking folder escapes static root")
    with _BLOCKING_LOCK:
        published = sum(path.is_file() for path in folder.glob("blocking-*.mp4"))
        for path in sorted(source.glob(f"*/{VIDEO_NAME}"), reverse=True):
            job_id = path.parent.name
            if not re.fullmatch(r"[0-9a-f]{32}", job_id) or not path.is_file():
                continue
            if not path.resolve().is_relative_to(source.resolve()):
                continue
            target = folder / f"blocking-{job_id}.mp4"
            if target.exists() or published >= _MAX_BLOCKING_IMPORTS:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".blocking_", dir=folder) as staging:
                copy = Path(staging) / target.name
                shutil.copyfile(path, copy)
                copy.replace(target)
            published += 1
        if shot_no is not None:
            _publish_live_clips(folder, shot_no)
    return [
        {"name": path.name, "url": state.static_url(project_id, "blocking", quote(path.name, safe=""))}
        for path in sorted(folder.glob("*.mp4"))
        if path.is_file() and path.resolve().is_relative_to(folder.resolve())
        and (not path.name.startswith("wbox_shot") or
             (shot_no is not None and path.name.startswith(f"wbox_shot{shot_no}_")
              and _LIVE_WHITEBOX_NAME.fullmatch(path.name)))
    ]
