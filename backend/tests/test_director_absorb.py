from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import director_workflow as workflow
from app.services import director_absorb_media
from app.services.private_media import GuardedStaticFiles

from app.api import director_absorb as absorb


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = FastAPI()
    monkeypatch.setattr(absorb, "STATIC_ROOT", tmp_path)
    monkeypatch.setenv("FILMPRINT_BLOCKING_ROOT", str(tmp_path / "blocking-work"))
    app.include_router(absorb.router, prefix="/api")
    monkeypatch.setattr(workflow, "STATIC_ROOT", tmp_path)
    app.mount("/static", GuardedStaticFiles(directory=tmp_path))

    class DB:
        async def get(self, model, pid):
            return SimpleNamespace(id=pid, user_id=7) if pid == 2 else None

    app.dependency_overrides[workflow.get_db] = DB
    app.dependency_overrides[workflow.get_current_user] = lambda: SimpleNamespace(id=7, role="user")
    return TestClient(app)


PREFIX = "/api/director-workflow"


def test_mv_validates_file_and_measures_audio(client, tmp_path, monkeypatch):
    import wave

    path = tmp_path / "song.wav"
    with wave.open(str(path), "wb") as sound:
        sound.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        sound.writeframes(b"\0\0" * (8000 * 25))
    url = PREFIX + "/mv-analyze"
    assert client.post(url, json={"audio_url": "/static/missing.wav"}).status_code == 400
    response = client.post(url, json={"audio_url": "/static/song.wav", "bpm_hint": 120})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["duration_s"] == 25 and data["bpm"] == 120
    assert 0 == data["intro_s"] < data["verse_s"] < data["chorus_s"] < data["outro_s"] < 25
    monkeypatch.setattr(director_absorb_media, "_detect_bpm", lambda _: None)
    fallback = client.post(url, json={"audio_url": "/static/song.wav"}).json()
    assert fallback["bpm_source"] == "default" and fallback["bpm"] == 120


def test_batch_renders_in_order_and_scopes_status(client, tmp_path, monkeypatch):
    url = PREFIX + "/batch-render/2"
    data = {"mode": "short_drama", "models": ["minimax-h3"], "allowed_models": ["minimax-h3"],
            "shots": [{"shot_no": 2, "prompt": "second"}, {"shot_no": 1, "prompt": "first"}]}
    for shot in data["shots"]:
        shot["duration_s"] = 5
    assert client.post(url, json=data).status_code == 400
    begun, release = threading.Event(), threading.Event()
    order = []

    def fake(transport, plan):
        order.append(plan.shot_no)
        begun.set()
        if not release.wait(5):
            raise TimeoutError
        return b"video"

    monkeypatch.setattr(workflow, "_client_factory", object)
    monkeypatch.setattr(workflow.tela, "render_shot", fake)
    try:
        response = client.post(url, json={**data, "confirm_gpu": True})
        assert response.status_code == 202, response.text
        job_url = PREFIX + "/batch-status/" + response.json()["job_id"]
        assert begun.wait(3)
        active = client.get(job_url).json()
        assert active["status"] == "running" and active["current_shot"] == 1
    finally:
        release.set()
    for _ in range(100):
        result = client.get(job_url).json()
        if result["status"] == "done":
            break
        time.sleep(0.01)
    assert result["status"] == "done" and result["completed"] == 2
    assert order == [1, 2] and len(result["results"]) == 2
    client.app.dependency_overrides[workflow.get_current_user] = lambda: SimpleNamespace(id=8, role="user")
    assert client.get(job_url).status_code == 404


def test_actor_library_round_trips_and_is_user_scoped(client, tmp_path):
    url = PREFIX + "/actor-library"
    assert client.get(url).json() == []
    (tmp_path / "head.png").write_bytes(b"head")
    (tmp_path / "sheet.png").write_bytes(b"sheet")
    body = {"name": "Ada", "voice": "Vivian", "head_url": "/static/head.png", "sheet_url": "/static/sheet.png"}
    response = client.post(url, json=body)
    assert response.status_code == 201, response.text
    actor = response.json()
    assert client.get(url).json() == [actor]
    assert (tmp_path / "actor_library" / "actors.json").is_file()
    assert client.get("/static/actor_library/actors.json").status_code == 404
    ids = url + "/" + actor["id"]
    dep = workflow.get_current_user
    previous = client.app.dependency_overrides[dep]
    client.app.dependency_overrides[dep] = lambda: SimpleNamespace(id=8, role="user")
    assert client.get(url).json() == []
    assert client.delete(ids).status_code == 404
    client.app.dependency_overrides[dep] = previous
    assert client.delete(ids).status_code == 204
    assert client.get(url).json() == []


def test_blocking_lists_static_and_publishes_existing_previews(client, tmp_path):
    url = PREFIX + "/blocking-clips/2"
    assert client.get(url).json() == []
    clips = workflow.director_state.project_dir(tmp_path, 2) / "blocking"
    clips.mkdir(parents=True)
    (clips / "walk.mp4").write_bytes(b"walk")
    artifact = tmp_path / "blocking-work" / "2" / ("a" * 32) / "blocking_preview.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"preview")
    output = client.get(url).json()
    assert {row["name"] for row in output} == {"walk.mp4", "blocking-" + "a" * 32 + ".mp4"}
    assert {workflow.director_refs.resolve_static_ref(row["url"], tmp_path) for row in output}
    assert client.get(url.replace("/2", "/99")).status_code == 404


def test_master_exports_cutpilot_contract_and_workspace_dialogue(client, tmp_path):
    url = PREFIX + "/export-master/2"
    assert client.post(url).status_code == 409
    folder = workflow.director_state.project_dir(tmp_path, 2)
    folder.mkdir(parents=True)
    shot = folder / "shot_001.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=24:d=1",
                    "-c:v", "libx264", str(shot)], capture_output=True, check=True)
    shutil.copyfile(shot, folder / "assembled.mp4")
    workflow.director_state.save_workspace(tmp_path, 2, {"shots": [
        {"shot_no": 1, "dialogues": [{"role_slot": 2, "text": "Hello"}]}]})
    response = client.post(url)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["shot_count"] == 1 and body["master_video_url"].endswith("/assembled.mp4")
    doc = json.loads(Path(workflow.director_refs.resolve_static_ref(body["handoff_url"], tmp_path)).read_text("utf-8"))
    assert doc["source"]["caption_state"] == "clean" and doc["source"]["frame_count"] == 24
    assert doc["model_metadata"]["director_shots"][0]["url"].endswith("shot_001.mp4")
    assert doc["dialogue"][0]["text"] == "Hello"

def test_director_extensions_are_mounted_on_main_app():
    from app.main import app

    mounted = {(route.path, method) for route in app.routes if hasattr(route, "methods")
               for method in route.methods}
    assert {(PREFIX + route.path.removeprefix("/director-workflow"), method)
            for route in absorb.router.routes for method in route.methods} <= mounted


def test_open_output_folder_checks_access_and_creates_project_directory(client, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(absorb, "_OPEN_FOLDER", opened.append, raising=False)
    url = PREFIX + "/open-output-folder"
    expected = workflow.director_state.project_dir(tmp_path, 2)
    assert client.post(url + "/99").status_code == 404
    assert not expected.exists() and not opened
    response = client.post(url + "/2")
    assert response.status_code == 200, response.text
    assert expected.is_dir() and opened == [expected.resolve()]
    assert response.json() == {"ok": True, "path": str(expected.resolve())}


def test_open_output_folder_rejects_redirected_directory_and_handles_launch_failure(client, tmp_path, monkeypatch):
    def fail(path):
        raise OSError("internal launcher error")

    url = PREFIX + "/open-output-folder/2"
    with monkeypatch.context() as patch:
        patch.setattr(workflow.director_state, "project_dir", lambda root, pid: root.parent / "outside")
        patch.setattr(absorb, "_OPEN_FOLDER", lambda path: pytest.fail(f"opened {path}"), raising=False)
        assert client.post(url).status_code == 400
    monkeypatch.setattr(absorb, "_OPEN_FOLDER", fail, raising=False)
    response = client.post(url)
    assert response.status_code == 500
    assert response.json()["detail"] == "無法開啟輸出資料夾，請確認檔案總管可用後再試。"


# ---- W4453：批次取消與失敗分類 ----
def _batch_data(n=3):
    return {"mode": "short_drama", "models": ["minimax-h3"], "allowed_models": ["minimax-h3"], "confirm_gpu": True,
            "shots": [{"shot_no": i, "prompt": f"shot {i}", "duration_s": 5} for i in range(1, n + 1)]}


class _CancelTransport:
    def __init__(self):
        self.cancelled = threading.Event()
        self.cancel_calls = 0

    def cancel(self):
        self.cancel_calls += 1
        self.cancelled.set()


def _wait_status(client, job_url, wanted, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        job = client.get(job_url).json()
        if job["status"] in wanted:
            return job
        time.sleep(0.01)
    raise AssertionError(f"job never reached {wanted}: {job}")


def test_cancel_running_batch_stops_after_inflight_shot_keeps_finished_results(client, monkeypatch):
    transport = _CancelTransport()
    started, order = threading.Event(), []

    def fake(tr, plan):
        order.append(plan.shot_no)
        if plan.shot_no == 2:
            started.set()
            if not tr.cancelled.wait(5):
                raise TimeoutError
            raise workflow.tela.TelaCancelled("cancelled")
        return b"video"

    monkeypatch.setattr(workflow, "_client_factory", lambda: transport)
    monkeypatch.setattr(workflow.tela, "render_shot", fake)
    response = client.post(PREFIX + "/batch-render/2", json=_batch_data(3))
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert started.wait(3)
    cancelled = client.post(PREFIX + f"/batch-cancel/{job_id}")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["cancel_requested"] is True and cancelled.json()["status"] in ("running", "cancelled")
    job = _wait_status(client, PREFIX + f"/batch-status/{job_id}", {"cancelled"})
    assert transport.cancel_calls == 1
    assert order == [1, 2], "shot 3 must never start"
    assert job["completed"] == 1 and [r["shot_no"] for r in job["results"]] == [1]
    assert job["current_shot"] is None and job["error"] is None


def test_cancel_between_shots_never_starts_the_next_shot(client, monkeypatch):
    gate, order = threading.Event(), []

    def fake(tr, plan):
        order.append(plan.shot_no)
        if plan.shot_no == 1:
            gate.wait(5)
        return b"video"

    monkeypatch.setattr(workflow, "_client_factory", object)  # transport without cancel(): flag-only path
    monkeypatch.setattr(workflow.tela, "render_shot", fake)
    job_id = client.post(PREFIX + "/batch-render/2", json=_batch_data(3)).json()["job_id"]
    for _ in range(300):
        if order:
            break
        time.sleep(0.01)
    assert client.post(PREFIX + f"/batch-cancel/{job_id}").status_code == 200
    gate.set()
    job = _wait_status(client, PREFIX + f"/batch-status/{job_id}", {"cancelled", "done", "failed"})
    assert job["status"] == "cancelled" and order == [1]
    assert job["completed"] == 1


def test_cancel_queued_batch_is_immediate_and_never_renders(client, monkeypatch):
    gate, order = threading.Event(), []

    def fake(tr, plan):
        order.append((plan.shot_no, plan.body["prompt"]))
        gate.wait(5)
        return b"video"

    monkeypatch.setattr(workflow, "_client_factory", object)
    monkeypatch.setattr(workflow.tela, "render_shot", fake)
    first = client.post(PREFIX + "/batch-render/2", json=_batch_data(1)).json()["job_id"]
    for _ in range(300):
        if order:
            break
        time.sleep(0.01)
    queued_body = _batch_data(1)
    queued_body["shots"][0]["prompt"] = "queued-only"
    second = client.post(PREFIX + "/batch-render/2", json=queued_body).json()["job_id"]
    assert client.get(PREFIX + f"/batch-status/{second}").json()["status"] == "queued"
    out = client.post(PREFIX + f"/batch-cancel/{second}").json()
    assert out["status"] == "cancelled"
    gate.set()
    _wait_status(client, PREFIX + f"/batch-status/{first}", {"done"})
    time.sleep(0.1)
    assert all(p != "queued-only" for _, p in order)
    assert client.get(PREFIX + f"/batch-status/{second}").json()["status"] == "cancelled"


def test_cancel_is_idempotent_scoped_and_404_for_unknown(client, monkeypatch):
    monkeypatch.setattr(workflow, "_client_factory", object)
    monkeypatch.setattr(workflow.tela, "render_shot", lambda tr, plan: b"video")
    job_id = client.post(PREFIX + "/batch-render/2", json=_batch_data(1)).json()["job_id"]
    _wait_status(client, PREFIX + f"/batch-status/{job_id}", {"done"})
    again = client.post(PREFIX + f"/batch-cancel/{job_id}")
    assert again.status_code == 200 and again.json()["status"] == "done"
    assert client.post(PREFIX + "/batch-cancel/nope").status_code == 404
    client.app.dependency_overrides[workflow.get_current_user] = lambda: SimpleNamespace(id=8, role="user")
    assert client.post(PREFIX + f"/batch-cancel/{job_id}").status_code == 404


def test_failed_batch_reports_engine_unavailable_vs_render_failed(client, monkeypatch):
    import httpx

    monkeypatch.setattr(workflow, "_client_factory", object)

    def refuse(tr, plan):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(workflow.tela, "render_shot", refuse)
    job_id = client.post(PREFIX + "/batch-render/2", json=_batch_data(1)).json()["job_id"]
    job = _wait_status(client, PREFIX + f"/batch-status/{job_id}", {"failed"})
    assert job["error_code"] == "engine_unavailable" and job["error"] == "Shot 1 failed"

    def broken(tr, plan):
        raise workflow.tela.TelaRenderError("tela CLI render failed: rc=1")

    monkeypatch.setattr(workflow.tela, "render_shot", broken)
    job_id = client.post(PREFIX + "/batch-render/2", json=_batch_data(1)).json()["job_id"]
    job = _wait_status(client, PREFIX + f"/batch-status/{job_id}", {"failed"})
    assert job["error_code"] == "render_failed"
    assert "tela CLI" not in json.dumps(job), "no raw engine output leaks to the client"


def test_cli_transport_cancel_kills_the_child_and_blocks_new_runs(tmp_path):
    import sys
    from app.services import tela_serve_client as tela

    transport = tela.CliTransport(sys.executable, out_dir=str(tmp_path))
    result = {}

    def run():
        result["p"] = transport._run_cancellable([sys.executable, "-c", "import time; time.sleep(60)"], capture_output=True)

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.5)
    began = time.time()
    transport.cancel()
    thread.join(10)
    assert not thread.is_alive() and time.time() - began < 8
    assert result["p"].returncode != 0
    spied = []
    guarded = tela.CliTransport("x.exe", out_dir=str(tmp_path), runner=lambda cmd, **k: spied.append(cmd))
    guarded.cancel()
    with pytest.raises(tela.TelaCancelled):
        guarded.post("/v1/videos", {"prompt": "p", "frames": 24})
    assert spied == [] and list(tmp_path.glob("*.mp4")) == []


def test_cli_transport_removes_partial_output_when_cancelled_midway(tmp_path):
    from pathlib import Path
    from app.services import tela_serve_client as tela

    holder = {}

    def runner(cmd, **kwargs):
        Path(cmd[cmd.index("-o") + 1]).write_bytes(b"x" * 10)
        holder["t"].cancel()
        return SimpleNamespace(returncode=1, stderr=b"killed")

    transport = tela.CliTransport("x.exe", out_dir=str(tmp_path), runner=runner)
    holder["t"] = transport
    with pytest.raises(tela.TelaCancelled):
        transport.post("/v1/videos", {"prompt": "p", "frames": 24})
    assert list(tmp_path.glob("*.mp4")) == []
