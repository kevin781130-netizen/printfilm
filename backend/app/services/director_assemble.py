"""導演台組裝：依 shot_no 串接各鏡影片，並依產出模式混入配樂。

短劇（bed）：配樂墊底，音量 0.25；MV（lead）：音樂主導，音量 1.0。
各鏡自帶音軌不混入（避免雙聲）；沒有配樂則輸出無音軌成片。任何缺檔／重複序號／ffmpeg 失敗都 fail-closed。

W4140 聲音模式（audio_mode，向後相容：未傳時維持 role 舊行為）：
bed／lead 同上；original 保留各鏡原聲（無音軌的鏡以靜音安全補齊，不崩潰）；mute 輸出無音軌。
voiceover（旁白）與背景（配樂或原聲）以 amix 混音，背景壓低至 VOICEOVER_BG_GAIN。
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Sequence

MUSIC_GAIN = {"bed": 0.25, "lead": 1.0}
AUDIO_MODES = {"bed", "lead", "original", "mute"}
VOICEOVER_BG_GAIN = 0.15  # 有旁白時背景（配樂／原聲）壓低至此時音量
FPS = 24


class AssembleError(RuntimeError):
    pass


def music_gain(role: str) -> float:
    if role not in MUSIC_GAIN:
        raise ValueError(f"未知配樂角色：{role}")
    return MUSIC_GAIN[role]


def _has_audio(ffmpeg: str, path: Path) -> bool:
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True, timeout=60)
    return "Audio:" in r.stderr


def _video_duration(ffmpeg: str, path: Path) -> float:
    exe = Path(ffmpeg)
    ffprobe = exe.with_name("ffprobe" + exe.suffix)
    try:
        result = subprocess.run(
            [str(ffprobe), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, check=True, timeout=60,
        )
        duration = float(result.stdout.strip())
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("invalid video duration")
        return duration
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise AssembleError(f"Cannot read video stream duration: {path.name}") from exc


def _canvas(ffmpeg: str, clip: Path) -> tuple[int, int]:
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", str(clip)], capture_output=True, text=True, timeout=60)
    m = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", r.stderr)
    if not m:
        raise AssembleError(f"讀不到影片尺寸：{clip.name}")
    w, h = int(m[1]) // 2 * 2, int(m[2]) // 2 * 2
    return w, h


def assemble(clips: Sequence[tuple[int, Path]], out: Path, *, music: Path | None, role: str, ffmpeg: str,
             timeout: int = 900, audio_mode: str | None = None, voiceover: Path | None = None) -> Path:
    if audio_mode is not None and audio_mode not in AUDIO_MODES:
        raise AssembleError(f"未知聲音模式：{audio_mode}")
    if voiceover is not None and not Path(voiceover).is_file():
        raise AssembleError("旁白檔不存在")
    gain = music_gain(role)
    if not clips:
        raise AssembleError("沒有可組裝的鏡頭")
    nos = [n for n, _ in clips]
    if len(set(nos)) != len(nos):
        raise AssembleError("鏡頭序號重複")
    ordered = sorted(clips, key=lambda c: c[0])
    for n, p in ordered:
        if not Path(p).is_file():
            raise AssembleError(f"第 {n} 鏡影片不存在")
    if music is not None and not Path(music).is_file():
        raise AssembleError("配樂檔不存在")
    w, h = _canvas(ffmpeg, Path(ordered[0][1]))

    # ---- 輸入配置：配樂（若有）→ 旁白（若有）→ 各鏡 →（original 模式的靜音補齊）----
    cmd = [ffmpeg, "-hide_banner", "-y"]
    idx = 0
    music_idx = None
    if music is not None:
        cmd += ["-stream_loop", "-1", "-i", str(music)]
        music_idx = idx
        idx += 1
    vo_idx = None
    if voiceover is not None:
        cmd += ["-i", str(voiceover)]
        vo_idx = idx
        idx += 1
    clip_idx = []
    for _, p in ordered:
        cmd += ["-i", str(p)]
        clip_idx.append(idx)
        idx += 1
    original_audio_inputs: list[list[int]] = []
    video_durations: list[float] = []
    if audio_mode == "original":
        dialogue_dir = Path(out).parent / "audio"
        for i, (shot_no, p) in enumerate(ordered):
            dur = max(1, round(_video_duration(ffmpeg, Path(p)) * FPS)) / FPS
            video_durations.append(dur)
            dialogue = [dialogue_dir / f"shot_{shot_no:03d}_role{role_slot}.wav"
                        for role_slot in (1, 2, 3)]
            dialogue_inputs = []
            for wav in dialogue:
                if wav.is_file():
                    cmd += ["-i", str(wav)]
                    dialogue_inputs.append(idx)
                    idx += 1
            if dialogue_inputs:
                original_audio_inputs.append(dialogue_inputs)
            elif _has_audio(ffmpeg, Path(p)):
                original_audio_inputs.append([clip_idx[i]])
            else:
                cmd += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
                original_audio_inputs.append([idx])
                idx += 1

    # ---- 影片：逐鏡正規化後串接 ----
    parts = [
        f"[{clip_idx[i]}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS}[v{i}]"
        for i in range(len(ordered))
    ]
    if audio_mode == "original":
        audio_format = "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo"
        for i, inputs in enumerate(original_audio_inputs):
            if len(inputs) == 1:
                source = f"[{inputs[0]}:a:0]"
                filters = f"{audio_format},"
            else:
                streams = []
                for role_index, input_index in enumerate(inputs):
                    label = f"[dialogue{i}_{role_index}]"
                    parts.append(f"[{input_index}:a:0]{audio_format},asetpts=PTS-STARTPTS{label}")
                    streams.append(label)
                source = f"[dialogue{i}]"
                parts.append(f"{''.join(streams)}concat=n={len(streams)}:v=0:a=1{source}")
                filters = ""
            parts.append(f"{source}{filters}apad,atrim=duration={video_durations[i]:.9f}[a{i}]")
        seq = "".join(f"[v{i}][a{i}]" for i in range(len(ordered)))
        parts.append(f"{seq}concat=n={len(ordered)}:v=1:a=1[v][oa]")
    else:
        parts.append("".join(f"[v{i}]" for i in range(len(ordered))) + f"concat=n={len(ordered)}:v=1:a=0[v]")

    # ---- 音訊：背景（配樂或原聲）＋旁白 amix（背景壓低）----
    has_music_bg = music_idx is not None and audio_mode in (None, "bed", "lead")
    bg = None
    if has_music_bg:
        base = MUSIC_GAIN[audio_mode] if audio_mode in ("bed", "lead") else gain
        g = VOICEOVER_BG_GAIN if vo_idx is not None else base
        parts.append(f"[{music_idx}:a]volume={g},afade=t=in:d=0.5[mus]")
        bg = "[mus]"
    if audio_mode == "original":
        bg = "[oa]"
    vo = None
    if vo_idx is not None:
        parts.append(f"[{vo_idx}:a]volume=1.0[voa]")
        vo = "[voa]"
    final_audio = None
    if bg is not None and vo is not None:
        src = bg
        if audio_mode == "original":
            parts.append(f"[oa]volume={VOICEOVER_BG_GAIN}[oad]")
            src = "[oad]"
        parts.append(f"{src}[voa]amix=inputs=2:duration=longest:normalize=0[a]")
        final_audio = "[a]"
    elif bg is not None:
        final_audio = bg
    elif vo is not None:
        final_audio = vo

    if audio_mode == "original":
        parts.append(f"{final_audio}atrim=duration={sum(video_durations):.9f}[original_audio]")
        final_audio = "[original_audio]"

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out.parent, suffix=".part.mp4")
    os.close(fd)
    tmp = Path(tmp_name)
    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]"]
    if final_audio is not None:
        cmd += ["-map", final_audio, "-c:a", "aac"]
        if audio_mode != "original":
            cmd.append("-shortest")
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 512:
            raise AssembleError("ffmpeg 組裝失敗")
        tmp.replace(out)
    except subprocess.TimeoutExpired as exc:
        raise AssembleError("ffmpeg 組裝逾時") from exc
    finally:
        tmp.unlink(missing_ok=True)
    return out
