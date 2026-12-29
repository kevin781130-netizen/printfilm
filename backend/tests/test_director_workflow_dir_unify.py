"""W4125：舊管線目錄（generated/p{pid}：shot_NNN_<ts>.mp4、final.mp4）與新工作流目錄
（generated/director/p{pid}：shot_NNN.mp4）併用。
RED→GREEN：status 掃兩目錄、鏡頭路徑解析可回舊檔、assemble 可用舊鏡頭。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import director_workflow as dw
from app.services import director_state as state

FFMPEG = shutil.which("ffmpeg")
need_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg missing")

OWNER = SimpleNamespace(id=1, role="user")
GENERAL_PROJECT = SimpleNamespace(id=2, user_id=1)


class FakeDB:
    def __init__(self, projects=None) -> None:
        self.projects = dict(projects or {})

    async def get(self, model, pid):
        return self.projects.get(int(pid))


def make_client(tmp_path, monkeypatch, db, user=OWNER):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    app = FastAPI()
    app.include_router(dw.router, prefix="/api")
    app.dependency_overrides[dw.get_current_user] = lambda: user
    app.dependency_overrides[dw.get_db] = lambda: db
    return TestClient(app)


def make_legacy_project(root: Path, pid: int = 2) -> Path:
    """重現舊管線產物：generated/p{pid}/shot_NNN_<ts>.mp4、final.mp4 與非 mp4 側材。"""
    d = root / "generated" / f"p{pid}"
    d.mkdir(parents=True, exist_ok=True)
    for n in (1, 2):
        (d / f"shot_{n:03d}_1798561196.mp4").write_bytes(b"x")
    (d / "final.mp4").write_bytes(b"x")
    (d / "shot_001_1798561196_last.jpg").write_bytes(b"x")
    stamp = 1_700_000_000
    for p in d.iterdir():
        os.utime(p, (stamp, stamp))
    return d


# ---- status 併用舊目錄 ----
def test_status_includes_legacy_shots(tmp_path):
    make_legacy_project(tmp_path)
    s = state.status(tmp_path, 2)
    assert s["generated"] == [1, 2]
    assert s["assembled_url"] == "/static/generated/p2/final.mp4"
    assert s["assembled_stale"] is False


def test_status_includes_per_shot_urls(tmp_path):
    """W4131 F1：status 附各鏡可播 URL——新約定檔用新目錄位址，舊檔用實際檔名。"""
    make_legacy_project(tmp_path)
    nd = tmp_path / "generated" / "director" / "p2"
    nd.mkdir(parents=True)
    (nd / "shot_001.mp4").write_bytes(b"x")  # 同 shot_no 新檔優先
    s = state.status(tmp_path, 2)
    assert s["shots"] == [
        {"shot_no": 1, "url": "/static/generated/director/p2/shot_001.mp4"},
        {"shot_no": 2, "url": "/static/generated/p2/shot_002_1798561196.mp4"},
    ]


def test_status_shots_empty_when_no_files(tmp_path):
    s = state.status(tmp_path, 3)
    assert s["generated"] == [] and s["shots"] == [] and s["assembled_url"] is None


def test_status_prefers_new_convention_shot(tmp_path):
    make_legacy_project(tmp_path)
    nd = tmp_path / "generated" / "director" / "p2"
    nd.mkdir(parents=True)
    (nd / "shot_001.mp4").write_bytes(b"x")
    s = state.status(tmp_path, 2)
    assert s["generated"] == [1, 2]


def test_status_endpoint_reads_legacy_project(tmp_path, monkeypatch):
    db = FakeDB(projects={2: GENERAL_PROJECT})
    make_legacy_project(tmp_path)
    c = make_client(tmp_path, monkeypatch, db)
    r = c.get("/api/director-workflow/status/2")
    assert r.status_code == 200, r.text
    assert r.json()["generated"] == [1, 2]
    assert r.json()["assembled_url"] == "/static/generated/p2/final.mp4"


# ---- 鏡頭路徑解析：新檔優先，缺新檔時回舊檔 ----
def test_resolve_shot_path_prefers_new_and_falls_back_to_legacy(tmp_path):
    d = make_legacy_project(tmp_path)
    assert state.resolve_shot_path(tmp_path, 2, 2) == d / "shot_002_1798561196.mp4"
    nd = tmp_path / "generated" / "director" / "p2"
    nd.mkdir(parents=True)
    (nd / "shot_001.mp4").write_bytes(b"x")
    assert state.resolve_shot_path(tmp_path, 2, 1) == nd / "shot_001.mp4"


# ---- assemble 可直接用舊鏡頭 ----
def _clip(path: Path, color="red", secs=1, size="320x240"):
    subprocess.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={secs}:r=24",
                     "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
                    check=True, capture_output=True)


@need_ffmpeg
def test_assemble_endpoint_uses_legacy_shots(tmp_path, monkeypatch):
    db = FakeDB(projects={2: GENERAL_PROJECT})
    d = tmp_path / "generated" / "p2"
    d.mkdir(parents=True)
    for n in (1, 2):
        _clip(d / f"shot_{n:03d}_1798561196.mp4")
    c = make_client(tmp_path, monkeypatch, db)
    r = c.post("/api/director-workflow/assemble", json={"project_id": 2, "mode": "mv", "expected_shots": [1, 2]})
    assert r.status_code == 200, r.text
    out = tmp_path / "generated" / "director" / "p2" / "assembled.mp4"
    assert out.is_file()
    r2 = c.get("/api/director-workflow/status/2")
    assert r2.json()["assembled_url"] == "/static/generated/director/p2/assembled.mp4"
    assert r2.json()["generated"] == [1, 2]
