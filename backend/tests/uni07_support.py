"""UNI-07 測試共用工具：真實 ffmpeg 影片、含 Previs 的 Canvas 文件（不使用 mock 冒充產物）。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from app.printfilm_studio.production_pipeline import (
    confirm_asset,
    create_storyboard_shot,
    render_previs_3d,
    upsert_asset,
)

PROJECT_ID = 42


def require_ffmpeg() -> None:
    """CI 與本機一律硬性要求 ffmpeg；缺少時直接失敗，不以 skip 掩蓋。"""
    assert shutil.which("ffmpeg"), "ffmpeg is required for UNI-07 real artifact QC (no silent skip)"
    assert shutil.which("ffprobe"), "ffprobe is required for UNI-07 real artifact QC (no silent skip)"


def make_mp4(dest: Path, color: str = "blue", duration: float = 0.5) -> Path:
    """以 ffmpeg 產生可解碼的真實 H.264 影片。"""
    require_ffmpeg()
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=160x90:d={duration}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest)],
        capture_output=True, timeout=60, check=True,
    )
    return dest


def make_corrupt_mp4(dest: Path) -> Path:
    """寫入無法解碼的假影片（QC 必須判定失敗）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"this is not a video" * 64)
    return dest


def build_document(tmp_path: Path, *, project_id: int = PROJECT_ID, shots: tuple[str, ...] = ("shot-01",)) -> dict:
    """建立已確認資產 + 分鏡 + 實際 Previs PNG 的 Canvas 文件。"""
    doc = {"version": 1, "toonflowCanvas": True, "nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1}}
    doc, _, _ = upsert_asset(doc, project_id=project_id, asset_id="char-hero", kind="character", name="林岚",
                             media_url="http://127.0.0.1:8000/static/hero.png")
    doc, _ = confirm_asset(doc, project_id=project_id, asset_id="char-hero")
    for order, sid in enumerate(shots, start=1):
        doc, _ = create_storyboard_shot(doc, project_id=project_id, shot_id=sid, order=order, title=f"镜头{order}",
                                        prompt="林岚走进雨夜窄巷", asset_ids=["char-hero"], duration=5)
        doc, _ = render_previs_3d(doc, project_id=project_id, shot_id=sid, output_dir=tmp_path / "previs")
    return doc


def shot_binding(doc: dict, shot_id: str) -> tuple[str, int]:
    """取得 Shot 目前 (previs_sha256, storyboard_revision)。"""
    shot = doc["production"]["shots"][shot_id]
    return shot["previs"]["sha256"], int(shot["revision"])
