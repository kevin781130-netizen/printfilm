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


def test_status_includes_character_refs(tmp_path):
    """W4140：status 回傳三視圖／參考圖（關鍵字優先；無關鍵字退回全部圖片；非圖片不收）。"""
    d = tmp_path / "generated" / "director" / "p2"
    d.mkdir(parents=True)
    (d / "turnaround_front.png").write_bytes(b"x")
    (d / "character_head.jpg").write_bytes(b"x")
    (d / "random_frame.webp").write_bytes(b"x")
    s = state.status(tmp_path, 2)
    refs = s["character_refs"]
    assert {r["label"] for r in refs} == {"turnaround_front", "character_head"}
    assert {r["url"] for r in refs} == {"/static/generated/director/p2/turnaround_front.png",
                                        "/static/generated/director/p2/character_head.jpg"}
    d5 = tmp_path / "generated" / "director" / "p5"
    d5.mkdir(parents=True)
    (d5 / "frame1.png").write_bytes(b"x")
    (d5 / "frame2.jpeg").write_bytes(b"x")
    assert [r["label"] for r in state.status(tmp_path, 5)["character_refs"]] == ["frame1", "frame2"]
    d6 = tmp_path / "generated" / "director" / "p6"
    d6.mkdir(parents=True)
    (d6 / "notes.txt").write_bytes(b"x")
    assert state.status(tmp_path, 6)["character_refs"] == []


def test_assemble_api_validates_audio_mode_and_voiceover(tmp_path, monkeypatch):
    """W4140：audio_mode 只收四種（非法 422）；voiceover_url 缺檔 400。"""
    db = FakeDB(projects={2: GENERAL_PROJECT})
    make_legacy_project(tmp_path)
    c = make_client(tmp_path, monkeypatch, db)
    base = {"project_id": 2, "mode": "short_drama", "expected_shots": [1, 2]}
    assert c.post("/api/director-workflow/assemble", json={**base, "audio_mode": "karaoke"}).status_code == 422
    assert c.post("/api/director-workflow/assemble", json={**base, "audio_mode": "mute",
                                                           "voiceover_url": "/static/nope.wav"}).status_code == 400


# ---- W4150：集數成片清單 ----
def test_status_episodes(tmp_path):
    d = tmp_path / "generated" / "director" / "p2"
    d.mkdir(parents=True)
    (d / "assembled.mp4").write_bytes(b"x")
    (d / "episode_002.mp4").write_bytes(b"x")
    (d / "episode_010.mp4").write_bytes(b"x")
    assert state.status(tmp_path, 2)["episodes"] == [
        {"episode_no": 1, "label": "第一集", "url": "/static/generated/director/p2/assembled.mp4"},
        {"episode_no": 2, "label": "第二集", "url": "/static/generated/director/p2/episode_002.mp4"},
        {"episode_no": 10, "label": "第十集", "url": "/static/generated/director/p2/episode_010.mp4"},
    ]
    # 無成片 → []
    assert state.status(tmp_path, 3)["episodes"] == []
    # 無 assembled.mp4 時 episode_001 即第一集
    d4 = tmp_path / "generated" / "director" / "p4"
    d4.mkdir(parents=True)
    (d4 / "episode_001.mp4").write_bytes(b"x")
    (d4 / "episode_002.mp4").write_bytes(b"x")
    eps = state.status(tmp_path, 4)["episodes"]
    assert [e["episode_no"] for e in eps] == [1, 2] and eps[0]["label"] == "第一集"


# ---- W4150：本機素材上傳端點 ----
def test_upload_endpoint_whitelist_kinds_and_storage(tmp_path, monkeypatch):
    db = FakeDB(projects={2: GENERAL_PROJECT})
    c = make_client(tmp_path, monkeypatch, db)
    r = c.post("/api/director-workflow/upload/2", files={"file": ("my photo.PNG", b"\x89PNGdata", "image/png")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "image" and d["name"] == "my photo.PNG"
    assert d["url"].startswith("/static/generated/director/p2/uploads/")
    up = tmp_path / "generated" / "director" / "p2" / "uploads"
    stored = list(up.iterdir())
    assert len(stored) == 1 and stored[0].name.endswith("_my_photo.PNG")  # 安全清理：空格→底線
    assert c.post("/api/director-workflow/upload/2", files={"file": ("a.mp3", b"x", "audio/mpeg")}).json()["kind"] == "audio"
    assert c.post("/api/director-workflow/upload/2", files={"file": ("a.webm", b"x", "video/webm")}).json()["kind"] == "video"


def test_upload_endpoint_rejects_bad_ext_empty_and_oversize(tmp_path, monkeypatch):
    db = FakeDB(projects={2: GENERAL_PROJECT})
    c = make_client(tmp_path, monkeypatch, db)
    assert c.post("/api/director-workflow/upload/2", files={"file": ("x.exe", b"x", "application/octet-stream")}).status_code == 400
    assert c.post("/api/director-workflow/upload/2", files={"file": ("x.png", b"", "image/png")}).status_code == 400
    monkeypatch.setattr(dw, "MAX_UPLOAD_BYTES", 10)
    assert c.post("/api/director-workflow/upload/2", files={"file": ("x.png", b"y" * 20, "image/png")}).status_code == 413


def test_upload_endpoint_requires_project_access(tmp_path, monkeypatch):
    c = make_client(tmp_path, monkeypatch, FakeDB(projects={}))
    assert c.post("/api/director-workflow/upload/2", files={"file": ("x.png", b"x", "image/png")}).status_code == 404


# ---- W4156：台詞語音生成存檔 ----
def test_dialogue_audio_saves_and_returns_url(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_QWEN3_TTS_BASE_URL", raising=False)
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    captured = {}

    def fake_post(base, payload):
        captured.update(payload=payload)
        return b"RIFF" + b"w" * 2048

    monkeypatch.setattr(dw, "_TTS_POST", fake_post)
    c = make_client(tmp_path, monkeypatch, FakeDB(projects={2: GENERAL_PROJECT}))
    r = c.post("/api/director-workflow/dialogue-audio/2",
               json={"shot_no": 3, "role_slot": 2, "text": "你好", "voice": "知性女聲"})
    assert r.status_code == 200, r.text
    assert r.json() == {"url": "/static/generated/director/p2/audio/shot_003_role2.wav",
                        "role_slot": 2, "name": "角色2台詞.wav"}
    assert captured["payload"]["voice"] == "Vivian"  # 音色映射複用
    assert captured["payload"]["input"] == "你好" and captured["payload"]["response_format"] == "wav"
    saved = tmp_path / "generated" / "director" / "p2" / "audio" / "shot_003_role2.wav"
    assert saved.is_file() and saved.read_bytes() == b"RIFF" + b"w" * 2048
    # 同鏡同槽重傳原子覆寫
    assert c.post("/api/director-workflow/dialogue-audio/2",
                  json={"shot_no": 3, "role_slot": 2, "text": "再試"}).status_code == 200


def test_dialogue_audio_validation_and_fail_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCAL_QWEN3_TTS_BASE_URL", raising=False)
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    c = make_client(tmp_path, monkeypatch, FakeDB(projects={2: GENERAL_PROJECT}))
    base = {"shot_no": 1, "role_slot": 1, "text": "hi"}
    url = "/api/director-workflow/dialogue-audio/2"
    assert c.post(url, json={**base, "role_slot": 4}).status_code == 422
    assert c.post(url, json={**base, "role_slot": 0}).status_code == 422
    assert c.post(url, json={**base, "shot_no": 0}).status_code == 422
    assert c.post(url, json={**base, "text": ""}).status_code == 422
    assert c.post(url, json={**base, "evil": 1}).status_code == 422

    def boom(b, payload):
        raise ConnectionError("refused")

    monkeypatch.setattr(dw, "_TTS_POST", boom)
    r = c.post(url, json=base)
    assert r.status_code == 502 and "Traceback" not in r.text  # fail-closed
    # 非本機上游 → 503
    monkeypatch.setenv("LOCAL_QWEN3_TTS_BASE_URL", "http://evil.example.com:8190")
    assert c.post(url, json=base).status_code == 503
    # authz
    c2 = make_client(tmp_path, monkeypatch, FakeDB(projects={}))
    assert c2.post(url, json=base).status_code == 404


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


def test_dialogue_audio_emotion_sends_instruct(tmp_path, monkeypatch):
    """W4162：dialogue-audio 的 emotion 映射成 instruct 進 8190 payload。"""
    monkeypatch.delenv("LOCAL_QWEN3_TTS_BASE_URL", raising=False)
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    captured = {}

    def fake_post(base, payload):
        captured.update(payload=payload)
        return b"RIFF" + b"w" * 2048

    monkeypatch.setattr(dw, "_TTS_POST", fake_post)
    c = make_client(tmp_path, monkeypatch, FakeDB(projects={2: GENERAL_PROJECT}))
    r = c.post("/api/director-workflow/dialogue-audio/2",
               json={"shot_no": 1, "role_slot": 1, "text": "hi", "emotion": "生氣"})
    assert r.status_code == 200, r.text
    assert captured["payload"]["instruct"] == dw._EMOTION_INSTRUCT["生氣"]
    # 未帶 emotion → 預設平靜
    c.post("/api/director-workflow/dialogue-audio/2", json={"shot_no": 1, "role_slot": 1, "text": "hi"})
    assert captured["payload"]["instruct"] == dw._EMOTION_INSTRUCT["平靜"]

@pytest.mark.parametrize("retry", ["short", "empty", "invalid"])
def test_short_dialogue_retries_oversized_wav_once(tmp_path, monkeypatch, retry):
    import io
    import wave

    def wav(samples):
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as stream:
            stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            stream.writeframes(b"\x00\x00" * samples)
        return buffer.getvalue()

    long, short = wav(297500), wav(12000)
    responses = {"short": short, "empty": b"", "invalid": b"not a WAV"}
    calls = iter([long, responses[retry]])
    monkeypatch.setattr(dw, "_TTS_POST", lambda *_: next(calls))
    c = make_client(tmp_path, monkeypatch, FakeDB(projects={2: GENERAL_PROJECT}))
    response = c.post("/api/director-workflow/dialogue-audio/2",
                      json={"shot_no": 1, "role_slot": 1, "text": "Hi"})
    assert response.status_code == 200
    saved = tmp_path / "generated" / "director" / "p2" / "audio" / "shot_001_role1.wav"
    assert saved.read_bytes() == (short if retry == "short" else long)
    assert next(calls, None) is None


def test_generate_script_preserves_skill_prompt(tmp_path, monkeypatch):
    import json

    def reply(_url, payload):
        system = payload["messages"][0]["content"]
        assert "skill_prompt" in system and "ACTIVE TEST RULE" in system and "scene_slot" in system
        data = {"shots": [{"narration": "first", "skill_prompt": " formal prompt ", "scene_slot": 3}, {"narration": "second", "scene_slot": True}]}
        return json.dumps({"choices": [{"message": {"content": json.dumps(data)}}]}).encode()

    monkeypatch.setattr(dw.director_skill, "get_active_skill",
                        lambda: {"active_name": "test", "content": "ACTIVE TEST RULE"})
    monkeypatch.setattr(dw, "_TEXT_POST", reply)
    response = make_client(tmp_path, monkeypatch, FakeDB()).post(
        "/api/director-workflow/generate-script", json={"mode": "short_drama", "idea": "Test"},
    )
    assert response.status_code == 200, response.text
    assert [shot["skill_prompt"] for shot in response.json()["shots"]] == ["formal prompt", ""]
    assert [shot["scene_slot"] for shot in response.json()["shots"]] == [3, None]


@pytest.mark.parametrize("ref_url", [None, "", "/static/uploads/identity%20reference.png"])
def test_generate_character_requires_access_confirmation_and_two_renders(tmp_path, monkeypatch, ref_url):
    from PIL import Image

    calls = []

    def runner(cmd):
        calls.append(cmd)
        path = Path(cmd[cmd.index("-o") + 1])
        size = tuple(map(int, cmd[cmd.index("--size") + 1].split("x")))
        assert cmd[cmd.index("--frames") + 1] == "1"
        assert cmd[cmd.index("--steps") + 1] == "24"
        assert "subtitles, captions" in cmd[cmd.index("--prompt-neg") + 1]
        Image.new("RGB", size).save(path)

    monkeypatch.setattr(dw.tela, "_run_character_cli", runner, raising=False)
    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    url = "/api/director-workflow/generate-character/2"
    body = {"role_slot": 3, "name": "Ada", "description": "Dark hair"}
    reference = tmp_path / "uploads" / "identity reference.png"
    reference.parent.mkdir()
    Image.new("RGB", (16, 16)).save(reference)
    if ref_url is not None:
        body["ref_image_url"] = ref_url
    assert client.post(url, json=body).status_code == 400
    assert client.post(url, json={**body, "extra": 1, "confirm_gpu": True}).status_code == 422
    assert client.post(url.replace("/2", "/99"), json={**body, "confirm_gpu": True}).status_code == 404
    assert not calls
    response = client.post(url, json={**body, "confirm_gpu": True})
    assert response.status_code == 200, response.text
    assert len(calls) == 2
    assert calls[0][calls[0].index("--size") + 1] == "2304x1536"
    assert calls[1][calls[1].index("--size") + 1] == "1024x1024"
    expected_refs = [str(reference)] if ref_url else []
    sheet = calls[0][calls[0].index("-o") + 1]
    for command, expected in zip(calls, (expected_refs, [*expected_refs, sheet]), strict=True):
        assert [command[i + 1] for i, arg in enumerate(command) if arg == "--ref"] == expected
    if ref_url:
        prompt = calls[0][calls[0].index("--prompt") + 1]
        assert "facial features" in prompt and "reference image" in prompt
    prefix = "/static/generated/director/p2"
    assert response.json() == {
        "mode": "i2i" if ref_url else "t2i",
        "role_slot": 3, "name": "Ada", "head_url": f"{prefix}/role3_head.png",
        "sheet_url": f"{prefix}/role3_sheet.png",
    }
    for key in ("head_url", "sheet_url"):
        assert (tmp_path / response.json()[key].removeprefix("/static/")).is_file()


@pytest.mark.parametrize("ref_url", ["https://example.com/x.png", "/static/missing.png",
                                      "/static/%252e%252e/escape.png", "/static/%00.png"])
def test_generate_character_rejects_invalid_reference(tmp_path, monkeypatch, ref_url):
    calls = []
    monkeypatch.setattr(dw.tela, "_run_character_cli", calls.append)
    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    response = client.post("/api/director-workflow/generate-character/2", json={
        "role_slot": 1, "name": "Ada", "description": "Dark hair",
        "confirm_gpu": True, "ref_image_url": ref_url,
    })
    assert response.status_code == 400
    assert not calls


@pytest.mark.parametrize("angle,ref", [("main", None), ("reverse", "/static/source.png")])
def test_generate_scene_stores_validated_image_and_reports_status(tmp_path, monkeypatch, angle, ref):
    from PIL import Image

    source = tmp_path / "source.png"
    Image.new("RGB", (16, 16)).save(source)
    calls = []

    def runner(cmd):
        calls.append(cmd)
        assert cmd[cmd.index("--size") + 1] == "1536x1024"
        assert cmd[cmd.index("--frames") + 1] == "1"
        assert cmd[cmd.index("--steps") + 1] == "24"
        prompt = cmd[cmd.index("--prompt") + 1].lower()
        assert all(word in prompt for word in ("empty scene", "no people", "no humans", "lighting", "blue hour"))
        negative = cmd[cmd.index("--prompt-neg") + 1]
        assert set("person people human crowd subtitles captions text watermark".split()) <= {
            token.strip() for token in negative.split(",")
        }
        refs = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--ref"]
        assert refs == ([str(source)] if ref else [])
        output = Path(cmd[cmd.index("-o") + 1])
        assert output.parent != state.project_dir(tmp_path, 2)
        Image.new("RGB", (1536, 1024)).save(output)

    monkeypatch.setattr(dw.tela, "_run_character_cli", runner)
    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    url = "/api/director-workflow/generate-scene/2"
    body = {"scene_slot": 2, "name": "Station", "description": "An old train platform",
            "lighting": "blue hour", "angle": angle, "ref_image_url": ref}
    assert client.post(url, json=body).status_code == 400
    body["confirm_gpu"] = True
    assert client.post(url.replace("/2", "/99"), json=body).status_code == 404
    assert client.post(url, json={**body, "ref_image_url": "/static/missing.png"}).status_code == 400
    assert not calls
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    expected = f"/static/generated/director/p2/scene2_{angle}.png"
    assert response.json() == {"scene_slot": 2, "name": "Station", "lighting": "blue hour",
                               "angle": angle, "mode": "i2i" if ref else "t2i", "url": expected}
    assert len(calls) == 1
    folder = state.project_dir(tmp_path, 2)
    (folder / "scene4_main.png").write_bytes(b"unused")
    (folder / "scene1_other.png").write_bytes(b"unused")
    (folder / "scene3_main.png").mkdir()
    assert state.status(tmp_path, 2)["scene_refs"] == [{"scene_slot": 2, "angle": angle, "url": expected}]

def test_workspace_round_trips_and_rejects_oversize_without_replacing(tmp_path, monkeypatch):
    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    url = "/api/director-workflow/workspace/2"
    assert client.get(url).json() == {"workspace": None}
    data = {"scenes": [{"name": "場景"}], "shots": [1, 2], "volume": 0.25}
    assert client.put(url, json={"workspace": data}).json() == {"ok": True, "workspace": data}
    assert client.get(url).json() == {"workspace": data}
    assert client.put(url, json={"workspace": {"text": "場" * 180000}}).status_code == 413
    assert client.put(url, json={"workspace": [], "extra": True}).status_code == 422
    assert client.get(url).json() == {"workspace": data}
    assert client.get(url.replace("/2", "/99")).status_code == 404
    assert client.put(url.replace("/2", "/99"), json={"workspace": data}).status_code == 404
    assert state.workspace_path(tmp_path, 2).is_file()


@pytest.mark.parametrize("endpoint", ["tts-preview", "dialogue-audio/2"])
@pytest.mark.parametrize("engine", ["edge-tts", "edge-fallback", "edge-429", "indextts2", "index-unconfigured"])
def test_director_tts_engine_switches_transport(tmp_path, monkeypatch, endpoint, engine):
    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    calls = []

    def local(base, payload):
        calls.append((base, payload["model"], payload["instruct"], payload["voice"]))
        return b"local-wav"

    def edge(text, voice, emotion):
        calls.append((text, voice, emotion))
        if engine == "edge-fallback":
            raise ConnectionError("network offline")
        if engine == "edge-429":
            from aiohttp import ClientResponseError

            raise ClientResponseError(None, (), status=429)
        return b"edge-wav"

    monkeypatch.setattr(dw, "_TTS_POST", local)
    monkeypatch.setattr(dw, "_EDGE_TTS_SYNTH", edge, raising=False)
    monkeypatch.delenv("LOCAL_INDEXTTS2_BASE_URL", raising=False)
    if engine == "indextts2":
        monkeypatch.setenv("LOCAL_INDEXTTS2_BASE_URL", "http://127.0.0.1:8191/")
    requested = {"edge-fallback": "edge-tts", "edge-429": "edge-tts", "index-unconfigured": "indextts2"}.get(engine, engine)
    voice = {"edge-fallback": "zh-TW-HsiaoChenNeural", "edge-429": "zh-CN-YunxiNeural"}.get(engine, "Vivian")
    body = {"text": "Hello", "voice": voice, "emotion": "happy", "tts_engine": requested}
    if endpoint.startswith("dialogue"):
        body.update(shot_no=1, role_slot=1)
    response = client.post(f"/api/director-workflow/{endpoint}", json=body)
    if engine == "index-unconfigured":
        assert response.status_code == 503
        assert response.json()["detail"] == "尚未設定本機 IndexTTS-2 服務"
        assert not calls
        return
    assert response.status_code == 200, response.text
    if engine.startswith("edge"):
        assert calls[0] == ("Hello", voice, "happy")
    if engine in ("edge-fallback", "edge-429"):
        assert calls[1][:2] == (dw.TTS_DEFAULT_BASE, "qwen3-tts")
        assert calls[1][3] == ("Vivian" if engine == "edge-fallback" else "Dylan")
    if engine == "indextts2":
        assert calls[0][:2] == ("http://127.0.0.1:8191", "indextts2")
    if endpoint == "tts-preview":
        audio = response.content
    else:
        audio = (tmp_path / response.json()["url"].removeprefix("/static/")).read_bytes()
    assert audio == (b"edge-wav" if engine == "edge-tts" else b"local-wav")


@pytest.mark.parametrize("engine,expected", [
    ("qwen3-tts", ["Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric", "Ryan", "Aiden"]),
    ("edge-tts", ["zh-CN-XiaoxiaoNeural", "zh-CN-XiaoyiNeural", "zh-TW-HsiaoChenNeural",
                  "zh-CN-YunxiNeural", "zh-CN-YunjianNeural", "zh-CN-YunyangNeural", "zh-TW-YunJheNeural"]),
    ("indextts2", ["female_warm", "female_bright", "male_calm", "male_young"]),
])
def test_voice_catalog_entries_reach_preview_and_dialogue_without_remapping(
    tmp_path, monkeypatch, engine, expected,
):
    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    prefix = "/api/director-workflow"
    monkeypatch.setenv("LOCAL_INDEXTTS2_BASE_URL", "http://127.0.0.1:8191")
    monkeypatch.setenv("LOCAL_QWEN3_TTS_BASE_URL", "http://127.0.0.1:8190")
    captured = []
    monkeypatch.setattr(dw, "_EDGE_TTS_SYNTH", lambda text, voice, emotion: captured.append(voice) or b"edge")
    monkeypatch.setattr(dw, "_TTS_POST", lambda base, data: captured.append(data["voice"]) or b"local")
    response = client.get(prefix + "/tts-voices", params={"engine": engine})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["engine"] == engine
    assert [voice["id"] for voice in data["voices"]] == expected
    assert len({voice["label"] for voice in data["voices"]}) == len(expected)
    for voice in expected:
        body = {"text": "voice test", "voice": voice, "tts_engine": engine}
        assert client.post(prefix + "/tts-preview", json=body).status_code == 200
        assert client.post(prefix + "/dialogue-audio/2", json={**body, "shot_no": 1, "role_slot": 1}).status_code == 200
    assert captured == [voice for voice in expected for _ in range(2)]


def test_voice_catalog_default_and_unknown_engine(tmp_path, monkeypatch):
    client = make_client(tmp_path, monkeypatch, FakeDB())
    url = "/api/director-workflow/tts-voices"
    assert client.get(url).json() == client.get(url, params={"engine": "qwen3-tts"}).json()
    assert client.get(url).json()["engine"] == "qwen3-tts"
    unknown = client.get(url, params={"engine": "sapi"})
    assert unknown.status_code == 400
    assert unknown.json()["detail"] == "Unsupported TTS engine"


def test_edge_synthesis_legacy_and_native_ids_reach_communicate(monkeypatch):
    import sys

    speakers = []

    class Communicate:
        def __init__(self, text, voice, **kwargs):
            speakers.append(voice)

        async def save(self, path):
            Path(path).write_bytes(b"mp3")

    monkeypatch.setitem(sys.modules, "edge_tts", SimpleNamespace(Communicate=Communicate))
    monkeypatch.setattr(dw.shutil, "which", lambda name: "ffmpeg")
    monkeypatch.setattr(dw.subprocess, "run", lambda cmd, **kwargs: Path(cmd[-1]).write_bytes(b"wav"))
    legacy_and_native = [
        ("知性女聲", "zh-CN-XiaoyiNeural"),
        ("溫柔女聲", "zh-CN-XiaoxiaoNeural"),
        ("沉穩男聲", "zh-CN-YunjianNeural"),
        ("北京男聲", "zh-CN-YunxiNeural"),
        ("四川男聲", "zh-CN-YunyangNeural"),
        ("zh-TW-HsiaoChenNeural", "zh-TW-HsiaoChenNeural"),
        ("zh-CN-YunjianNeural", "zh-CN-YunjianNeural"),
    ]
    for voice, _ in legacy_and_native:
        assert dw._edge_tts_synth("test", voice, "") == b"wav"
    assert speakers == [expected for _, expected in legacy_and_native]


def test_tts_voices_available_probe(tmp_path, monkeypatch):
    """W4285：tts-voices 誠實回報本機 TTS 端點是否已啟動——靜態目錄不再假裝可用。"""
    import socket

    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    url = "/api/director-workflow/tts-voices"
    # 封閉埠 → available False（8190 未跑的正解）
    monkeypatch.setenv("LOCAL_QWEN3_TTS_BASE_URL", "http://127.0.0.1:1")
    assert client.get(url).json()["available"] is False
    # 開放埠 → True
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        monkeypatch.setenv("LOCAL_QWEN3_TTS_BASE_URL", f"http://127.0.0.1:{srv.getsockname()[1]}")
        assert client.get(url).json()["available"] is True
    finally:
        srv.close()
    # edge-tts 為雲端服務，免本機探測 → True
    assert client.get(url, params={"engine": "edge-tts"}).json()["available"] is True
    # indextts2 未設定本機服務 → False
    monkeypatch.delenv("LOCAL_INDEXTTS2_BASE_URL", raising=False)
    assert client.get(url, params={"engine": "indextts2"}).json()["available"] is False

def test_project_loras_round_trip_and_explicit_clear(tmp_path, monkeypatch):
    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    url = "/api/director-workflow/lora-settings/2"
    assert client.get(url).json() == {"settings": None}
    prefs = {"imageLoras": [], "videoLoras": [{"name": "motion.safetensors", "weight": 0.75}]}
    assert client.put(url, json=prefs).status_code == 200
    assert client.get(url).json() == {"settings": prefs}
    assert client.get(url[:-1] + "9").status_code == 404
    assert client.put(url[:-1] + "9", json=prefs).status_code == 404
    empty = {"imageLoras": [], "videoLoras": []}
    assert client.put(url, json=empty).status_code == 200
    assert client.get(url).json() == {"settings": empty}

def test_model_settings_module_write_keeps_other_modules_and_rejects_credentials(tmp_path, monkeypatch):
    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    url = "/api/director-workflow/lora-settings/2"
    old = {"imageLoras": [{"name": "still.safetensors", "weight": 0.5}], "videoLoras": []}
    assert client.put(url, json=old).status_code == 200
    video = {"videoLoras": [], "aspectRatio": "16:9", "resolution": "720p"}
    assert client.put(url, json=video).status_code == 200
    assert client.put(url, json={"textModel": "local-text"}).status_code == 200
    assert client.put(url, json={"api_key": "fixture"}).status_code == 422
    assert client.put(url, json={"resolution": "invalid"}).status_code == 422
    assert client.get(url).json() == {"settings": {**old, **video, "textModel": "local-text"}}


def test_qwen_legacy_labels_do_not_collapse_to_same_voice():
    from fastapi import HTTPException

    assert dw._resolve_tts_voice("male_young") == "Uncle_Fu"
    assert dw._resolve_tts_voice("female_warm") == "Vivian"
    with pytest.raises(HTTPException) as error:
        dw._resolve_tts_voice("unknown-voice")
    assert error.value.status_code == 400

def test_saved_dialogue_receipt_rejects_changed_script(tmp_path):
    import hashlib
    import json
    from fastapi import HTTPException

    root = state.project_dir(tmp_path, 2)
    audio = root / "audio"
    audio.mkdir(parents=True)
    wav = audio / "shot_001_role1.wav"
    wav.write_bytes(b"mock")
    state.save_workspace(tmp_path, 2, {"shots": [{"id": "a", "shot_no": 1}],
        "dialogues": {"a": [{"roleSlot": 1, "text": "new line"}]}})
    dw._verify_dialogue_receipts(tmp_path, 2, [1])
    receipt = audio / (wav.name + ".receipt.json")
    data = {"input_sha256": hashlib.sha256(b"old line").hexdigest(),
            "wav_sha256": hashlib.sha256(b"mock").hexdigest()}
    receipt.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(HTTPException) as error:
        dw._verify_dialogue_receipts(tmp_path, 2, [1])
    assert error.value.status_code == 409
    data["input_sha256"] = hashlib.sha256(b"new line").hexdigest()
    receipt.write_text(json.dumps(data), encoding="utf8")
    dw._verify_dialogue_receipts(tmp_path, 2, [1])

@pytest.mark.parametrize("mismatch", ["text", "wav"])
def test_assemble_rejects_mismatched_dialogue_receipt(tmp_path, monkeypatch, mismatch):
    import hashlib
    import json

    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    root = state.project_dir(tmp_path, 2)
    audio = root / "audio"
    audio.mkdir(parents=True)
    (root / "shot_001.mp4").write_bytes(b"clip")
    wav = audio / "shot_001_role1.wav"
    wav.write_bytes(b"audio")
    state.save_workspace(tmp_path, 2, {"shots": [{"id": "a", "shot_no": 1}],
        "dialogues": {"a": [{"roleSlot": 1, "text": "current"}]}})
    digest = lambda data: hashlib.sha256(data).hexdigest()
    (audio / (wav.name + ".receipt.json")).write_text(json.dumps({
        "input_sha256": digest(b"old" if mismatch == "text" else b"current"),
        "wav_sha256": digest(b"old audio" if mismatch == "wav" else b"audio"),
    }), encoding="utf8")
    monkeypatch.setattr(dw.asm, "assemble", lambda *a, **kw: pytest.fail("Unexpected assembly"))
    response = client.post("/api/director-workflow/assemble", json={
        "project_id": 2, "mode": "short_drama", "expected_shots": [1], "audio_mode": "original",
    })
    assert response.status_code == 409
    assert "dialogue audio does not match" in response.json()["detail"]


def test_dialogue_audio_rejects_unknown_qwen_voice_before_synthesis(tmp_path, monkeypatch):
    client = make_client(tmp_path, monkeypatch, FakeDB({2: GENERAL_PROJECT}))
    monkeypatch.setattr(dw, "_TTS_POST", lambda *a: pytest.fail("Unexpected synthesis"))
    response = client.post("/api/director-workflow/dialogue-audio/2", json={
        "shot_no": 1, "role_slot": 1, "text": "Example", "voice": "unknown-voice", "tts_engine": "qwen3-tts",
    })
    assert response.status_code == 400
    assert response.json()["detail"] == "Unsupported Qwen3-TTS voice"
