"""W4280：白模預演實機 CPU 冒煙——需要 BLENDER_BIN（未設定或指向不存在檔時整檔 skip）。

與 hermetic 契約閘門分離：VERA test-cmd 跑 test_fp_blender_blocking／test_blocking_api／
test_blocking_judge（0 skip）；本檔另行實測：

    $env:BLENDER_BIN='<blender.exe path>'; pytest backend/tests/test_blocking_live.py

Workbench 為 CPU/軟體渲染，不碰 GPU 生成管線；不寫死任何個人路徑（沿用 BLENDER_BIN 慣例）。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from app.services.blocking.runner import resolve_ffmpeg_bin, run_blocking_preview
from app.services.blocking.schema import BlockingSpecError
from tests.test_fp_blender_blocking import _spec

BLENDER_BIN = os.environ.get("BLENDER_BIN", "").strip()
_REAL_SMOKE = bool(BLENDER_BIN) and Path(BLENDER_BIN).is_file()
skip_no_blender = pytest.mark.skipif(not _REAL_SMOKE, reason="BLENDER_BIN not set (real-machine smoke skipped)")


@skip_no_blender
def test_real_blender_two_character_reverse_smoke(tmp_path):
    out_dir = tmp_path / "blocking_out"
    result = run_blocking_preview(_spec(), out_dir, blender_bin=BLENDER_BIN, timeout=300)
    assert result["frame_count"] == 24 and result["video_frames"] == 24
    assert result["duration_sec"] == 1.0
    manifest = result["manifest"]
    assert manifest["fps"] == 24
    assert len(manifest["per_frame_mean_luminance"]) == 24
    assert all(10.0 <= mean <= 250.0 for mean in manifest["per_frame_mean_luminance"])  # 非黑屏也非全白
    video = Path(result["video_path"])
    assert video.is_file() and video.stat().st_size > 0
    assert result["min_frame_variance"] > 1.0
    assert result["max_adjacent_diff"] > 0.02  # 走位／運鏡確實反映在畫面上
    render = Path(result["frames_dir"])
    for index in range(24):
        png = render / f"frame_{index + 1:04d}.png"
        assert png.is_file() and png.stat().st_size > 0
    assert (render / "blocking.blend").is_file()
    assert (out_dir / "blocking_spec.json").is_file()
    # 兩個角色色標都在畫面中：中間幀左右半邊各有足夠的「有色」像素（灰白場景 chroma≈0）。
    ffmpeg = resolve_ffmpeg_bin()
    w, h = 256, 144
    raw = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(video), "-vf", f"scale={w}:{h}:flags=area,format=rgb24", "-f", "rawvideo", "-"],
        capture_output=True, check=True, timeout=120,
    ).stdout
    frame = raw[12 * w * h * 3:13 * w * h * 3]
    left = right = 0
    for y in range(h):
        for x in range(w):
            r, g, b = frame[(y * w + x) * 3:(y * w + x) * 3 + 3]
            if max(r, g, b) - min(r, g, b) >= 8:
                if x < w // 2:
                    left += 1
                else:
                    right += 1
    assert left > 100 and right > 100, (left, right)


@skip_no_blender
def test_real_blender_rejects_invalid_spec_before_render(tmp_path):
    bad = _spec()
    bad["fps"] = 30
    with pytest.raises(BlockingSpecError):
        run_blocking_preview(bad, tmp_path / "out2", blender_bin=BLENDER_BIN, timeout=60)


@skip_no_blender
def test_api_real_blender_end_to_end(tmp_path, monkeypatch):
    pytest.importorskip("jose", reason="app.deps needs python-jose (present in filmprint venv, absent in py3.11)")
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from app.api import blocking as blocking_mod
    from app.api import model_options as mo
    from app.services.blocking.service import BlockingJobService

    app = FastAPI()
    app.include_router(blocking_mod.router, prefix="/api")
    app.dependency_overrides[blocking_mod.get_service] = lambda: BlockingJobService(tmp_path / "real")

    async def owned(project_id: int):
        if project_id != 1:
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND"})
        return project_id

    app.dependency_overrides[mo.get_owned_project_id] = owned
    client = TestClient(app)
    monkeypatch.setenv("BLENDER_BIN", BLENDER_BIN)
    r = client.post("/api/projects/1/blocking/preview", json={"spec": _spec()})
    assert r.status_code == 200, r.text
    vid = client.get("/api/projects/1/blocking/latest/video")
    assert vid.status_code == 200 and len(vid.content) > 1000 and vid.content[4:8] == b"ftyp"