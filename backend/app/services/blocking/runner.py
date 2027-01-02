"""白模走位預演 runner：經 env ``BLENDER_BIN`` 呼叫 Blender headless 並驗證輸出。

- **不寫死任何個人本機路徑**：Blender 執行檔只能來自显式參數或 ``BLENDER_BIN`` 環境變數；
  缺漏即 ``BLENDER_BIN_MISSING``（fail-closed，不猜測安裝位置）。
- 呼叫形態：``blender --background --python blender_blocking_script.py -- spec.json out_dir``。
- 輸出目錄必須全新或為空；PNG 序列放 ``render/``，ffmpeg 封裝 ``blocking_preview.mp4``，再獨立解碼驗證幀數與 RGB 變異數。
- 驗證：manifest.json 幀數＝round(duration_sec×24)、逐幀 PNG 存在且非零、
  逐幀平均亮度 > 門檻（非黑屏）、時長一致。任何一項不過即 ``BlockingRenderError``。
- 純 stdlib（subprocess/json/os/tempfile/time）；本模組不在 Blender 內执行，可被一般 Python import。
- W4782：manifest.json 由 Blender 脚本写於 ``<out_dir>/render/manifest.json``（每鏡一份、runner 回讀驗證）；
  ``run_batch`` 另落盤彙總 ``<out_root>/batch_manifest.json``；``warmup_render`` 提供批次前暖機
  （最小 dummy 渲染，absorb 首跑 llvmpipe/shader 与首次启动成本——W4768 實測：cold 301.7s vs warm 15.5s）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .schema import FPS, BlockingSpecError, load_spec_file, spec_has_motion, total_frames_for, validate_spec

DEFAULT_TIMEOUT_SEC = 600
MIN_MEAN_LUMINANCE = 5.0  # 0..255 平均亮度下限；Workbench 浅灰场景远高于此，黑屏≈0
MIN_FRAME_VARIANCE = 1.0  # 解碼後每幀「單一通道的空間變異數」下限（取 R/G/B 最大者）；任何純色幀（含純紅／綠／藍）= 0
MIN_MOTION_MEAN_ABS_DIFF = 0.02  # 相鄰幀（64x36 RGB）平均絕對差下限；spec 有動作卻完全凍結時 < 此值
OUT_ROOT_ENV = "BLOCKING_OUTPUT_ROOT"
ENCODE_TIMEOUT_SEC = 300
_PROBE_W, _PROBE_H = 64, 36
VIDEO_NAME = "blocking_preview.mp4"


class BlockingRenderError(ValueError):
    """穩定錯誤碼（``CODE: message``）；呼叫端可映射為 HTTP/MCP 錯誤。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def resolve_blender_bin(explicit: str | None = None) -> str:
    """解析 Blender 執行檔：显式參數 > ``BLENDER_BIN``；缺漏/不存在一律 fail-closed。"""
    candidate = (explicit or os.environ.get("BLENDER_BIN", "")).strip()
    if not candidate:
        raise BlockingRenderError(
            "BLENDER_BIN_MISSING",
            "set BLENDER_BIN to the Blender executable path (no built-in default)",
        )
    path = Path(candidate)
    if not path.is_file():
        raise BlockingRenderError("BLENDER_BIN_NOT_FOUND", "BLENDER_BIN does not point to a file")
    return str(path)


def resolve_ffmpeg_bin(explicit: str | None = None) -> str:
    """解析 ffmpeg：显式參數 > ``FFMPEG_BIN`` > PATH 上的 ffmpeg；找不到即 fail-closed。"""
    candidate = (explicit or os.environ.get("FFMPEG_BIN", "")).strip() or (shutil.which("ffmpeg") or "")
    if not candidate or not Path(candidate).is_file():
        raise BlockingRenderError("FFMPEG_NOT_FOUND", "set FFMPEG_BIN or put ffmpeg on PATH")
    return candidate


def _encode_mp4(ffmpeg: str, frames_dir: Path, video: Path) -> None:
    cmd = [ffmpeg, "-v", "error", "-y", "-framerate", str(FPS), "-i", str(frames_dir / "frame_%04d.png"),
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", "-r", str(FPS), "-an", str(video)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=ENCODE_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        raise BlockingRenderError("FFMPEG_TIMEOUT", "mp4 encode timed out") from None
    except OSError as exc:
        raise BlockingRenderError("FFMPEG_SPAWN_FAILED", type(exc).__name__) from None
    if proc.returncode != 0 or not video.is_file() or video.stat().st_size == 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-2:]
        raise BlockingRenderError("FFMPEG_FAILED", f"exit {proc.returncode}: {' | '.join(tail)[:300]}")


def probe_video(ffmpeg: str, video: Path) -> tuple[int, list[float]]:
    """獨立解碼 MP4 → (幀數, 每幀最大單通道空間變異數)；不信任 Blender 自報數字。"""
    count, variances, _ = decode_probe(ffmpeg, video)
    return count, variances


def decode_probe(ffmpeg: str, video: Path) -> tuple[int, list[float], list[float]]:
    """解碼成 64x36 RGB → (幀數, 每幀 max(var_R, var_G, var_B), 相鄰幀平均絕對差)。

    每個通道各自計算「空間」變異數：純紅 (255,0,0) 的 R／G／B 各自皆為常數，變異數全為 0，會被擋下
    （把三通道交錯混算會因通道間差異而誤判為有內容）。
    """
    cmd = [ffmpeg, "-v", "error", "-i", str(video), "-vf", f"scale={_PROBE_W}:{_PROBE_H}:flags=area,format=rgb24",
           "-f", "rawvideo", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=ENCODE_TIMEOUT_SEC)
    except (subprocess.TimeoutExpired, OSError):
        raise BlockingRenderError("VIDEO_DECODE_FAILED", "cannot decode output mp4") from None
    size = _PROBE_W * _PROBE_H * 3
    data = proc.stdout
    if proc.returncode != 0 or not data or len(data) % size != 0:
        raise BlockingRenderError("VIDEO_DECODE_FAILED", "decoded stream is empty or misaligned")
    pixels = _PROBE_W * _PROBE_H
    variances: list[float] = []
    prev: bytes | None = None
    motions: list[float] = []
    for offset in range(0, len(data), size):
        frame = data[offset:offset + size]
        worst = 0.0
        for channel in range(3):
            plane = frame[channel::3]
            mean = sum(plane) / pixels
            worst = max(worst, sum((b - mean) ** 2 for b in plane) / pixels)
        variances.append(worst)
        if prev is not None:
            motions.append(sum(abs(a - b) for a, b in zip(frame, prev)) / size)
        prev = frame
    return len(data) // size, variances, motions


def _checked_out_dir(out_dir: str | Path, allowed_root: str | Path | None) -> Path:
    """拒絕 ``..`` 穿越；有 allowed_root（參數或環境變數 BLOCKING_OUTPUT_ROOT）時，解析後必須落在其下。"""
    raw = Path(out_dir)
    if ".." in raw.parts:
        raise BlockingRenderError("OUT_DIR_TRAVERSAL", "out_dir must not contain '..' segments")
    root_value = allowed_root if allowed_root is not None else (os.environ.get(OUT_ROOT_ENV, "").strip() or None)
    if root_value is None:
        return raw
    try:
        root = Path(root_value).resolve()
        resolved = raw.resolve()  # 會跟隨 symlink／junction：指向根目錄外的連結解析後即落在外部
        resolved.relative_to(root)
    except (OSError, ValueError):
        raise BlockingRenderError("OUT_DIR_OUTSIDE_ROOT", "out_dir must resolve inside the allowed root") from None
    if resolved == root:
        raise BlockingRenderError("OUT_DIR_OUTSIDE_ROOT", "out_dir must be a sub-directory of the allowed root")
    return resolved


def script_path() -> Path:
    return Path(__file__).with_name("blender_blocking_script.py")


def run_blocking_preview(
    spec: dict[str, Any] | str | Path,
    out_dir: str | Path,
    *,
    blender_bin: str | None = None,
    ffmpeg_bin: str | None = None,
    allowed_root: str | Path | None = None,
    timeout: float = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """驗證契約→呼叫 Blender→驗證輸出；回傳 {output_dir, frame_count, duration_sec, manifest}。

    ``spec`` 可為已驗證前的 dict（會先 validate）或 JSON 檔路徑。
    """
    try:
        validated = validate_spec(spec) if isinstance(spec, dict) else load_spec_file(spec)
    except BlockingSpecError:
        raise
    blender = resolve_blender_bin(blender_bin)
    ffmpeg = resolve_ffmpeg_bin(ffmpeg_bin)
    destination = _checked_out_dir(out_dir, allowed_root)
    if destination.exists():
        # 舊檔（殘留的幀／manifest）可能讓驗證誤放行；一律要求全新或空目錄。
        if not destination.is_dir() or any(destination.iterdir()):
            raise BlockingRenderError("OUT_DIR_NOT_EMPTY", "out_dir must not exist or must be an empty directory")
    else:
        try:
            destination.mkdir(parents=True, exist_ok=False)  # 原子建立：與他人同時建立時不會誤用既有目錄
        except FileExistsError:
            raise BlockingRenderError("OUT_DIR_NOT_EMPTY", "out_dir appeared concurrently") from None
    render_dir = destination / "render"
    spec_file = destination / "blocking_spec.json"
    spec_file.write_text(json.dumps(validated, ensure_ascii=False, indent=2), encoding="utf-8")

    command = [
        blender,
        "--background",
        "--factory-startup",   # 不載入使用者的 startup 設定／附加元件，維持可重現
        "--disable-autoexec",  # 不自動執行 .blend 內嵌腳本
        "--python",
        str(script_path()),
        "--",
        str(spec_file),
        str(render_dir),
    ]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise BlockingRenderError("BLENDER_TIMEOUT", f"Blender exceeded {timeout:.0f}s") from None
    except OSError as exc:
        raise BlockingRenderError("BLENDER_SPAWN_FAILED", type(exc).__name__) from None
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        raise BlockingRenderError(
            "BLENDER_FAILED",
            f"exit {proc.returncode}: {' | '.join(tail)[:400] or 'no output'}",
        )

    manifest_file = render_dir / "manifest.json"
    if not manifest_file.is_file():
        raise BlockingRenderError("MISSING_MANIFEST", "Blender finished but manifest.json is absent")
    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise BlockingRenderError("BAD_MANIFEST", "manifest.json is unreadable or not valid JSON") from None

    expected_frames = total_frames_for(validated)
    if manifest.get("frame_count") != expected_frames:
        raise BlockingRenderError(
            "FRAME_COUNT_MISMATCH",
            f"manifest frame_count={manifest.get('frame_count')!r} expected {expected_frames}",
        )
    if manifest.get("fps") != FPS:
        raise BlockingRenderError("FPS_MISMATCH", f"manifest fps={manifest.get('fps')!r} expected {FPS}")
    duration = manifest.get("duration_sec")
    if not isinstance(duration, (int, float)) or abs(float(duration) - expected_frames / FPS) > 1e-6:
        raise BlockingRenderError("DURATION_MISMATCH", f"manifest duration_sec={duration!r} inconsistent")

    means = manifest.get("per_frame_mean_luminance")
    if not isinstance(means, list) or len(means) != expected_frames:
        raise BlockingRenderError("BAD_MEANS", "per_frame_mean_luminance missing or wrong length")
    for index, mean in enumerate(means):
        if not isinstance(mean, (int, float)) or not (MIN_MEAN_LUMINANCE <= float(mean) <= 255.0):
            raise BlockingRenderError(
                "BLACK_FRAME",
                f"frame {index + 1} mean luminance {mean!r} outside [{MIN_MEAN_LUMINANCE}, 255]",
            )

    for index in range(expected_frames):
        png = render_dir / f"frame_{index + 1:04d}.png"
        if not png.is_file() or png.stat().st_size == 0:
            raise BlockingRenderError("MISSING_FRAME", f"frame file absent or empty: {png.name}")

    video = destination / VIDEO_NAME
    _encode_mp4(ffmpeg, render_dir, video)
    decoded_frames, variances, motions = decode_probe(ffmpeg, video)
    if decoded_frames != expected_frames:
        raise BlockingRenderError("VIDEO_FRAME_COUNT_MISMATCH", f"mp4 has {decoded_frames} frames, expected {expected_frames}")
    for index, var in enumerate(variances):
        if not var > MIN_FRAME_VARIANCE:  # 也擋 NaN
            raise BlockingRenderError("BLANK_FRAME", f"decoded frame {index + 1} RGB variance {var:.3f} <= {MIN_FRAME_VARIANCE}")

    if spec_has_motion(validated) and decoded_frames > 1 and not max(motions) > MIN_MOTION_MEAN_ABS_DIFF:
        raise BlockingRenderError(
            "FROZEN_PREVIEW",
            f"spec has movement but decoded frames are static (max adjacent diff {max(motions):.4f})",
        )

    return {
        "output_dir": str(destination),
        "max_adjacent_diff": max(motions) if motions else 0.0,
        "video_path": str(video),
        "frames_dir": str(render_dir),
        "frame_count": expected_frames,
        "video_frames": decoded_frames,
        "duration_sec": expected_frames / FPS,
        "min_frame_variance": min(variances),
        "manifest": manifest,
    }


def warmup_spec() -> dict[str, Any]:
    """暖機用最小 spec：0.25s（schema 下限）＝6 幀、靜態單相機、單角色。"""
    return {
        "fps": FPS,
        "duration_sec": 0.25,
        "scene": {"width_m": 4.0, "depth_m": 4.0},
        "characters": [{"id": "warmup", "color": "#9a9a9a",
                        "path": [{"frame": 0, "position": [0.0, 0.0], "yaw_deg": 0.0}]}],
        "camera": {"lens_mm": 35.0,
                   "path": [{"frame": 0, "position": [0.0, -6.0, 1.5],
                             "yaw_deg": 0.0, "pitch_deg": 0.0}]},
    }


def warmup_render(blender_bin: str | None = None, *, timeout: float = DEFAULT_TIMEOUT_SEC,
                  out_dir: str | Path | None = None) -> dict[str, Any]:
    """暖機：以與正式渲染相同的 Blender 呼叫形態渲一段最小 dummy。

    目的：真正冷機上首次 Blender 渲染的成本（llvmpipe/shader 初始化、首次启动；
    W4768 實測 cold 301.7s vs 同內容 warm 15.5s）由 dummy 一次 absorbed，
    批次内所有正式渲染命中暖缓存。只要求 Blender rc=0 且 render/manifest.json 存在；
    不做 ffmpeg/解碼驗證（暖機不產出交付物）。out_dir 預設系統暫存、用後可刪。
    """
    blender = resolve_blender_bin(blender_bin)
    validated = validate_spec(warmup_spec())  # fail-closed：暖機 spec 自身必須過驗證
    dest = Path(out_dir) if out_dir is not None else Path(tempfile.mkdtemp(prefix="blocking-warmup-"))
    dest.mkdir(parents=True, exist_ok=True)
    spec_file = dest / "warmup_spec.json"
    spec_file.write_text(json.dumps(validated, ensure_ascii=False, indent=2), encoding="utf-8")
    render_dir = dest / "render"
    command = [blender, "--background", "--factory-startup", "--disable-autoexec",
               "--python", str(script_path()), "--", str(spec_file), str(render_dir)]
    t0 = time.time()
    try:
        proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise BlockingRenderError("WARMUP_TIMEOUT", f"warmup Blender exceeded {timeout:.0f}s") from None
    except OSError as exc:
        raise BlockingRenderError("WARMUP_SPAWN_FAILED", type(exc).__name__) from None
    elapsed = round(time.time() - t0, 1)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        raise BlockingRenderError("WARMUP_FAILED",
                                  f"exit {proc.returncode}: {' | '.join(tail)[:400] or 'no output'}")
    manifest_file = render_dir / "manifest.json"
    if not manifest_file.is_file():
        raise BlockingRenderError("WARMUP_NO_MANIFEST", "warmup render finished but manifest.json absent")
    return {"elapsed_sec": elapsed, "output_dir": str(dest), "blender": blender}


def run_batch(specs: list[dict[str, Any]], out_root: str | Path, *,
              blender_bin: str | None = None, ffmpeg_bin: str | None = None,
              allowed_root: str | Path | None = None, warmup: bool = True,
              timeout: float = DEFAULT_TIMEOUT_SEC) -> dict[str, Any]:
    """批次逐鏡渲染：暖機（可選）→逐鏡 run_blocking_preview→彙總落盤。

    specs：``[{"name": "shot1", "spec": {...}}, ...]``（name 作子目錄與彙總鍵）。
    彙總 ``<out_root>/batch_manifest.json``：{warmup, shots:[{name, elapsed_sec, output_dir,
    frame_count, duration_sec, manifest_path, fps, object_count, resolution, luminance_min/max/mean}]}。
    每鏡 manifest 本體仍在各自 ``<out>/render/manifest.json``（Blender 脚本写、runner 驗證）。
    """
    root = Path(out_root)
    root.mkdir(parents=True, exist_ok=True)
    batch: dict[str, Any] = {"warmup": None, "shots": []}
    if warmup:
        w = warmup_render(blender_bin, timeout=timeout)
        batch["warmup"] = w
    for item in specs:
        name = item.get("name")
        if (not isinstance(name, str) or not name or ".." in Path(name).parts
                or "/" in name or "\\" in name or ":" in name):
            raise BlockingRenderError("BATCH_BAD_NAME", f"batch spec name invalid: {name!r}")
        t0 = time.time()
        res = run_blocking_preview(item["spec"], root / name, blender_bin=blender_bin,
                                   ffmpeg_bin=ffmpeg_bin, allowed_root=allowed_root, timeout=timeout)
        elapsed = round(time.time() - t0, 1)
        m = res.get("manifest") or {}
        lum = m.get("per_frame_mean_luminance") or []
        batch["shots"].append({
            "name": name, "elapsed_sec": elapsed, "output_dir": res["output_dir"],
            "frame_count": res["frame_count"], "duration_sec": res["duration_sec"],
            "manifest_path": str(Path(res["output_dir"]) / "render" / "manifest.json"),
            "fps": m.get("fps"), "object_count": m.get("object_count"),
            "resolution": m.get("resolution"),
            "luminance_min": min(lum) if lum else None,
            "luminance_max": max(lum) if lum else None,
            "luminance_mean": round(sum(lum) / len(lum), 2) if lum else None,
        })
    batch_file = root / "batch_manifest.json"
    batch_file.write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding="utf-8")
    batch["batch_manifest"] = str(batch_file)
    return batch