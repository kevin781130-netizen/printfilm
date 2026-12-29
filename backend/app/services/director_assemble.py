"""導演台組裝：依 shot_no 串接各鏡影片，並依產出模式混入配樂。

短劇（bed）：配樂墊底，音量 0.25；MV（lead）：音樂主導，音量 1.0。
各鏡自帶音軌不混入（避免雙聲）；沒有配樂則輸出無音軌成片。任何缺檔／重複序號／ffmpeg 失敗都 fail-closed。
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Sequence

MUSIC_GAIN = {"bed": 0.25, "lead": 1.0}
FPS = 24


class AssembleError(RuntimeError):
    pass


def music_gain(role: str) -> float:
    if role not in MUSIC_GAIN:
        raise ValueError(f"未知配樂角色：{role}")
    return MUSIC_GAIN[role]


def _canvas(ffmpeg: str, clip: Path) -> tuple[int, int]:
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", str(clip)], capture_output=True, text=True, timeout=60)
    m = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", r.stderr)
    if not m:
        raise AssembleError(f"讀不到影片尺寸：{clip.name}")
    w, h = int(m[1]) // 2 * 2, int(m[2]) // 2 * 2
    return w, h


def assemble(clips: Sequence[tuple[int, Path]], out: Path, *, music: Path | None, role: str, ffmpeg: str, timeout: int = 900) -> Path:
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
    cmd = [ffmpeg, "-hide_banner", "-y"]
    if music is not None:
        cmd += ["-stream_loop", "-1", "-i", str(music)]  # 配樂為 0 號輸入，影片從 1 起
    for _, p in ordered:
        cmd += ["-i", str(p)]
    off = 1 if music is not None else 0
    parts = [
        f"[{i + off}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={FPS}[v{i}]"
        for i in range(len(ordered))
    ]
    parts.append("".join(f"[v{i}]" for i in range(len(ordered))) + f"concat=n={len(ordered)}:v=1:a=0[v]")
    if music is not None:
        parts.append(f"[0:a]volume={gain},afade=t=in:d=0.5[a]")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out.parent, suffix=".part.mp4")
    os.close(fd)
    tmp = Path(tmp_name)
    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]"]
    if music is not None:
        cmd += ["-map", "[a]", "-c:a", "aac", "-shortest"]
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
