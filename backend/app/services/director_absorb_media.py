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
from urllib.parse import quote

from app.services import cutpilot_handoff as handoff
from app.services import director_state as state
from app.services.blocking.runner import VIDEO_NAME

_EXPORT_LOCK = threading.Lock()
_BLOCKING_LOCK = threading.Lock()
_MAX_BLOCKING_IMPORTS = 64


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
        staged.replace(folder / staged.name)
        manifest.replace(folder / manifest.name)
    # W4195：自動抽母帶最後一幀，原子存成 master/episode_end_frame.png。
    end_frame_url = _extract_end_frame(folder / master.name, folder, project_id)
    return {"master_video_url": state.static_url(project_id, "master", master.name),
            "handoff_url": state.static_url(project_id, "master", handoff.HANDOFF_NAME),
            "end_frame_url": end_frame_url,
            "shot_count": len(shots)}


def _extract_end_frame(master: Path, folder: Path, project_id: int) -> str:
    """以 FFmpeg 抽母帶最後一幀（-sseof -0.1 -vframes 1）原子存成 episode_end_frame.png。fail-closed。"""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise MediaUnavailable("ffmpeg not found for end-frame extraction")
    tmp = folder / "episode_end_frame.part.png"
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-y", "-sseof", "-0.1", "-i", str(master),
             "-vframes", "1", "-update", "1", str(tmp)],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        tmp.unlink(missing_ok=True)
        raise MediaUnavailable("end-frame extraction failed") from exc
    if result.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise MediaUnavailable("end-frame extraction produced no image")
    tmp.replace(folder / "episode_end_frame.png")
    return state.static_url(project_id, "master", "episode_end_frame.png")


def blocking_clips(root: Path, project_id: int, source: Path):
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
    return [
        {"name": path.name, "url": state.static_url(project_id, "blocking", quote(path.name, safe=""))}
        for path in sorted(folder.glob("*.mp4"))
        if path.is_file() and path.resolve().is_relative_to(folder.resolve())
    ]
