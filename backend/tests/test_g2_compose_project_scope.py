"""G2×harden-paths 整併：production_compose_video 必須與 project_paths 的專案歸屬檢查等效。

harden-paths 從 STATIC_ROOT 逐層 lstat（含 ``generated`` 與 ``p{id}``）；g2 原本從已 resolve 的專案根目錄起算，
因此「p{id} 或 generated 本身是 junction／symlink」會被放行（#W831 發現）。本檔把該差異釘成回歸測試。
需要 numpy 與 ffmpeg（與 test_g2_compose.py 相同；缺 numpy 整檔 skip）。
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("numpy")

from app.printfilm_studio.mcp_server import McpAuthContext, UniversalDirectorMcpServer
from app.services import storage

from tests.test_g2_compose import make_clip  # noqa: E402


def _mklink_dir(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        proc = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if proc.returncode != 0:
            pytest.skip("cannot create junction in this environment")
    else:
        link.symlink_to(target, target_is_directory=True)


def _rmlink(link: Path) -> None:
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
    else:
        link.unlink()


def _server():
    async def resolver(project_id: int):
        raise AssertionError("compose must not load the canvas")

    return UniversalDirectorMcpServer(resolver)  # 正式佈局：媒體根為 static/generated/p{id}


def _call(args: dict) -> dict:
    auth = McpAuthContext(principal_id="t", allowed_project_ids=frozenset({1}), allow_write=True)
    return asyncio.run(_server().call_tool(auth, "production_compose_video", {"project_id": 1, **args}))


@pytest.fixture()
def layout(tmp_path, monkeypatch):
    static = tmp_path / "static"
    monkeypatch.setattr(storage, "STATIC_ROOT", static)
    monkeypatch.setattr(storage, "GENERATED_ROOT", static / "generated")
    (static / "generated").mkdir(parents=True)
    return static


def test_project_dir_junction_is_rejected(layout, tmp_path):
    outside = tmp_path / "outside_p1"
    outside.mkdir()
    make_clip(outside / "a.mp4", seconds=0.5)
    make_clip(outside / "b.mp4", seconds=0.5)
    link = layout / "generated" / "p1"
    _mklink_dir(link, outside)
    try:
        with pytest.raises(ValueError) as exc:
            _call({"segments": ["a.mp4", "b.mp4"], "output": "final.mp4"})
        assert "INVALID_PROJECT_PATH" in str(exc.value)
        assert not (outside / "final.mp4").exists()
    finally:
        _rmlink(link)


def test_generated_dir_junction_is_rejected(layout, tmp_path):
    real = tmp_path / "real_generated"
    (real / "p1").mkdir(parents=True)
    make_clip(real / "p1" / "a.mp4", seconds=0.5)
    make_clip(real / "p1" / "b.mp4", seconds=0.5)
    (layout / "generated").rmdir()
    link = layout / "generated"
    _mklink_dir(link, real)
    try:
        with pytest.raises(ValueError) as exc:
            _call({"segments": ["a.mp4", "b.mp4"], "output": "final.mp4"})
        assert "INVALID_PROJECT_PATH" in str(exc.value)
        assert not (real / "p1" / "final.mp4").exists()
    finally:
        _rmlink(link)


def test_normal_layout_still_composes(layout):
    proj = storage.project_dir(1)
    make_clip(proj / "a.mp4", seconds=0.5)
    make_clip(proj / "b.mp4", seconds=0.5)
    result = _call({"segments": ["a.mp4", "b.mp4"], "output": "final.mp4"})
    assert (proj / "final.mp4").is_file() and result["segment_count"] == 2
