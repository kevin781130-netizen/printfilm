"""FP-G2：production_compose_video（成片合成）。ffmpeg 現場合成 <2 秒含音訊測試片；不碰 GPU／影片 API。

需要 numpy 與系統 ffmpeg/ffprobe。缺 numpy 時整檔 skip（venv 目前未安裝，見實作報告）；缺 ffmpeg 直接失敗。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import struct
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import pytest

pytest.importorskip("numpy")

from app.printfilm_studio.mcp_server import McpAuthContext, McpPermissionError, UniversalDirectorMcpServer
from app.services import storage

FFMPEG = shutil.which("ffmpeg") or r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"
FFPROBE = shutil.which("ffprobe") or r"C:\Program Files\ffmpeg\bin\ffprobe.exe"
if not (Path(FFMPEG).is_file() and Path(FFPROBE).is_file()):  # pragma: no cover
    pytest.fail("ffmpeg/ffprobe are required for FP-G2 tests")


def make_clip(dest: Path, *, seconds: float = 1.0, size: str = "320x240", fps: int = 25, audio: bool = True, freq: int = 440) -> Path:
    cmd = [FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={size}:rate={fps}:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "5"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-shortest"]
    cmd += [str(dest)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    return dest


def probe(path: Path) -> dict:
    out = subprocess.run([FFPROBE, "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(path)],
                         check=True, capture_output=True, timeout=60).stdout
    return json.loads(out)


def decode_audio(path: Path):
    import numpy as np

    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-vn", "-ac", "2", "-ar", "48000", "-f", "f32le", "-"],
                         check=True, capture_output=True, timeout=60).stdout
    return np.frombuffer(raw, dtype="<f4").reshape(-1, 2)


@pytest.fixture()
def root(tmp_path):
    r = tmp_path / "generated" / "p1"
    r.mkdir(parents=True)
    return r


def _server(root: Path):
    async def resolver(project_id: int):
        raise AssertionError("compose must not load the canvas")

    return UniversalDirectorMcpServer(resolver, previs_output_dir=root)


def _auth(write=True, projects=(1,)):
    return McpAuthContext(principal_id="t", allowed_project_ids=frozenset(projects), allow_write=write)


def call(root: Path, args: dict, *, auth=None) -> dict:
    return asyncio.run(_server(root).call_tool(auth or _auth(), "production_compose_video", {"project_id": 1, **args}))


def err(root: Path, args: dict, code: str, *, auth=None) -> str:
    with pytest.raises(ValueError) as exc:
        call(root, args, auth=auth)
    assert code in str(exc.value), str(exc.value)
    return str(exc.value)


def leftovers(root: Path) -> list[str]:
    return sorted(p.name for p in root.rglob("*") if ".joining" in p.name or p.name.endswith(".timeline.json"))


# ------------------------------------------------------------------ 成功案例


def test_compose_three_clips_duration_frames_audio_and_timeline(root):
    sizes = (1.0, 1.2, 0.8)
    for i, sec in enumerate(sizes):
        make_clip(root / f"s{i}.mp4", seconds=sec)
    frames_in = [int(probe(root / f"s{i}.mp4")["streams"][0]["nb_read_frames"]) for i in range(3)]
    result = call(root, {"segments": ["s0.mp4", "s1.mp4", "s2.mp4"], "output": "final.mp4"})

    out = root / "final.mp4"
    assert Path(result["output_path"]) == out.resolve() and out.is_file()
    info = probe(out)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert int(video["nb_read_frames"]) == sum(frames_in) == result["verification"]["frames"] == result["expected_frames"]
    assert Fraction(video["r_frame_rate"]) == 25
    assert audio["codec_name"] == "aac"
    assert abs(float(info["format"]["duration"]) - sum(frames_in) / 25) < 0.1
    # 音訊：長度與影片一致、無缺口（以 10ms 視窗檢查：不得出現連續靜音，正弦波每個視窗 RMS 都應明顯 > 0）
    pcm = decode_audio(out)
    assert abs(len(pcm) / 48000 - sum(frames_in) / 25) < 0.1
    import numpy as np

    mono = pcm.mean(axis=1)
    win = 480
    rms = np.sqrt((mono[: len(mono) // win * win].reshape(-1, win) ** 2).mean(axis=1))
    # AAC 編碼啟動／結尾各有少量衰減；中間部分每個 10ms 視窗都必須有訊號
    assert rms[3:-3].min() > 0.05, f"audio gap detected: min rms {rms[3:-3].min():.4f}"
    # timeline.json 與回傳一致
    tl = json.loads((root / "final.timeline.json").read_text(encoding="utf-8"))
    assert [e["frames"] for e in tl] == frames_in == [e["frames"] for e in result["timeline"]]
    assert all(e["fps"] == "25" and e["has_audio"] for e in tl)
    assert result["audio_join"] == ["endpoint_only_no_context", "original"]
    assert result["segment_count"] == 3 and result["seam_ms"] == 3
    assert leftovers(root) == ["final.timeline.json"]


def test_compose_accepts_subdirectory_absolute_and_custom_seam(root):
    (root / "clips").mkdir()
    make_clip(root / "clips" / "a.mp4", seconds=0.6)
    make_clip(root / "b.mp4", seconds=0.6)
    result = call(root, {"segments": ["clips/a.mp4", str(root / "b.mp4")], "output": "clips/out.mp4", "seam_ms": 10})
    assert result["seam_ms"] == 10 and (root / "clips" / "out.mp4").is_file()


def test_compose_without_audio_in_all_segments_is_allowed(root):
    make_clip(root / "a.mp4", seconds=0.5, audio=False)
    make_clip(root / "b.mp4", seconds=0.5, audio=False)
    result = call(root, {"segments": ["a.mp4", "b.mp4"], "output": "o.mp4"})
    assert result["verification"]["frames"] == 26 or result["verification"]["frames"] == result["expected_frames"]


def test_compose_production_layout_returns_public_url_and_accepts_static_url(tmp_path, monkeypatch):
    static = tmp_path / "static"
    monkeypatch.setattr(storage, "STATIC_ROOT", static)
    monkeypatch.setattr(storage, "GENERATED_ROOT", static / "generated")
    proj = storage.project_dir(1)
    make_clip(proj / "a.mp4", seconds=0.5)
    make_clip(proj / "b.mp4", seconds=0.5)

    async def resolver(project_id: int):
        raise AssertionError

    server = UniversalDirectorMcpServer(resolver)  # 正式佈局：媒體根為 static/generated/p{id}
    result = asyncio.run(server.call_tool(_auth(), "production_compose_video", {
        "project_id": 1, "segments": ["/static/generated/p1/a.mp4", "b.mp4"], "output": "final.mp4"}))
    assert result["output_url"].endswith("/static/generated/p1/final.mp4")
    assert (proj / "final.mp4").is_file()


# ------------------------------------------------------------------ 錯誤案例（fail-closed）


def test_missing_segment_rejected_and_nothing_written(root):
    make_clip(root / "a.mp4", seconds=0.5)
    err(root, {"segments": ["a.mp4", "ghost.mp4"], "output": "o.mp4"}, "INVALID_PROJECT_PATH")
    assert not (root / "o.mp4").exists() and leftovers(root) == []


@pytest.mark.parametrize("bad", [
    "../p2/x.mp4", "a/../../p2/x.mp4", "..\\p2\\x.mp4", "%2e%2e/p2/x.mp4", "a.mp4\x00.png", "C:/Windows/x.mp4",
    "/etc/passwd", "file:///C:/x.mp4", "/static/generated/p2/x.mp4", "sub\\a.mp4", "a.mp4.", "a.mp4 ",
])
def test_path_escape_variants_rejected_uniformly(root, bad):
    make_clip(root / "a.mp4", seconds=0.5)
    (root.parent / "p2").mkdir()
    make_clip(root.parent / "p2" / "x.mp4", seconds=0.5)
    missing = err(root, {"segments": ["a.mp4", "does_not_exist.mp4"], "output": "o.mp4"}, "INVALID_PROJECT_PATH")
    got = err(root, {"segments": ["a.mp4", bad], "output": "o.mp4"}, "INVALID_PROJECT_PATH")
    assert got == missing  # 不透露專案外檔案是否存在
    assert leftovers(root) == [] and not (root / "o.mp4").exists()


def test_foreign_project_absolute_path_rejected(root):
    make_clip(root / "a.mp4", seconds=0.5)
    other = root.parent / "p2"
    other.mkdir()
    make_clip(other / "x.mp4", seconds=0.5)
    err(root, {"segments": ["a.mp4", str(other / "x.mp4")], "output": "o.mp4"}, "INVALID_PROJECT_PATH")


def test_output_escape_and_bad_output_rejected(root):
    make_clip(root / "a.mp4", seconds=0.5)
    make_clip(root / "b.mp4", seconds=0.5)
    segs = ["a.mp4", "b.mp4"]
    err(root, {"segments": segs, "output": "../escape.mp4"}, "INVALID_PROJECT_PATH")
    err(root, {"segments": segs, "output": str(root.parent / "escape.mp4")}, "INVALID_PROJECT_PATH")
    err(root, {"segments": segs, "output": "missing_dir/o.mp4"}, "INVALID_PROJECT_PATH")
    err(root, {"segments": segs, "output": "o.avi"}, "INVALID_PROJECT_PATH")
    err(root, {"segments": segs, "output": ""}, "INVALID_PROJECT_PATH")
    assert not (root.parent / "escape.mp4").exists()


def test_output_exists_and_output_is_segment_rejected(root):
    make_clip(root / "a.mp4", seconds=0.5)
    make_clip(root / "b.mp4", seconds=0.5)
    (root / "taken.mp4").write_bytes(b"keep")
    err(root, {"segments": ["a.mp4", "b.mp4"], "output": "taken.mp4"}, "OUTPUT_EXISTS")
    assert (root / "taken.mp4").read_bytes() == b"keep"
    err(root, {"segments": ["a.mp4", "b.mp4"], "output": "a.mp4"}, "OUTPUT_EXISTS")
    (root / "o.timeline.json").write_text("{}")
    err(root, {"segments": ["a.mp4", "b.mp4"], "output": "o.mp4"}, "OUTPUT_EXISTS")


def test_empty_single_and_malformed_segment_lists_rejected(root):
    make_clip(root / "a.mp4", seconds=0.5)
    err(root, {"segments": [], "output": "o.mp4"}, "EMPTY_SEGMENTS")
    err(root, {"segments": ["a.mp4"], "output": "o.mp4"}, "TOO_FEW_SEGMENTS")
    err(root, {"segments": "a.mp4", "output": "o.mp4"}, "EMPTY_SEGMENTS")
    err(root, {"segments": ["a.mp4", 5], "output": "o.mp4"}, "INVALID_PROJECT_PATH")
    err(root, {"segments": ["a.mp4"] * 65, "output": "o.mp4"}, "TOO_MANY_SEGMENTS")
    assert leftovers(root) == []


@pytest.mark.parametrize("seam", [0, -1, 121, "3", 1.5, True])
def test_invalid_seam_rejected(root, seam):
    make_clip(root / "a.mp4", seconds=0.5)
    make_clip(root / "b.mp4", seconds=0.5)
    err(root, {"segments": ["a.mp4", "b.mp4"], "output": "o.mp4", "seam_ms": seam}, "INVALID_SEAM_MS")


@pytest.mark.parametrize("kind", ["size", "fps", "audio"])
def test_spec_mismatch_rejected_without_output(root, kind):
    make_clip(root / "a.mp4", seconds=0.5)
    kw = {"size": {"size": "160x120"}, "fps": {"fps": 30}, "audio": {"audio": False}}[kind]
    make_clip(root / "b.mp4", seconds=0.5, **kw)
    err(root, {"segments": ["a.mp4", "b.mp4"], "output": "o.mp4"}, "SEGMENT_SPEC_MISMATCH")
    assert not (root / "o.mp4").exists() and leftovers(root) == []


def test_corrupt_segment_fails_closed_with_probe_error(root):
    make_clip(root / "a.mp4", seconds=0.5)
    (root / "bad.mp4").write_bytes(b"not a video" * 100)
    err(root, {"segments": ["a.mp4", "bad.mp4"], "output": "o.mp4"}, "PROBE_FAILED")
    assert leftovers(root) == []


def test_symlink_or_junction_segment_and_directory_rejected(root, tmp_path):
    make_clip(root / "a.mp4", seconds=0.5)
    outside = tmp_path / "outside"
    outside.mkdir()
    make_clip(outside / "x.mp4", seconds=0.5)
    link = root / "linked"
    if sys.platform == "win32":
        proc = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
        if proc.returncode != 0:
            pytest.skip("cannot create junction in this environment")
    else:
        os.symlink(outside, link, target_is_directory=True)
    try:
        err(root, {"segments": ["a.mp4", "linked/x.mp4"], "output": "o.mp4"}, "INVALID_PROJECT_PATH")
        err(root, {"segments": ["a.mp4", "a.mp4"], "output": "linked/o.mp4"}, "INVALID_PROJECT_PATH")
        assert not (outside / "o.mp4").exists()
    finally:
        if sys.platform == "win32":
            subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
        else:
            link.unlink()


def test_file_symlink_segment_rejected(root, tmp_path):
    if sys.platform == "win32":
        pytest.skip("file symlink needs privilege on Windows; directory junction case covers reparse points")
    make_clip(root / "a.mp4", seconds=0.5)
    make_clip(tmp_path / "x.mp4", seconds=0.5)
    os.symlink(tmp_path / "x.mp4", root / "ln.mp4")
    err(root, {"segments": ["a.mp4", "ln.mp4"], "output": "o.mp4"}, "INVALID_PROJECT_PATH")


# ------------------------------------------------------------------ 授權與註冊


def test_read_only_and_foreign_project_denied(root):
    make_clip(root / "a.mp4", seconds=0.5)
    make_clip(root / "b.mp4", seconds=0.5)
    with pytest.raises(McpPermissionError):
        call(root, {"segments": ["a.mp4", "b.mp4"], "output": "o.mp4"}, auth=_auth(write=False))
    with pytest.raises(McpPermissionError):
        call(root, {"segments": ["a.mp4", "b.mp4"], "output": "o.mp4"}, auth=_auth(projects=(2,)))
    assert not (root / "o.mp4").exists()


def test_tool_is_listed_as_mutating_with_schema(root):
    tools = {t["name"]: t for t in _server(root).list_tools(_auth())}
    tool = tools["production_compose_video"]
    assert tool["inputSchema"]["required"] == ["project_id", "segments", "output"]
    assert tool["annotations"]["readOnlyHint"] is False
