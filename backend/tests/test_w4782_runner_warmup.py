"""W4782 runner 暖機＋批次彙總測試（CPU、不跑真 Blender——真跑見 PREVIZ_MANIFEST_WARMUP.md 證據）。"""
from __future__ import annotations

import json

import pytest

from app.services.blocking import runner
from app.services.blocking.runner import (
    BlockingRenderError, run_batch, warmup_render, warmup_spec,
)
from app.services.blocking.schema import total_frames_for, validate_spec


def test_warmup_spec_validates():
    validated = validate_spec(warmup_spec())
    assert total_frames_for(validated) == 6  # 0.25s × 24fps
    assert validated["characters"][0]["id"] == "warmup"


def test_warmup_missing_bin_fails_closed(monkeypatch):
    monkeypatch.delenv("BLENDER_BIN", raising=False)
    with pytest.raises(BlockingRenderError) as ei:
        warmup_render(None)
    assert ei.value.code == "BLENDER_BIN_MISSING"


def _fake_preview(spec, out_dir, **kwargs):
    from pathlib import Path
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "render").mkdir(exist_ok=True)
    return {
        "output_dir": str(dest), "frame_count": 72, "duration_sec": 3.0,
        "video_path": str(dest / "blocking_preview.mp4"), "frames_dir": str(dest / "render"),
        "video_frames": 72, "min_frame_variance": 12.0, "max_adjacent_diff": 1.0,
        "manifest": {"fps": 24, "frame_count": 72, "duration_sec": 3.0, "object_count": 3,
                     "resolution": {"width": 1024, "height": 576},
                     "per_frame_mean_luminance": [100.0] * 72},
    }


def test_run_batch_writes_aggregate_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "run_blocking_preview", _fake_preview)
    monkeypatch.setattr(runner, "warmup_render", lambda *a, **k: {"elapsed_sec": 1.2, "output_dir": "x", "blender": "b"})
    specs = [{"name": "shot1", "spec": {}}, {"name": "shot2", "spec": {}}]
    out = tmp_path / "batch"
    result = run_batch(specs, out, warmup=True)
    batch_file = out / "batch_manifest.json"
    assert batch_file.is_file()
    data = json.loads(batch_file.read_text(encoding="utf-8"))
    assert data["warmup"]["elapsed_sec"] == 1.2
    assert [s["name"] for s in data["shots"]] == ["shot1", "shot2"]
    s1 = data["shots"][0]
    assert s1["frame_count"] == 72 and s1["duration_sec"] == 3.0
    assert s1["manifest_path"].endswith("shot1/render/manifest.json") or s1["manifest_path"].endswith("shot1\\render\\manifest.json")
    assert s1["luminance_min"] == 100.0 and s1["luminance_mean"] == 100.0
    assert s1["object_count"] == 3


def test_run_batch_warmup_false_skips_warmup(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "run_blocking_preview", _fake_preview)

    def _boom(*a, **k):
        raise AssertionError("warmup_render must not be called when warmup=False")

    monkeypatch.setattr(runner, "warmup_render", _boom)
    result = run_batch([{"name": "s", "spec": {}}], tmp_path / "b2", warmup=False)
    assert result["warmup"] is None


@pytest.mark.parametrize("bad", ["../evil", "", None, "a/b"])
def test_run_batch_rejects_bad_names(tmp_path, bad):
    with pytest.raises(BlockingRenderError) as ei:
        run_batch([{"name": bad, "spec": {}}], tmp_path / "b3", warmup=False)
    assert ei.value.code == "BATCH_BAD_NAME"
