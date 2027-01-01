"""FP B2 白模走位預演測試：契約驗證＋runner fail-closed＋實機 CPU 冒煙。

實機冒煙經 ``BLENDER_BIN`` 環境變數傳入 Blender 執行檔（不寫死個人路徑）；
未設定時 skip（純契約測試任何環境可跑）。Workbench 為 CPU/軟體渲染，不碰 GPU 生成管線。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services.blocking import runner as runner_mod
from app.services.blocking.runner import (
    BlockingRenderError,
    MIN_MEAN_LUMINANCE,
    decode_probe,
    probe_video,
    resolve_blender_bin,
    resolve_ffmpeg_bin,
    run_blocking_preview,
)
from app.services.blocking.schema import (
    FPS,
    BlockingSpecError,
    hex_to_rgb01,
    load_spec_file,
    spec_has_motion,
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


def test_scene_geometry_extensions_normalize_and_stay_backward_compatible():
    """W4280：props 支援長方塊（size_m 三元）、z0 底面高度、name；角色支援 scale；path 支援 z。
    舊契約（scalar size_m、無新欄位）的標準化結果逐字不變（向後相容）。"""
    legacy = validate_spec(_spec())
    assert legacy["props"][0] == {"position": [0.0, 2.0], "size_m": 0.5}  # 不加任何新鍵

    spec = _spec()
    spec["props"] = [
        {"position": [-4.0, 0.0], "size_m": [0.2, 6.0, 2.5], "z0": 0.0, "name": "wall_left", "color": "#888888"},
        {"position": [0.0, 2.0], "size_m": 0.5},  # 舊 scalar 仍合法
        {"position": [1.0, 1.0], "size_m": [1.0, 1.0, 0.6], "z0": 0.6, "name": "crate"},
    ]
    spec["characters"][0]["scale"] = 0.8
    spec["characters"][0]["path"][0]["z"] = 0.6
    out = validate_spec(spec)
    assert out["props"][0]["size_m"] == [0.2, 6.0, 2.5]
    assert out["props"][0]["z0"] == 0.0 and out["props"][0]["name"] == "wall_left"
    assert out["props"][1]["size_m"] == 0.5  # scalar 原樣保留
    assert out["props"][2]["z0"] == 0.6
    assert out["characters"][0]["scale"] == 0.8
    assert out["characters"][0]["path"][0]["z"] == 0.6
    assert "scale" not in out["characters"][1]  # 預設值不入契約（Blender 端預設 1.0）
    assert "z" not in out["characters"][1]["path"][0]


def test_spec_has_motion_detects_character_z_change():
    """W4280：角色 path 只有 z 變化也算有動作（FROZEN_PREVIEW 閘門語義）。"""
    spec = _spec()
    cam = spec["camera"]["path"]
    cam[1]["position"] = list(cam[0]["position"])
    cam[1]["yaw_deg"] = cam[0]["yaw_deg"]
    cam[1]["pitch_deg"] = cam[0]["pitch_deg"]
    for path in (spec["characters"][0]["path"], spec["characters"][1]["path"]):
        path[1]["position"] = list(path[0]["position"])
        path[1]["yaw_deg"] = path[0]["yaw_deg"]
    assert spec_has_motion(validate_spec(spec)) is False  # 基線：完全靜止
    spec["characters"][0]["path"][1]["z"] = 0.8
    assert spec_has_motion(validate_spec(spec)) is True  # z 變化＝動作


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
        # W4280 場景雕塑擴充欄位的 fail-closed
        (lambda s: s["props"][0].update(size_m=[1.0, 2.0]), "INVALID_SIZE"),
        (lambda s: s["props"][0].update(size_m=[1.0, 2.0, 3.0, 4.0]), "INVALID_SIZE"),
        (lambda s: s["props"][0].update(size_m=[0.01, 1.0, 1.0]), "OUT_OF_RANGE"),
        (lambda s: s["props"][0].update(size_m=[1.0, 1.0, "x"]), "INVALID_NUMBER"),
        (lambda s: s["props"][0].update(z0=-0.5), "OUT_OF_RANGE"),
        (lambda s: s["props"][0].update(z0="low"), "INVALID_NUMBER"),
        (lambda s: s["props"][0].update(name="x" * 33), "INVALID_NAME"),
        (lambda s: s["characters"][0].update(scale=0.05), "OUT_OF_RANGE"),
        (lambda s: s["characters"][0].update(scale=6.0), "OUT_OF_RANGE"),
        (lambda s: s["characters"][0]["path"][0].update(z="up"), "INVALID_NUMBER"),
        (lambda s: s["characters"][0]["path"][0].update(z=-1.0), "OUT_OF_RANGE"),
    ],
)
def test_invalid_specs_rejected(mutate, code):
    spec = _spec()
    mutate(spec)
    with pytest.raises(BlockingSpecError) as excinfo:
        validate_spec(spec)
    assert excinfo.value.code == code


def test_empty_characters_allowed_for_zero_cast():
    """W4627①：characters=[] 為合法契約（零角色／道具主體鏡）；empty_cast 守門在 director_planning 層。"""
    spec = _spec()
    spec["characters"] = []
    validate_spec(spec)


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


# 實機 CPU 冒煙已移至 tests/test_blocking_live.py（W4280：與 hermetic 契約閘分離，
# 後者 0 skip 供 VERA；live 檔需 BLENDER_BIN 另行實測）。

# ============================ runner 驗證邏輯（假 Blender／真 ffmpeg；不需 Blender） ============================

_HAS_FFMPEG = shutil.which("ffmpeg") is not None
needs_ffmpeg = pytest.mark.skipif(not _HAS_FFMPEG, reason="ffmpeg not on PATH")


def _fake_blender(tmp_path):
    f = tmp_path / "blender-fake"
    f.write_text("x", encoding="utf-8")
    return str(f)


def _make_png_sequence(render_dir: Path, frames: int, *, blank: bool = False, color: str | None = None, frozen: bool = False) -> None:
    render_dir.mkdir(parents=True, exist_ok=True)
    src = f"color=c={color}:s=128x72" if color else ("color=c=black:s=128x72" if blank else "testsrc=s=128x72")
    ff = resolve_ffmpeg_bin()
    if frozen:  # 同一張圖複製成整個序列（凍結畫面）
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", src, "-frames:v", "1", str(render_dir / "frame_0001.png")],
                       check=True, timeout=60)
        for index in range(2, frames + 1):
            shutil.copyfile(render_dir / "frame_0001.png", render_dir / f"frame_{index:04d}.png")
        return
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", src, "-frames:v", str(frames),
                    str(render_dir / "frame_%04d.png")], check=True, timeout=60)


def _install_fake_run(monkeypatch, *, frames=24, blank=False, color=None, frozen=False, captured=None, manifest_over=None, returncode=0, skip_manifest=False, drop_png=None):
    """攔截 Blender 呼叫（argv 含 --background）；ffmpeg 呼叫照常真跑。"""
    real_run = subprocess.run

    def fake_run(cmd, *a, **kw):
        if "--background" not in cmd:
            return real_run(cmd, *a, **kw)
        render_dir = Path(cmd[-1])
        if captured is not None:
            captured.append(list(cmd))
        if returncode == 0:
            _make_png_sequence(render_dir, frames, blank=blank, color=color, frozen=frozen)
            if drop_png:
                (render_dir / f"frame_{drop_png:04d}.png").unlink()
            if not skip_manifest:
                manifest = {"frame_count": frames, "fps": 24, "duration_sec": frames / 24.0,
                            "per_frame_mean_luminance": [100.0] * frames}
                manifest.update(manifest_over or {})
                (render_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, returncode, stdout="", stderr="boom")

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)


@needs_ffmpeg
def test_runner_happy_path_with_fake_blender(tmp_path, monkeypatch):
    _install_fake_run(monkeypatch)
    result = run_blocking_preview(_spec(), tmp_path / "o", blender_bin=_fake_blender(tmp_path))
    assert result["video_frames"] == 24 and Path(result["video_path"]).is_file()
    assert result["min_frame_variance"] > 1.0


@needs_ffmpeg
@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"returncode": 1}, "BLENDER_FAILED"),
        ({"skip_manifest": True}, "MISSING_MANIFEST"),
        ({"manifest_over": {"frame_count": 23}}, "FRAME_COUNT_MISMATCH"),
        ({"manifest_over": {"fps": 30}}, "FPS_MISMATCH"),
        ({"manifest_over": {"duration_sec": 2.0}}, "DURATION_MISMATCH"),
        ({"manifest_over": {"per_frame_mean_luminance": [100.0] * 23}}, "BAD_MEANS"),
        ({"manifest_over": {"per_frame_mean_luminance": [0.0] * 24}}, "BLACK_FRAME"),
        ({"manifest_over": {"per_frame_mean_luminance": [float("nan")] * 24}}, "BLACK_FRAME"),
        ({"drop_png": 5}, "MISSING_FRAME"),
        ({"blank": True}, "BLANK_FRAME"),  # manifest 謊報有亮度，但解碼後實為全黑 → 獨立驗證擋下
    ],
)
def test_runner_fail_closed_on_bad_blender_output(tmp_path, monkeypatch, kwargs, code):
    _install_fake_run(monkeypatch, **kwargs)
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), tmp_path / "o", blender_bin=_fake_blender(tmp_path))
    assert ei.value.code == code, str(ei.value)


def test_runner_timeout_maps_to_stable_code(tmp_path, monkeypatch):
    def fake_run(cmd, *a, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), tmp_path / "o", blender_bin=_fake_blender(tmp_path))
    assert ei.value.code == "BLENDER_TIMEOUT"


def test_runner_refuses_non_empty_out_dir_so_stale_frames_cannot_pass(tmp_path):
    out = tmp_path / "o"
    out.mkdir()
    (out / "stale.png").write_bytes(b"x")
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), out, blender_bin=_fake_blender(tmp_path))
    assert ei.value.code == "OUT_DIR_NOT_EMPTY"
    f = tmp_path / "file"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(BlockingRenderError):
        run_blocking_preview(_spec(), f, blender_bin=_fake_blender(tmp_path))


def test_ffmpeg_resolution_is_env_or_path_and_fail_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("FFMPEG_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(BlockingRenderError) as ei:
        resolve_ffmpeg_bin()
    assert ei.value.code == "FFMPEG_NOT_FOUND"
    monkeypatch.setenv("FFMPEG_BIN", str(tmp_path / "nope"))
    with pytest.raises(BlockingRenderError):
        resolve_ffmpeg_bin()


@needs_ffmpeg
def test_probe_video_distinguishes_blank_from_content(tmp_path):
    ff = resolve_ffmpeg_bin()
    for name, src, expect_content in (("black", "color=c=black:s=128x72", False), ("test", "testsrc=s=128x72", True)):
        out = tmp_path / f"{name}.mp4"
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", src, "-frames:v", "5", "-pix_fmt", "yuv420p", str(out)], check=True, timeout=60)
        n, variances = probe_video(ff, out)
        assert n == 5
        assert (min(variances) > 1.0) is expect_content
    garbage = tmp_path / "g.mp4"
    garbage.write_bytes(b"not a video")
    with pytest.raises(BlockingRenderError) as ei:
        probe_video(ff, garbage)
    assert ei.value.code == "VIDEO_DECODE_FAILED"


@needs_ffmpeg
def test_video_frame_count_is_checked_independently_of_manifest(tmp_path, monkeypatch):
    _install_fake_run(monkeypatch)
    real_encode = runner_mod._encode_mp4

    def short_encode(ffmpeg, frames_dir, video):  # 只封裝 10 幀：manifest／PNG 皆謊稱 24
        subprocess.run([ffmpeg, "-v", "error", "-y", "-framerate", "24", "-i", str(frames_dir / "frame_%04d.png"),
                        "-frames:v", "10", "-pix_fmt", "yuv420p", str(video)], check=True, timeout=60)

    monkeypatch.setattr(runner_mod, "_encode_mp4", short_encode)
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), tmp_path / "o", blender_bin=_fake_blender(tmp_path))
    assert ei.value.code == "VIDEO_FRAME_COUNT_MISMATCH"
    assert real_encode is not short_encode


def test_probe_video_rejects_misaligned_or_empty_stream(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    for payload in (b"", b"\x01" * (64 * 36 * 3 + 5)):
        monkeypatch.setattr(runner_mod.subprocess, "run",
                            lambda cmd, *a, _p=payload, **kw: subprocess.CompletedProcess(cmd, 0, stdout=_p, stderr=b""))
        with pytest.raises(BlockingRenderError) as ei:
            probe_video("ffmpeg", video)
        assert ei.value.code == "VIDEO_DECODE_FAILED"


# ============================ FIX1：P1 純色（非灰階）、P2-1 根目錄、P2-2 凍結、P2-3 啟動旗標 ============================

@needs_ffmpeg
@pytest.mark.parametrize("color", ["red", "green", "blue", "white", "black", "0x808080", "yellow", "cyan"])
def test_any_solid_color_frame_sequence_is_rejected_not_only_gray(tmp_path, monkeypatch, color):
    _install_fake_run(monkeypatch, color=color)
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), tmp_path / "o", blender_bin=_fake_blender(tmp_path))
    assert ei.value.code == "BLANK_FRAME", color


@needs_ffmpeg
def test_probe_variance_is_per_channel_spatial(tmp_path):
    ff = resolve_ffmpeg_bin()
    cases = {}
    for name, src in (("red", "color=c=red:s=128x72"), ("test", "testsrc=s=128x72")):
        out = tmp_path / f"{name}.mp4"
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", src, "-frames:v", "3", "-pix_fmt", "yuv420p", str(out)], check=True, timeout=60)
        cases[name] = probe_video(ff, out)[1]
    assert max(cases["red"]) < 1.0  # 舊算法（三通道交錯混算）會得到約 14000
    assert min(cases["test"]) > 1.0


def test_dotdot_segments_are_always_rejected(tmp_path):
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), tmp_path / "a" / ".." / "escaped", blender_bin=_fake_blender(tmp_path))
    assert ei.value.code == "OUT_DIR_TRAVERSAL"
    assert not (tmp_path / "escaped").exists()


@needs_ffmpeg
def test_allowed_root_confines_out_dir(tmp_path, monkeypatch):
    _install_fake_run(monkeypatch)
    root = tmp_path / "root"
    root.mkdir()
    fake = _fake_blender(tmp_path)
    inside = run_blocking_preview(_spec(), root / "job1", blender_bin=fake, allowed_root=root)
    assert Path(inside["video_path"]).is_file()
    for bad in (tmp_path / "other", tmp_path, root, tmp_path / "rootx" / "job"):
        with pytest.raises(BlockingRenderError) as ei:
            run_blocking_preview(_spec(), bad, blender_bin=fake, allowed_root=root)
        assert ei.value.code == "OUT_DIR_OUTSIDE_ROOT", bad
    assert not (tmp_path / "other").exists() and not (tmp_path / "rootx").exists()


def _make_dir_link(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        if os.name != "nt":
            return False
        return subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True).returncode == 0


def _links_supported() -> bool:
    import tempfile

    base = Path(tempfile.mkdtemp(prefix="blk-link-"))
    try:
        (base / "t").mkdir()
        return _make_dir_link(base / "l", base / "t")
    finally:
        shutil.rmtree(base, ignore_errors=True)


_LINKS_OK = _links_supported()


def test_allowed_root_from_env(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("BLOCKING_OUTPUT_ROOT", str(root))
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), outside / "job", blender_bin=_fake_blender(tmp_path))
    assert ei.value.code == "OUT_DIR_OUTSIDE_ROOT"


@pytest.mark.skipif(not _LINKS_OK, reason="symlink/junction creation unavailable")
def test_symlink_or_junction_escape_is_rejected(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = root / "link"
    assert _make_dir_link(link, outside)
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), link / "job", blender_bin=_fake_blender(tmp_path), allowed_root=root)
    assert ei.value.code == "OUT_DIR_OUTSIDE_ROOT"
    assert not (outside / "job").exists()


def test_spec_has_motion():
    assert spec_has_motion(validate_spec(_spec())) is True
    static = _spec()
    for c in static["characters"]:
        c["path"] = c["path"][:1]
    static["camera"]["path"] = static["camera"]["path"][:1]
    assert spec_has_motion(validate_spec(static)) is False
    yaw_only = _spec()
    yaw_only["characters"][0]["path"][1]["position"] = list(yaw_only["characters"][0]["path"][0]["position"])
    yaw_only["characters"][1]["path"] = yaw_only["characters"][1]["path"][:1]
    yaw_only["camera"]["path"] = yaw_only["camera"]["path"][:1]
    assert spec_has_motion(validate_spec(yaw_only)) is True  # 只有轉向也算動作
    cam_only = _spec()
    cam_only["characters"][0]["path"] = cam_only["characters"][0]["path"][:1]
    cam_only["characters"][1]["path"] = cam_only["characters"][1]["path"][:1]
    assert spec_has_motion(validate_spec(cam_only)) is True


@needs_ffmpeg
def test_frozen_preview_rejected_when_spec_has_motion_but_allowed_when_static(tmp_path, monkeypatch):
    _install_fake_run(monkeypatch, frozen=True)
    fake = _fake_blender(tmp_path)
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), tmp_path / "o1", blender_bin=fake)
    assert ei.value.code == "FROZEN_PREVIEW"
    static = _spec()
    for c in static["characters"]:
        c["path"] = c["path"][:1]
    static["camera"]["path"] = static["camera"]["path"][:1]
    ok = run_blocking_preview(static, tmp_path / "o2", blender_bin=fake)  # 沒有動作的 spec，靜止畫面是正確的
    assert ok["video_frames"] == 24


@needs_ffmpeg
def test_moving_frames_pass_motion_check_and_report_diff(tmp_path, monkeypatch):
    _install_fake_run(monkeypatch)
    result = run_blocking_preview(_spec(), tmp_path / "o", blender_bin=_fake_blender(tmp_path))
    assert result["max_adjacent_diff"] > 0.02


@needs_ffmpeg
def test_blender_is_launched_with_factory_startup_and_disable_autoexec(tmp_path, monkeypatch):
    captured: list = []
    _install_fake_run(monkeypatch, captured=captured)
    run_blocking_preview(_spec(), tmp_path / "o", blender_bin=_fake_blender(tmp_path))
    cmd = captured[0]
    assert "--factory-startup" in cmd and "--disable-autoexec" in cmd
    assert cmd.index("--factory-startup") < cmd.index("--python") and cmd.index("--disable-autoexec") < cmd.index("--python")
    assert cmd.index("--background") < cmd.index("--python")


def test_out_dir_creation_is_atomic_and_maps_concurrent_creation(tmp_path, monkeypatch):
    seen = {}
    real_mkdir = Path.mkdir

    def spy_mkdir(self, mode=0o777, parents=False, exist_ok=False):
        if self.name == "job":
            seen["exist_ok"] = exist_ok
            raise FileExistsError  # 模擬競態：檢查之後、建立之前被別人建走
        return real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", spy_mkdir)
    with pytest.raises(BlockingRenderError) as ei:
        run_blocking_preview(_spec(), tmp_path / "job", blender_bin=_fake_blender(tmp_path))
    assert ei.value.code == "OUT_DIR_NOT_EMPTY" and seen["exist_ok"] is False
