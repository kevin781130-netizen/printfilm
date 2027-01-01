"""W4610 M2 離線後處理箱接線測試（CPU、无 torch/whisper/rembg 运行时依赖）。

覆盖：opencv_flow 補幀真跑小 clip（非黑屏/输出存在/帧数/動作保留）、RIFE 路徑解析（真 models_index，
環境缺档时 skip）、matting 閘門与 RGBA 輸出驗證（fake runner）、transcribe SRT 時間戳正確性与段驗證
（fake runner）、全部 fail-closed 錯誤码。
"""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.services.postfx_frame_interp import PostfxInterpError, frame_interpolate
from app.services.postfx_matting import MattingError, matting, resolve_rmbg_model
from app.services.postfx_transcribe import TranscribeError, transcribe

REAL_INDEX = Path("E:/FILMPRINT/models/models_index.json")
REAL_ROOT = Path("E:/FILMPRINT/models")


def make_clip(path: Path, n: int = 16, w: int = 64, h: int = 64) -> None:
    """非黑小 clip：漸变背景＋移動亮方块（供光流追蹤）。"""
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 8.0, (w, h))
    assert writer.isOpened(), "mp4v VideoWriter unavailable in this env"
    try:
        for i in range(n):
            frame = np.full((h, w, 3), 40, np.uint8)
            frame[:, :, 0] = np.linspace(60, 120, w, dtype=np.uint8)[None, :]
            x = 4 + i * 3
            cv2.rectangle(frame, (x, 24), (x + 12, 40), (230, 230, 230), -1)
            writer.write(frame)
    finally:
        writer.release()


def count_frames(path: Path) -> int:
    cap = cv2.VideoCapture(str(path))
    n = 0
    try:
        while cap.read()[0]:
            n += 1
    finally:
        cap.release()
    return n


def mean_luma(path: Path) -> float:
    cap = cv2.VideoCapture(str(path))
    vals = []
    try:
        while True:
            ok, f = cap.read()
            if not ok:
                break
            vals.append(float(f.mean()))
    finally:
        cap.release()
    return float(np.mean(vals)) if vals else 0.0


# ---- frame_interpolate: opencv_flow 真跑 ------------------------------------

def test_opencv_flow_interpolate_real_clip(tmp_path: Path):
    src = tmp_path / "src.mp4"
    dst = tmp_path / "dst.mp4"
    make_clip(src)
    out = frame_interpolate(src, dst, src_fps=8, target_fps=16)
    assert dst.is_file() and dst.stat().st_size > 0
    assert out["frames_in"] == 16 and out["frames_out"] == 31  # (16-1)*2+1
    assert count_frames(dst) == 31
    assert mean_luma(dst) > 10.0  # 非黑屏
    # 動作保留：相鄰帧有差異（移动方块）
    cap = cv2.VideoCapture(str(dst))
    prev, diffs = None, []
    try:
        while True:
            ok, f = cap.read()
            if not ok:
                break
            if prev is not None:
                diffs.append(float(np.abs(f.astype(int) - prev.astype(int)).mean()))
            prev = f
    finally:
        cap.release()
    assert max(diffs) > 0.5, "output looks static; motion lost"


def test_interp_guards(tmp_path: Path):
    src = tmp_path / "src.mp4"
    make_clip(src, n=4)
    with pytest.raises(PostfxInterpError) as ei:
        frame_interpolate(src, src, src_fps=8, target_fps=16)
    assert ei.value.code == "DST_IS_SOURCE"
    with pytest.raises(PostfxInterpError) as ei:
        frame_interpolate(src, tmp_path / "o.mp4", src_fps=8, target_fps=8)
    assert ei.value.code == "INVALID_FPS"
    with pytest.raises(PostfxInterpError) as ei:
        frame_interpolate(tmp_path / "nope.mp4", tmp_path / "o.mp4", src_fps=8, target_fps=16)
    assert ei.value.code == "SOURCE_MISSING"


def test_interp_dst_exists_refused(tmp_path: Path):
    src = tmp_path / "src.mp4"
    dst = tmp_path / "dst.mp4"
    make_clip(src, n=4)
    dst.write_bytes(b"x")
    with pytest.raises(PostfxInterpError) as ei:
        frame_interpolate(src, dst, src_fps=8, target_fps=16)
    assert ei.value.code == "DST_EXISTS"


def test_rife_method_requires_index(tmp_path: Path):
    src = tmp_path / "src.mp4"
    make_clip(src, n=4)
    with pytest.raises(PostfxInterpError) as ei:
        frame_interpolate(src, tmp_path / "o.mp4", src_fps=8, target_fps=16, method="rife")
    assert ei.value.code == "INDEX_MISSING"


@pytest.mark.skipif(not REAL_INDEX.is_file(), reason="real models_index not on this machine")
def test_rife_resolve_real_index():
    from app.services.rife_interp_stage import resolve_rife_model
    m = resolve_rife_model(REAL_INDEX, REAL_ROOT)
    assert m["slot_id"] == "interp-rife-4.25"
    assert m["path"].is_file()


@pytest.mark.skipif(not REAL_INDEX.is_file(), reason="real models_index not on this machine")
def test_whisper_resolve_real_index():
    from app.services.postfx_transcribe import resolve_whisper_model
    m = resolve_whisper_model(REAL_INDEX, REAL_ROOT)
    assert m["slot_id"] == "asr-whisper-small"
    assert m["path"].is_file()
    assert m["sha256"].startswith("9ecf7799")


# ---- matting -----------------------------------------------------------------

def _fake_rgba_runner(model_path: Path, src: Path, dst_part: Path) -> None:
    img = cv2.imread(str(src), cv2.IMREAD_COLOR)
    assert img is not None
    alpha = np.full(img.shape[:2], 200, np.uint8)
    bgra = np.dstack([img, alpha])
    ok, buf = cv2.imencode(".png", bgra)
    assert ok
    buf.tofile(str(dst_part))


def test_matting_runtime_missing(tmp_path: Path):
    src = tmp_path / "a.png"
    cv2.imwrite(str(src), np.full((8, 8, 3), 90, np.uint8))
    with pytest.raises(MattingError) as ei:
        matting(src, tmp_path / "o.png")
    assert ei.value.code == "RUNTIME_MISSING"


def test_matting_fake_runner_rgba(tmp_path: Path):
    src = tmp_path / "a.png"
    grad = np.tile(np.linspace(30, 200, 32, dtype=np.uint8), (32, 1))
    cv2.imwrite(str(src), cv2.cvtColor(grad, cv2.COLOR_GRAY2BGR))
    dst = tmp_path / "o.png"
    # explicit_path 需存在：先造一個假權重檔
    fake_model = tmp_path / "model.safetensors"
    fake_model.write_bytes(b"m")
    out = matting(src, dst, runner=_fake_rgba_runner, explicit_path=fake_model)
    assert dst.is_file() and out["bytes"] > 0
    img = cv2.imread(str(dst), cv2.IMREAD_UNCHANGED)
    assert img is not None and img.ndim == 3 and img.shape[2] == 4
    assert (img[:, :, 3] > 0).any()  # alpha 非全透明


def test_matting_model_missing(tmp_path: Path, monkeypatch):
    # 隔离本机真实备份（test_rmbg_backup_resolvable 已单独覆盖），验证全来源皆缺时 fail-closed
    import app.services.postfx_matting as m
    monkeypatch.setattr(m, "RMBG_BACKUP_PATH", tmp_path / "no_backup.safetensors")
    src = tmp_path / "a.png"
    cv2.imwrite(str(src), np.full((8, 8, 3), 90, np.uint8))
    with pytest.raises(MattingError) as ei:
        matting(src, tmp_path / "o.png", runner=_fake_rgba_runner,
                explicit_path=tmp_path / "nope.safetensors", models_root=tmp_path / "noroot")
    assert ei.value.code == "RMBG_MODEL_MISSING"


@pytest.mark.skipif(not Path("E:/模型").is_dir(), reason="backup drive not present")
def test_rmbg_backup_resolvable():
    m = resolve_rmbg_model()
    assert m["source"] == "w4587_backup"
    assert m["bytes"] > 0


# ---- transcribe ---------------------------------------------------------------

def test_transcribe_runtime_missing(tmp_path: Path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFFxxxx")
    with pytest.raises(TranscribeError) as ei:
        transcribe(audio, tmp_path / "o.srt")
    assert ei.value.code == "RUNTIME_MISSING"


def test_transcribe_fake_runner_srt_timestamps(tmp_path: Path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFFxxxx")
    segs = [(0.0, 1.5, "你好"), (1.5, 10.25, "世界"), (62.0, 63.4, "第三段")]
    def runner(model_path: Path, a: Path):
        return segs
    dst = tmp_path / "o.srt"
    fake_model = tmp_path / "small.pt"
    fake_model.write_bytes(b"w")
    out = transcribe(audio, dst, runner=runner, explicit_model_path=fake_model)
    text = dst.read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:01,500" in text
    assert "00:01:02,000 --> 00:01:03,400" in text  # 62s/63.4s 格式化正確
    assert "你好" in text and out["segments"] == 3


@pytest.mark.parametrize("segs,code", [
    ([(1.0, 0.5, "x")], "BAD_SEGMENT"),          # end <= start
    ([(0.0, 1.0, ""), ], "BAD_SEGMENT"),          # 空文字
    ([(2.0, 3.0, "a"), (1.0, 2.0, "b")], "BAD_SEGMENT"),  # 非單調
    ([(-1.0, 1.0, "a")], "BAD_SEGMENT"),          # 負起點
])
def test_transcribe_bad_segments(tmp_path: Path, segs, code):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFFxxxx")
    fake_model = tmp_path / "small.pt"
    fake_model.write_bytes(b"w")
    with pytest.raises(TranscribeError) as ei:
        transcribe(audio, tmp_path / "o.srt", runner=lambda mp, a: segs, explicit_model_path=fake_model)
    assert ei.value.code == code


def test_transcribe_empty_segments(tmp_path: Path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFFxxxx")
    fake_model = tmp_path / "small.pt"
    fake_model.write_bytes(b"w")
    with pytest.raises(TranscribeError) as ei:
        transcribe(audio, tmp_path / "o.srt", runner=lambda mp, a: [], explicit_model_path=fake_model)
    assert ei.value.code == "EMPTY_OUTPUT"


def test_transcribe_dst_exists(tmp_path: Path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFFxxxx")
    dst = tmp_path / "o.srt"
    dst.write_text("x", encoding="utf-8")
    fake_model = tmp_path / "small.pt"
    fake_model.write_bytes(b"w")
    with pytest.raises(TranscribeError) as ei:
        transcribe(audio, dst, runner=lambda mp, a: [(0.0, 1.0, "x")], explicit_model_path=fake_model)
    assert ei.value.code == "DST_EXISTS"


@pytest.mark.skipif(not REAL_INDEX.is_file(), reason="real models_index not on this machine")
def test_transcribe_requires_index_without_explicit(tmp_path: Path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFFxxxx")
    with pytest.raises(TranscribeError) as ei:
        transcribe(audio, tmp_path / "o.srt", runner=lambda mp, a: [(0.0, 1.0, "x")])
    assert ei.value.code == "INDEX_MISSING"
