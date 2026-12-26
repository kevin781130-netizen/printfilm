"""Step 2 白模預演 API 與任務服務測試：擁有者限制、allowed_root 專案隔離、錯誤對應、實機冒煙。"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from app.services.blocking.runner import (
    BlockingRenderError,
    VIDEO_NAME,
    run_blocking_preview,
)
from app.services.blocking.schema import BlockingSpecError
from app.services.blocking.service import BlockingJobService, BlockingServiceError

BLENDER_BIN = os.environ.get("BLENDER_BIN", "").strip()
_REAL = bool(BLENDER_BIN) and Path(BLENDER_BIN).is_file()


def _spec() -> dict:
    return {
        "fps": 24,
        "duration_sec": 1.0,
        "scene": {"width_m": 8.0, "depth_m": 6.0},
        "props": [{"position": [0.0, 2.0], "size_m": 0.5}],
        "characters": [
            {"id": "A", "color": "#8FBF8F", "path": [
                {"frame": 0, "position": [-1.2, -0.8], "yaw_deg": 20.0},
                {"frame": 23, "position": [-1.0, -0.6], "yaw_deg": 35.0}]},
            {"id": "B", "color": "#B48FBF", "path": [
                {"frame": 0, "position": [1.0, 0.8], "yaw_deg": 200.0},
                {"frame": 23, "position": [1.2, 0.6], "yaw_deg": 215.0}]},
        ],
        "camera": {"lens_mm": 35.0, "path": [
            {"frame": 0, "position": [0.0, -4.0, 1.5], "yaw_deg": 0.0, "pitch_deg": -4.0},
            {"frame": 23, "position": [0.3, -3.8, 1.5], "yaw_deg": -3.0, "pitch_deg": -4.0}]},
    }


class FakeRunner:
    def __init__(self, fail: Exception | None = None):
        self.calls: list[dict] = []
        self.fail = fail

    def __call__(self, spec, out_dir, *, allowed_root=None, timeout=600, **kw):
        out = Path(out_dir)
        self.calls.append({"out_dir": out, "allowed_root": Path(allowed_root) if allowed_root else None})
        out.mkdir(parents=True, exist_ok=True)
        if self.fail:
            (out / "partial.bin").write_bytes(b"x")
            raise self.fail
        (out / VIDEO_NAME).write_bytes(b"MP4DATA")
        return {"frame_count": 24, "duration_sec": 1.0}


# ============================ 服務層 ============================

def test_service_isolates_per_project_and_passes_allowed_root(tmp_path):
    runner = FakeRunner()
    svc = BlockingJobService(tmp_path, runner)
    meta = svc.create_preview(1, _spec())
    call = runner.calls[0]
    assert call["allowed_root"] == tmp_path / "1"
    assert call["out_dir"].parent == tmp_path / "1" and call["out_dir"].name == meta["job_id"]
    assert len(meta["job_id"]) == 32 and meta["frame_count"] == 24
    assert svc.latest(1)["job_id"] == meta["job_id"]
    assert svc.latest(2) is None  # 專案隔離
    assert svc.video_path(1).read_bytes() == b"MP4DATA"
    assert svc.video_path(2) is None


def test_invalid_spec_is_rejected_before_any_directory_or_runner_call(tmp_path):
    runner = FakeRunner()
    svc = BlockingJobService(tmp_path / "root", runner)
    bad = _spec()
    bad["fps"] = 30
    with pytest.raises(BlockingSpecError):
        svc.create_preview(1, bad)
    assert runner.calls == [] and not (tmp_path / "root").exists()


def test_failed_job_leaves_no_partial_output_and_keeps_previous_latest(tmp_path):
    ok = BlockingJobService(tmp_path, FakeRunner())
    first = ok.create_preview(1, _spec())
    failing = BlockingJobService(tmp_path, FakeRunner(fail=BlockingRenderError("BLENDER_FAILED", "boom")))
    with pytest.raises(BlockingRenderError):
        failing.create_preview(1, _spec())
    dirs = sorted(p.name for p in (tmp_path / "1").iterdir() if p.is_dir())
    assert dirs == [first["job_id"]]  # 失敗任務的目錄已清除
    assert ok.latest(1)["job_id"] == first["job_id"]


@pytest.mark.parametrize("pid", [0, -1, "1", True, None, 1.5, "../x"])
def test_project_id_must_be_a_positive_int(tmp_path, pid):
    with pytest.raises(BlockingServiceError) as ei:
        BlockingJobService(tmp_path, FakeRunner()).create_preview(pid, _spec())
    assert ei.value.code == "PROJECT_ID_INVALID"


def test_latest_rejects_tampered_or_missing_records(tmp_path):
    svc = BlockingJobService(tmp_path, FakeRunner())
    meta = svc.create_preview(1, _spec())
    latest = tmp_path / "1" / "latest.json"
    bad = json.loads(latest.read_text(encoding="utf-8"))
    bad["job_id"] = "../../etc"
    latest.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(BlockingServiceError) as ei:
        svc.latest(1)
    assert ei.value.code == "LATEST_CORRUPT"
    latest.write_text("{not json", encoding="utf-8")
    with pytest.raises(BlockingServiceError):
        svc.latest(1)
    latest.write_text(" " * 300_000, encoding="utf-8")
    with pytest.raises(BlockingServiceError):
        svc.latest(1)
    bad2 = dict(meta, spec={"fps": 30})
    latest.write_text(json.dumps(bad2), encoding="utf-8")
    with pytest.raises(BlockingServiceError):
        svc.latest(1)
    latest.write_text(json.dumps(meta), encoding="utf-8")
    (tmp_path / "1" / meta["job_id"] / VIDEO_NAME).unlink()
    assert svc.latest(1) is None  # 影片不存在 → 視為沒有


def test_real_runner_refuses_other_projects_directory_via_allowed_root(tmp_path):
    root1, root2 = tmp_path / "1", tmp_path / "2"
    root1.mkdir()
    root2.mkdir()
    for target in (root2 / "job", tmp_path / "job", root1):
        with pytest.raises(BlockingRenderError) as ei:
            run_blocking_preview(_spec(), target, blender_bin=__file__, allowed_root=root1)
        assert ei.value.code == "OUT_DIR_OUTSIDE_ROOT", target
    assert not (root2 / "job").exists()


# ============================ HTTP 層 ============================

@pytest.fixture
def api(tmp_path):
    pytest.importorskip("jose", reason="app.deps needs python-jose (present in filmprint venv, absent in py3.11)")
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from app.api import blocking as mod
    from app.api import model_options as mo

    runner = FakeRunner()
    app = FastAPI()
    app.include_router(mod.router, prefix="/api")
    svc = BlockingJobService(tmp_path, runner)
    app.dependency_overrides[mod.get_service] = lambda: svc

    async def owned(project_id: int):
        if project_id != 1:
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND"})
        return project_id

    app.dependency_overrides[mo.get_owned_project_id] = owned
    return TestClient(app), runner, svc, mod


def test_api_happy_path_never_leaks_paths(api, tmp_path):
    client, runner, svc, _ = api
    r = client.post("/api/projects/1/blocking/preview", json={"spec": _spec()})
    assert r.status_code == 200
    body = r.json()
    assert body["frame_count"] == 24 and len(body["job_id"]) == 32
    assert str(tmp_path) not in r.text and "video_path" not in body
    got = client.get("/api/projects/1/blocking/latest")
    assert got.status_code == 200 and got.json()["job_id"] == body["job_id"] and got.json()["spec"]["fps"] == 24
    vid = client.get("/api/projects/1/blocking/latest/video")
    assert vid.status_code == 200 and vid.content == b"MP4DATA" and vid.headers["content-type"] == "video/mp4"
    assert runner.calls[0]["allowed_root"] == tmp_path / "1"


def test_api_non_owner_gets_404_on_every_endpoint(api):
    client, runner, _, _ = api
    assert client.post("/api/projects/2/blocking/preview", json={"spec": _spec()}).status_code == 404
    assert client.get("/api/projects/2/blocking/latest").status_code == 404
    assert client.get("/api/projects/2/blocking/latest/video").status_code == 404
    assert runner.calls == []


def test_api_validation_and_not_found(api):
    client, runner, _, _ = api
    assert client.get("/api/projects/1/blocking/latest").json()["detail"]["code"] == "BLOCKING_NOT_FOUND"
    assert client.get("/api/projects/1/blocking/latest/video").status_code == 404
    bad = _spec()
    bad["fps"] = 30
    r = client.post("/api/projects/1/blocking/preview", json={"spec": bad})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "INVALID_FPS"
    assert client.post("/api/projects/1/blocking/preview", json={"spec": _spec(), "out_dir": "../x"}).status_code == 422
    assert client.post("/api/projects/1/blocking/preview", json={}).status_code == 422
    assert runner.calls == []


@pytest.mark.parametrize("code,status", [
    ("BLENDER_BIN_MISSING", 503), ("BLENDER_BIN_NOT_FOUND", 503), ("FFMPEG_NOT_FOUND", 503),
    ("BLENDER_TIMEOUT", 504), ("BLENDER_FAILED", 500), ("BLANK_FRAME", 500),
])
def test_api_maps_render_errors_without_leaking_details(api, tmp_path, code, status):
    client, runner, _, mod = api
    runner.fail = BlockingRenderError(code, f"secret detail {tmp_path}")
    r = client.post("/api/projects/1/blocking/preview", json={"spec": _spec()})
    assert r.status_code == status and r.json()["detail"]["code"] == code
    if status == 500:
        assert str(tmp_path) not in r.text and "secret detail" not in r.text
    assert client.get("/api/projects/1/blocking/latest").status_code == 404  # 失敗不產生 latest


def test_api_allows_only_one_preview_at_a_time(api, monkeypatch):
    client, runner, _, mod = api

    class Busy:
        def locked(self):
            return True

    monkeypatch.setattr(mod, "_LOCK", Busy())
    r = client.post("/api/projects/1/blocking/preview", json={"spec": _spec()})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "BLOCKING_BUSY"
    assert runner.calls == []


def test_api_serializes_concurrent_requests(api):
    client, runner, svc, mod = api
    gate, started = threading.Event(), threading.Event()
    inner = runner

    def slow(spec, out_dir, **kw):
        started.set()
        gate.wait(10)
        return inner(spec, out_dir, **kw)

    svc._runner = slow
    results = {}

    def first():
        results["a"] = client.post("/api/projects/1/blocking/preview", json={"spec": _spec()}).status_code

    t = threading.Thread(target=first)
    t.start()
    assert started.wait(10)
    second = client.post("/api/projects/1/blocking/preview", json={"spec": _spec()})
    gate.set()
    t.join(15)
    assert second.status_code == 429 and results["a"] == 200


@pytest.mark.skipif(not _REAL, reason="BLENDER_BIN not set (real-machine smoke skipped)")
def test_api_real_blender_end_to_end(api, monkeypatch, tmp_path):
    client, _, _, mod = api
    from app.api import blocking as blocking_mod

    real_svc = BlockingJobService(tmp_path / "real")
    client.app.dependency_overrides[blocking_mod.get_service] = lambda: real_svc
    monkeypatch.setenv("BLENDER_BIN", BLENDER_BIN)
    r = client.post("/api/projects/1/blocking/preview", json={"spec": _spec()})
    assert r.status_code == 200, r.text
    vid = client.get("/api/projects/1/blocking/latest/video")
    assert vid.status_code == 200 and len(vid.content) > 1000 and vid.content[4:8] == b"ftyp"
