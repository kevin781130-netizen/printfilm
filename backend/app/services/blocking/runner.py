"""白模走位預演 runner：經 env ``BLENDER_BIN`` 呼叫 Blender headless 並驗證輸出。

- **不寫死任何個人本機路徑**：Blender 執行檔只能來自显式參數或 ``BLENDER_BIN`` 環境變數；
  缺漏即 ``BLENDER_BIN_MISSING``（fail-closed，不猜測安裝位置）。
- 呼叫形態：``blender --background --python blender_blocking_script.py -- spec.json out_dir``。
- 驗證：manifest.json 幀數＝round(duration_sec×24)、逐幀 PNG 存在且非零、
  逐幀平均亮度 > 門檻（非黑屏）、時長一致。任何一項不過即 ``BlockingRenderError``。
- 純 stdlib（subprocess/json/os）；本模組不在 Blender 內执行，可被一般 Python import。
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .schema import FPS, BlockingSpecError, load_spec_file, total_frames_for, validate_spec

DEFAULT_TIMEOUT_SEC = 600
MIN_MEAN_LUMINANCE = 5.0  # 0..255 平均亮度下限；Workbench 浅灰场景远高于此，黑屏≈0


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


def script_path() -> Path:
    return Path(__file__).with_name("blender_blocking_script.py")


def run_blocking_preview(
    spec: dict[str, Any] | str | Path,
    out_dir: str | Path,
    *,
    blender_bin: str | None = None,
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
    destination = Path(out_dir)
    destination.mkdir(parents=True, exist_ok=True)
    spec_file = destination / "blocking_spec.json"
    spec_file.write_text(json.dumps(validated, ensure_ascii=False, indent=2), encoding="utf-8")

    command = [
        blender,
        "--background",
        "--python",
        str(script_path()),
        "--",
        str(spec_file),
        str(destination),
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

    manifest_file = destination / "manifest.json"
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
        png = destination / f"frame_{index + 1:04d}.png"
        if not png.is_file() or png.stat().st_size == 0:
            raise BlockingRenderError("MISSING_FRAME", f"frame file absent or empty: {png.name}")

    return {
        "output_dir": str(destination),
        "frame_count": expected_frames,
        "duration_sec": expected_frames / FPS,
        "manifest": manifest,
    }