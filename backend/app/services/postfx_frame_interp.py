"""W4610 M2 補幀接線：frame_interpolate（RIFE 或既有 CPU 方案）。

兩條路径，皆 fail-closed、原子落檔：
- method="rife"：复用 rife_interp_stage.interpolate（權重自 models_index 解析，runner 由呼叫端注入；
  實際 torch 推論运行时未安装時 runner 不存在，collected 階段即 RUNTIME_MISSING）。
- method="opencv_flow"（預設，CPU）：内建光流補幀 runner（cv2 Farneback＋warp），无需任何模型與 torch，
  供无 GPU/无 torch 環境的測試与降级使用；品質低于 RIFE，仅供骨架驗證與過渡。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from app.services.rife_interp_stage import RifeError, interpolate as _rife_interpolate

SOURCE_FPS = frozenset({8, 12, 16, 24, 25, 30})
TARGET_FPS = frozenset({16, 24, 25, 30, 48, 60})


class PostfxInterpError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _fps(value: Any, name: str, allowed: frozenset[int]) -> int:
    if type(value) is not int or value not in allowed:
        raise PostfxInterpError("INVALID_FPS", f"{name} must be one of {sorted(allowed)}, got {value!r}")
    return value


def _opencv_flow_runner(model_path: Path, src: Path, dst_part: Path, src_fps: int, target_fps: int) -> None:
    """CPU 光流補幀：逐相鄰帧對算 Farneback 光流，取半流 warp 前帧生中間帧。

    輸出帧数 = (n-1)*mult + 1（mult = target/src）。codec 用 mp4v（opencv 内建、CPU）。
    """
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise PostfxInterpError("SRC_UNREADABLE", f"cv2 cannot open {src.name}")
    try:
        frames: list[np.ndarray] = []
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            frames.append(frame)
    finally:
        cap.release()
    if len(frames) < 2:
        raise PostfxInterpError("SRC_TOO_SHORT", f"need >=2 frames, got {len(frames)}")
    mult = max(1, round(target_fps / src_fps))
    h, w = frames[0].shape[:2]
    writer = cv2.VideoWriter(str(dst_part), cv2.VideoWriter_fourcc(*"mp4v"), float(target_fps), (w, h))
    if not writer.isOpened():
        raise PostfxInterpError("WRITER_UNAVAILABLE", "cv2.VideoWriter mp4v not available")
    try:
        writer.write(frames[0])
        for i in range(len(frames) - 1):
            a, b = frames[i], frames[i + 1]
            ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
            gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
            flow = cv2.calcOpticalFlowFarneback(ga, gb, None, 0.5, 3, 15, 3, 5, 1.2, 0)
            for k in range(1, mult):
                alpha = k / mult
                map_x = (np.arange(w, dtype=np.float32)[None, :] + flow[..., 0] * alpha).astype(np.float32)
                map_y = (np.arange(h, dtype=np.float32)[:, None] + flow[..., 1] * alpha).astype(np.float32)
                mid = cv2.remap(a, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
                writer.write(mid)
            writer.write(b)
    finally:
        writer.release()


def _count_frames(path: Path) -> int:
    cap = cv2.VideoCapture(str(path))
    n = 0
    try:
        while True:
            ok, _ = cap.read()
            if not ok:
                break
            n += 1
    finally:
        cap.release()
    return n


def frame_interpolate(
    src: str | Path,
    dst: str | Path,
    *,
    src_fps: Any,
    target_fps: Any,
    method: str = "opencv_flow",
    index_path: str | Path | None = None,
    models_root: str | Path | None = None,
    runner: Callable[[Path, Path, Path, int, int], None] | None = None,
) -> dict[str, Any]:
    """補幀 ``src`` → ``dst``。回傳明細 dict；任何不合法輸入、缺模型、runner 失敗或空產出皆拋錯。"""
    s_fps = _fps(src_fps, "src_fps", SOURCE_FPS)
    t_fps = _fps(target_fps, "target_fps", TARGET_FPS)
    if t_fps <= s_fps:
        raise PostfxInterpError("INVALID_FPS", f"target_fps {t_fps} must exceed src_fps {s_fps}")
    if method not in ("opencv_flow", "rife"):
        raise PostfxInterpError("INVALID_METHOD", f"method must be opencv_flow or rife, got {method!r}")
    src_p, dst_p = Path(src), Path(dst)
    if not src_p.is_file() or src_p.stat().st_size <= 0:
        raise PostfxInterpError("SOURCE_MISSING", f"{src_p.name} is not a non-empty file")
    if dst_p.resolve() == src_p.resolve():
        raise PostfxInterpError("DST_IS_SOURCE", "dst must differ from src")
    if dst_p.exists():
        raise PostfxInterpError("DST_EXISTS", f"{dst_p.name} already exists; refusing to overwrite")
    if not dst_p.parent.is_dir():
        raise PostfxInterpError("DST_DIR_MISSING", dst_p.parent.name)

    if method == "rife":
        if index_path is None:
            raise PostfxInterpError("INDEX_MISSING", "method=rife requires index_path")
        try:
            return _rife_interpolate(src_p, dst_p, src_fps=s_fps, target_fps=t_fps,
                                     index_path=index_path, models_root=models_root,
                                     runner=runner if runner is not None else _missing_runner)
        except RifeError as exc:
            raise PostfxInterpError(exc.code, str(exc)) from exc

    # .part.mp4：保留 .mp4 延伸名（cv2.VideoWriter 依延伸名選 encoder），.part 後綴供原子落檔辨識
    part = dst_p.with_name(dst_p.name + ".part.mp4")
    if part.exists():
        part.unlink()
    try:
        _opencv_flow_runner(Path("."), src_p, part, s_fps, t_fps)
    except Exception as exc:
        _discard(part)
        if isinstance(exc, PostfxInterpError):
            raise
        raise PostfxInterpError("OPENCV_FLOW_FAILED", f"{type(exc).__name__}: {str(exc)[:120]}") from exc
    if not part.is_file() or part.stat().st_size <= 0:
        _discard(part)
        raise PostfxInterpError("EMPTY_OUTPUT", "runner produced no output")
    n_out = _count_frames(part)
    cap = cv2.VideoCapture(str(src_p))
    n_src = 0
    try:
        while cap.read()[0]:
            n_src += 1
    finally:
        cap.release()
    expected = (n_src - 1) * max(1, round(t_fps / s_fps)) + 1
    if n_out != expected:
        _discard(part)
        raise PostfxInterpError("FRAME_COUNT_MISMATCH", f"expected {expected}, got {n_out}")
    size = part.stat().st_size
    import os
    os.replace(part, dst_p)
    return {"dst": dst_p.name, "src_fps": s_fps, "target_fps": t_fps, "method": method,
            "frames_in": n_src, "frames_out": n_out, "bytes": size}


def _missing_runner(*_args: Any) -> None:
    raise PostfxInterpError("RUNTIME_MISSING", "torch RIFE runner not wired; install torch or pass runner=")


def _discard(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass
