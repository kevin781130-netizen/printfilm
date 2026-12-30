"""W4201 返修：真實導演台單鏡對嘴端點 POST /lipsync-shot（owner＋confirm_gpu＋可注入 runner＋503 誠實降級）。零 GPU。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import director_absorb as absorb
from app.api import director_workflow as workflow
from app.services import director_state as state
from app.services.private_media import GuardedStaticFiles

URL = "/api/director-workflow/lipsync-shot/2"


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = FastAPI()
    monkeypatch.setattr(absorb, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(workflow, "STATIC_ROOT", tmp_path)
    app.include_router(absorb.router, prefix="/api")
    app.mount("/static", GuardedStaticFiles(directory=tmp_path))

    class DB:
        async def get(self, model, pid):
            return SimpleNamespace(id=pid, user_id=7) if pid == 2 else None

    app.dependency_overrides[workflow.get_db] = DB
    app.dependency_overrides[workflow.get_current_user] = lambda: SimpleNamespace(id=7, role="user")
    return TestClient(app)


def _make_shot(tmp_path, shot_no=1, with_audio=False):
    folder = state.project_dir(tmp_path, 2)
    folder.mkdir(parents=True, exist_ok=True)
    video = state.shot_path(tmp_path, 2, shot_no)
    video.write_bytes(b"\x00fake-mp4" * 32)
    if with_audio:
        audio_dir = folder / "audio"
        audio_dir.mkdir(parents=True, exist_ok=True)
        (audio_dir / f"shot_{shot_no:03d}_role1.wav").write_bytes(b"RIFFxxxxWAVEfmt ")
    return video


def test_lipsync_shot_requires_confirm_gpu(client, tmp_path):
    _make_shot(tmp_path)
    r = client.post(URL, json={"shot_no": 1, "confirm_gpu": False})
    assert r.status_code == 400
    assert "confirm_gpu" in r.text


def test_lipsync_shot_without_runner_returns_503_chinese(client, tmp_path):
    _make_shot(tmp_path, with_audio=True)
    r = client.post(URL, json={"shot_no": 1, "confirm_gpu": True})
    assert r.status_code == 503
    assert "對嘴精修" in r.text and "runner" in r.text


def test_lipsync_shot_missing_video_returns_409(client, tmp_path):
    r = client.post(URL, json={"shot_no": 9, "confirm_gpu": True})
    assert r.status_code == 409
    assert "成片" in r.text


def test_lipsync_shot_without_dialogue_audio_returns_400(client, tmp_path):
    """W4205：該鏡沒有任何台詞 wav（audio/shot_NNN_role*.wav 為空）→ 直接回 400 中文提示。"""
    _make_shot(tmp_path)  # 有成片但無音訊
    r = client.post(URL, json={"shot_no": 1, "confirm_gpu": True})
    assert r.status_code == 400
    assert "台詞" in r.text


def test_lipsync_shot_with_runner_writes_back_and_returns_url(client, tmp_path, monkeypatch):
    video = _make_shot(tmp_path, with_audio=True)
    calls = []
    seen = {}

    def runner(v, audios):
        seen["existed"] = v.is_file()
        seen["is_official"] = v == video
        calls.append((v, list(audios)))
        v.write_bytes(b"\x00refined-mp4" * 32)  # 寫回交付的副本
        return v

    monkeypatch.setattr(absorb, "_LIPSYNC_RUNNER", runner)
    r = client.post(URL, json={"shot_no": 1, "confirm_gpu": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["shot_no"] == 1 and body["audio_count"] == 1
    assert body["url"].endswith("/shot_001.mp4")
    assert len(calls) == 1 and len(calls[0][1]) == 1
    # W4209：runner 收到的是臨時目錄中已存在的隔離副本，不是正式成片本身。
    assert seen["existed"] and not seen["is_official"]
    assert calls[0][0] != video
    assert video.read_bytes().startswith(b"\x00refined-mp4")


def test_lipsync_shot_runner_truncates_output_keeps_original(client, tmp_path, monkeypatch):
    """W4209：runner 把輸出截成 0 bytes → 502，原正式成片完全完好（隔離副本受 protects）。"""
    video = _make_shot(tmp_path, with_audio=True)
    before = video.read_bytes()

    def runner(v, audios):
        out = v.with_name("truncated.mp4")
        out.write_bytes(b"")  # 截空輸出
        return out

    monkeypatch.setattr(absorb, "_LIPSYNC_RUNNER", runner)
    r = client.post(URL, json={"shot_no": 1, "confirm_gpu": True})
    assert r.status_code == 502
    assert "對嘴精修" in r.text
    assert video.read_bytes() == before, "original finished video untouched"


def test_lipsync_shot_runner_failure_returns_502(client, tmp_path, monkeypatch):
    video = _make_shot(tmp_path, with_audio=True)
    before = video.read_bytes()

    def runner(v, audios):
        raise RuntimeError("boom")

    monkeypatch.setattr(absorb, "_LIPSYNC_RUNNER", runner)
    r = client.post(URL, json={"shot_no": 1, "confirm_gpu": True})
    assert r.status_code == 502
    assert "對嘴精修" in r.text
    assert video.read_bytes() == before, "original finished video untouched on runner failure"


def test_lipsync_shot_runner_missing_output_returns_502_keeps_old_video(client, tmp_path, monkeypatch):
    """W4205：runner 回傳的檔案不存在 → 502 fail-closed，舊成片完全不被覆寫。"""
    video = _make_shot(tmp_path, with_audio=True)
    old = video.read_bytes()

    def runner(v, audios):
        return v.with_name("does-not-exist.mp4")

    monkeypatch.setattr(absorb, "_LIPSYNC_RUNNER", runner)
    r = client.post(URL, json={"shot_no": 1, "confirm_gpu": True})
    assert r.status_code == 502
    assert "對嘴精修" in r.text
    assert video.read_bytes() == old


def test_lipsync_shot_runner_empty_output_returns_502_keeps_old_video(client, tmp_path, monkeypatch):
    """W4205：runner 回傳空檔 → 502 fail-closed，舊成片完全不被覆寫。"""
    video = _make_shot(tmp_path, with_audio=True)
    old = video.read_bytes()

    def runner(v, audios):
        out = v.with_name("empty-out.mp4")
        out.write_bytes(b"")
        return out

    monkeypatch.setattr(absorb, "_LIPSYNC_RUNNER", runner)
    r = client.post(URL, json={"shot_no": 1, "confirm_gpu": True})
    assert r.status_code == 502
    assert video.read_bytes() == old


def test_lipsync_shot_runner_separate_file_published_atomically(client, tmp_path, monkeypatch):
    """W4205：runner 寫到另一檔案 → 驗證非空後原子覆寫成片，且不留暫存殘檔。"""
    video = _make_shot(tmp_path, with_audio=True)

    def runner(v, audios):
        out = v.with_name("refined-elsewhere.mp4")
        out.write_bytes(b"\x00atomic-refined" * 64)
        return out

    monkeypatch.setattr(absorb, "_LIPSYNC_RUNNER", runner)
    r = client.post(URL, json={"shot_no": 1, "confirm_gpu": True})
    assert r.status_code == 200, r.text
    assert video.read_bytes().startswith(b"\x00atomic-refined")
    folder = state.project_dir(tmp_path, 2)
    assert not list(folder.rglob("*.lipsync.tmp")), "暫存殘檔應已清理"
