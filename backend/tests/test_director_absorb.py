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
