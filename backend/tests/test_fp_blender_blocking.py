"""FP B2 白模走位預演測試：契約驗證＋runner fail-closed＋實機 CPU 冒煙。

實機冒煙經 ``BLENDER_BIN`` 環境變數傳入 Blender 執行檔（不寫死個人路徑）；
未設定時 skip（純契約測試任何環境可跑）。Workbench 為 CPU/軟體渲染，不碰 GPU 生成管線。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.services.blocking.runner import (
    BlockingRenderError,
    MIN_MEAN_LUMINANCE,
    resolve_blender_bin,
    run_blocking_preview,
)
from app.services.blocking.schema import (
    FPS,
    BlockingSpecError,
    hex_to_rgb01,
    load_spec_file,
    total_frames_for,
    validate_spec,
)


def _spec() -> dict:
    """双人正反打白模預演契約（1 秒＝24 幀；A 面向 +Y、B 面向 -Y）。"""
    return {
        "fps": FPS,
        "duration_sec": 1.0,
        "scene": {"width_m": 8.0, "depth_m": 6.0},
        "props": [{"position": [0.0, 2.0], "size_m": 0.5}],
        "characters": [
            {
                "id": "A",
                "color": "#8FBF8F",
                "path": [
                    {"frame": 0, "position": [-1.2, -0.8], "yaw_deg": 20.0},
                    {"frame": 23, "position": [-1.0, -0.6], "yaw_deg": 35.0},
                ],
            },
            {
                "id": "B",
                "color": "#B48FBF",
                "path": [
                    {"frame": 0, "position": [1.0, 0.8], "yaw_deg": 200.0},
                    {"frame": 23, "position": [1.2, 0.6], "yaw_deg": 215.0},
                ],
            },
        ],
        "camera": {
            "lens_mm": 35.0,
            "path": [
                {"frame": 0, "position": [0.0, -4.0, 1.5], "yaw_deg": 0.0, "pitch_deg": -4.0},
                {"frame": 23, "position": [0.3, -3.8, 1.5], "yaw_deg": -3.0, "pitch_deg": -4.0},
            ],
        },
    }


# ============================ 契約：合規路徑 ============================

def test_valid_spec_normalizes_fail_closed_fields():
    spec = validate_spec(_spec())
    assert spec["fps"] == 24
    assert total_frames_for(spec) == 24
    # 验证结果只含用户栏位（派生值不入契约，Blender 端重验证才不会拒未知键）。
    assert "total_frames" not in spec
    # hex 小寫標準化；角色色標保留。
    assert spec["characters"][0]["color"] == "#8fbf8f"
    assert spec["characters"][1]["color"] == "#b48fbf"
    assert spec["resolution"] == {"width": 1024, "height": 576}
    assert spec["camera"]["path"][0]["pitch_deg"] == -4.0


def test_hex_to_rgb01_converts_channels():
    r, g, b = hex_to_rgb01("#ff8000")
    assert (round(r, 3), round(g, 3), round(b, 3)) == (1.0, round(128 / 255, 3), 0.0)


# ============================ 契約：違規拒收（fail-closed） ============================

def _make_non_monotonic(spec: dict) -> None:
    """把角色 path 两个关键影格倒序（10 → 5），触发 NON_MONOTONIC_FRAME。"""
    spec["characters"][0]["path"][0]["frame"] = 10
    spec["characters"][0]["path"][1]["frame"] = 5


@pytest.mark.parametrize(
    "mutate,code",
    [
        (lambda s: s.update(fps=30), "INVALID_FPS"),
        (lambda s: s.update(fps="24"), "INVALID_FPS"),
        (lambda s: s.update(fps=True), "INVALID_FPS"),
        (lambda s: s.update(duration_sec=0.1), "OUT_OF_RANGE"),
        (lambda s: s.update(duration_sec=61.0), "OUT_OF_RANGE"),
        (lambda s: s.update(duration_sec=float("nan")), "INVALID_NUMBER"),
        (lambda s: s.update(duration_sec=float("inf")), "INVALID_NUMBER"),
        (lambda s: s.pop("scene"), "MISSING_KEYS"),
        (lambda s: s.update(extra=1), "UNKNOWN_KEYS"),
        (lambda s: s["scene"].update(width_m=0.0), "OUT_OF_RANGE"),
        (lambda s: s["scene"].update(unknown=1), "UNKNOWN_KEYS"),
        (lambda s: s["props"][0].update(color="green"), "INVALID_COLOR"),
        (lambda s: s["props"][0].update(size_m=0.0), "OUT_OF_RANGE"),
        (lambda s: s["props"][0].update(position="xy"), "INVALID_POINT"),
        (lambda s: s.update(characters=[]), "INVALID_CHARACTERS"),
        (lambda s: s["characters"][1].update(id="A"), "DUPLICATE_CHARACTER_ID"),
        (lambda s: s["characters"][0].update(color="#GGGGGG"), "INVALID_COLOR"),
        (lambda s: s["characters"][0].update(path=[]), "EMPTY_PATH"),
        (_make_non_monotonic, "NON_MONOTONIC_FRAME"),
        (lambda s: s["characters"][0]["path"][1].update(frame=24), "FRAME_OUT_OF_RANGE"),
        (lambda s: s["characters"][0]["path"][0].update(frame=-1), "FRAME_OUT_OF_RANGE"),
        (lambda s: s["characters"][0]["path"][0].update(frame=True), "INVALID_FRAME"),
        (lambda s: s["characters"][0]["path"][0].update(yaw_deg=float("nan")), "INVALID_NUMBER"),
        (lambda s: s["characters"][0]["path"][0].update(position=[0, 0, 0]), "INVALID_POINT"),
        (lambda s: s["camera"].update(lens_mm=300.0), "OUT_OF_RANGE"),
        (lambda s: s["camera"]["path"][0].update(pitch_deg=95.0), "OUT_OF_RANGE"),
        (lambda s: s["camera"]["path"][0].update(position=[0, 0]), "INVALID_POINT"),
        (lambda s: s.update(resolution={"width": 10, "height": 576}), "INVALID_RESOLUTION"),
        (lambda s: s.update(resolution={"width": 1024.5, "height": 576}), "INVALID_RESOLUTION"),
        (lambda s: s.update(resolution={"width": 1024, "height": 576, "dpi": 72}), "UNKNOWN_KEYS"),
    ],
)
def test_invalid_specs_rejected(mutate, code):
    spec = _spec()
    mutate(spec)
    with pytest.raises(BlockingSpecError) as excinfo:
        validate_spec(spec)
    assert excinfo.value.code == code


def test_too_many_characters_rejected():
    spec = _spec()
    base = spec["characters"][0]
    for index in range(2, 8):
        spec["characters"].append({
            "id": f"C{index}", "color": "#123456",
            "path": [{"frame": 0, "position": [0.0, 0.0], "yaw_deg": 0.0}],
        })
    with pytest.raises(BlockingSpecError) as excinfo:
        validate_spec(spec)
    assert excinfo.value.code == "TOO_MANY_CHARACTERS"


def test_load_spec_file_fail_closed(tmp_path):
    missing = tmp_path / "nope.json"
    with pytest.raises(BlockingSpecError) as excinfo:
        load_spec_file(missing)
    assert excinfo.value.code == "SPEC_UNREADABLE"

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(BlockingSpecError) as excinfo:
        load_spec_file(bad)
    assert excinfo.value.code == "SPEC_MALFORMED"

    as_list = tmp_path / "list.json"
    as_list.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(BlockingSpecError) as excinfo:
        load_spec_file(as_list)
    assert excinfo.value.code == "SPEC_MALFORMED"

    good = tmp_path / "good.json"
    good.write_text(json.dumps(_spec()), encoding="utf-8")
    spec = load_spec_file(good)
    assert total_frames_for(spec) == 24


# ============================ runner：fail-closed（不依賴 Blender） ============================

def test_resolve_blender_bin_requires_env(monkeypatch):
    monkeypatch.delenv("BLENDER_BIN", raising=False)
    with pytest.raises(BlockingRenderError) as excinfo:
        resolve_blender_bin()
    assert excinfo.value.code == "BLENDER_BIN_MISSING"
    with pytest.raises(BlockingRenderError) as excinfo:
        resolve_blender_bin("  ")
    assert excinfo.value.code == "BLENDER_BIN_MISSING"


def test_resolve_blender_bin_missing_file(monkeypatch, tmp_path):
    monkeypatch.setenv("BLENDER_BIN", str(tmp_path / "not-blender.exe"))
    with pytest.raises(BlockingRenderError) as excinfo:
        resolve_blender_bin()
    assert excinfo.value.code == "BLENDER_BIN_NOT_FOUND"


def test_resolve_blender_bin_explicit_wins_over_env(monkeypatch, tmp_path):
    fake = tmp_path / "blender.exe"
    fake.write_bytes(b"x")
    monkeypatch.setenv("BLENDER_BIN", str(tmp_path / "other.exe"))
    assert resolve_blender_bin(str(fake)) == str(fake)


def test_runner_validates_spec_before_any_blender_use(tmp_path):
    bad = _spec()
    bad["fps"] = 30
    with pytest.raises(BlockingSpecError):
        run_blocking_preview(bad, tmp_path / "out", blender_bin=str(tmp_path / "nope.exe"))


def test_runner_requires_blender_bin_for_valid_spec(tmp_path, monkeypatch):
    monkeypatch.delenv("BLENDER_BIN", raising=False)
    with pytest.raises(BlockingRenderError) as excinfo:
        run_blocking_preview(_spec(), tmp_path / "out")
    assert excinfo.value.code == "BLENDER_BIN_MISSING"


# ============================ 實機 CPU 冒煙（BLENDER_BIN；未設定即 skip） ============================

BLENDER_BIN = os.environ.get("BLENDER_BIN", "").strip()
_REAL_SMOKE = bool(BLENDER_BIN) and Path(BLENDER_BIN).is_file()


@pytest.mark.skipif(not _REAL_SMOKE, reason="BLENDER_BIN not set (real-machine smoke skipped)")
def test_real_blender_two_character_reverse_smoke(tmp_path):
    out_dir = tmp_path / "blocking_out"
    result = run_blocking_preview(_spec(), out_dir, blender_bin=BLENDER_BIN, timeout=300)
    assert result["frame_count"] == 24
    assert result["duration_sec"] == 1.0
    manifest = result["manifest"]
    assert manifest["fps"] == 24
    assert len(manifest["per_frame_mean_luminance"]) == 24
    assert all(mean >= MIN_MEAN_LUMINANCE for mean in manifest["per_frame_mean_luminance"])
    for index in range(24):
        png = out_dir / f"frame_{index + 1:04d}.png"
        assert png.is_file() and png.stat().st_size > 0
    assert (out_dir / "blocking.blend").is_file()
    assert (out_dir / "blocking_spec.json").is_file()
    # 非黑屏也非全白（Workbench 浅灰场景应有中间调）。
    assert all(10.0 <= mean <= 250.0 for mean in manifest["per_frame_mean_luminance"])


@pytest.mark.skipif(not _REAL_SMOKE, reason="BLENDER_BIN not set (real-machine smoke skipped)")
def test_real_blender_rejects_invalid_spec_before_render(tmp_path):
    bad = _spec()
    bad["fps"] = 30
    with pytest.raises(BlockingSpecError):
        run_blocking_preview(bad, tmp_path / "out2", blender_bin=BLENDER_BIN, timeout=60)