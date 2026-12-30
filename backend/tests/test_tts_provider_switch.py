"""配音引擎切換：edge ↔ qwen3_local。未啟動 fail-closed、不偷降級；專案保存／讀取 tts_provider；/api/voices 回雙引擎。"""
from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.models import Project
from app.schemas import ProjectCreate, ProjectOut, ProjectUpdate
from app.services import storage, tts_provider as tp
from app.services.ark import ArkGateway


def _mp3_bytes(tmp_path: Path) -> bytes:
    p = tmp_path / "ref.mp3"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=1.5", "-c:a", "libmp3lame", str(p)], check=True)
    return p.read_bytes()


def _gw(monkeypatch, tmp_path) -> ArkGateway:
    monkeypatch.setattr(storage, "project_dir", lambda _pid: tmp_path)
    monkeypatch.setattr(storage, "publish_local", lambda p: f"/static/p1/{Path(p).name}")
    gw = ArkGateway()
    return gw


def _client_factory(handler, seen: list):
    real = httpx.AsyncClient

    def make(*a, **k):
        k.pop("transport", None)
        return real(*a, transport=httpx.MockTransport(lambda r: (seen.append(r), handler(r))[1]), **k)
    return make


# ---- voice 編碼 ----
def test_voice_codec_roundtrip_and_default_is_edge():
    assert tp.split_voice("") == ("edge", "")
    assert tp.split_voice("zh_female_cancan_uranus_bigtts") == ("edge", "zh_female_cancan_uranus_bigtts")
    assert tp.split_voice("qwen3_local:Vivian") == ("qwen3_local", "Vivian")
    assert tp.join_voice("edge", "x") == "x"  # 預設引擎不加前綴，向後相容
    assert tp.join_voice("qwen3_local", "Vivian") == "qwen3_local:Vivian"
    assert tp.join_voice("bogus", "x") == "x"


# ---- ark.tts 切換 ----
async def test_qwen3_local_posts_to_local_service_and_writes_shot_mp3(tmp_path, monkeypatch):
    gw = _gw(monkeypatch, tmp_path)
    audio = _mp3_bytes(tmp_path)
    seen: list = []
    with patch("app.services.ark.httpx.AsyncClient", _client_factory(lambda r: httpx.Response(200, content=audio), seen)):
        url = await gw.tts("你好世界", "qwen3_local:Vivian", project_id=1, shot_no=3)
    assert url == "/static/p1/shot_003_tts.mp3" and (tmp_path / "shot_003_tts.mp3").stat().st_size > 1000
    req = seen[0]
    assert req.url.path == "/v1/audio/speech" and req.url.port == 8190
    import json
    assert json.loads(req.content) == {"text": "你好世界", "voice": "Vivian", "language": "Chinese"}


async def test_qwen3_local_down_fails_closed_without_edge_fallback(tmp_path, monkeypatch):
    gw = _gw(monkeypatch, tmp_path)

    def boom(request):
        raise httpx.ConnectError("refused")

    with patch("app.services.ark.httpx.AsyncClient", _client_factory(boom, [])), \
         patch.object(ArkGateway, "_tts_edge", new=AsyncMock()) as edge, \
         patch.object(ArkGateway, "_tts_openai_speech", new=AsyncMock()) as cloud:
        with pytest.raises(RuntimeError, match="Qwen3-TTS"):
            await gw.tts("你好", "qwen3_local:Vivian", project_id=1, shot_no=1)
    edge.assert_not_awaited()
    cloud.assert_not_awaited()


async def test_qwen3_local_http_error_fails_closed(tmp_path, monkeypatch):
    gw = _gw(monkeypatch, tmp_path)
    with patch("app.services.ark.httpx.AsyncClient", _client_factory(lambda r: httpx.Response(500, text="oom"), [])), \
         patch.object(ArkGateway, "_tts_edge", new=AsyncMock()) as edge:
        with pytest.raises(RuntimeError, match="Qwen3-TTS"):
            await gw.tts("你好", "qwen3_local:Vivian", project_id=1, shot_no=1)
    edge.assert_not_awaited()


async def test_explicit_edge_skips_cloud_tokenfree(tmp_path, monkeypatch):
    gw = _gw(monkeypatch, tmp_path)
    audio = _mp3_bytes(tmp_path)

    async def fake_edge(self, text, dest, voice_hint=""):
        dest.write_bytes(audio)

    with patch.object(ArkGateway, "_tts_edge", new=fake_edge), \
         patch.object(ArkGateway, "_tts_openai_speech", new=AsyncMock(side_effect=AssertionError("不應打雲端"))):
        url = await gw.tts("你好", "edge:zh_female_cancan_uranus_bigtts", project_id=1, shot_no=2)
    assert url == "/static/p1/shot_002_tts.mp3"


# ---- 專案保存／讀取 ----
def _project(voice_id: str) -> Project:
    p = Project(id=1, user_id=1, template_id="t", title="x", source_text="xx", voice_id=voice_id)
    return p


def test_project_property_and_out_schema_expose_provider_and_plain_voice():
    p = _project("qwen3_local:Vivian")
    assert p.tts_provider == "qwen3_local"
    assert _project("").tts_provider == "edge"
    assert _project("zh_female_cancan_uranus_bigtts").tts_provider == "edge"
    out = ProjectOut.model_validate({**{c: getattr(p, c) for c in ("id", "title", "source_text", "voice_id")},
                                     "template_id": "t", "source_type": "theme", "status": "draft", "progress": 0, "error_msg": None,
                                     "cover_url": None, "final_video_url": None, "resolution_mode": "preview", "ref_image_url": None,
                                     "created_at": datetime.now(), "updated_at": datetime.now(), "tts_provider": p.tts_provider})
    assert out.tts_provider == "qwen3_local" and out.voice_id == "Vivian"


def test_create_and_update_schemas_accept_tts_provider_and_reject_unknown():
    assert ProjectCreate(template_id="t", title="x", source_text="xx", tts_provider="qwen3_local").tts_provider == "qwen3_local"
    assert ProjectUpdate(tts_provider="edge").tts_provider == "edge"
    with pytest.raises(Exception):
        ProjectUpdate(tts_provider="cloud")


def test_merge_provider_into_voice_id_keeps_other_half():
    assert tp.merge_voice_update("qwen3_local:Vivian", voice_id="Serena", provider=None) == "qwen3_local:Serena"
    assert tp.merge_voice_update("qwen3_local:Vivian", voice_id=None, provider="edge") == "Vivian"
    assert tp.merge_voice_update("zh_x", voice_id=None, provider="qwen3_local") == "qwen3_local:zh_x"


# ---- /api/voices ----
async def test_voices_endpoint_lists_both_providers_and_stays_a_list_by_default():
    from app.api.projects import get_voices
    legacy = await get_voices()
    assert isinstance(legacy, list) and legacy
    rich = await get_voices(with_providers=True)
    ids = [p["id"] for p in rich["providers"]]
    assert ids == ["edge", "qwen3_local"]
    labels = {p["id"]: p["label"] for p in rich["providers"]}
    assert labels["edge"] == "Edge 語音（快速免費）" and labels["qwen3_local"] == "Qwen3-TTS（本機 1.7B）"
    assert all(p["voices"] for p in rich["providers"])


def test_project_tts_voice_carries_explicit_provider_prefix():
    assert tp.project_tts_voice("qwen3_local:Serena", template_preset="") == "qwen3_local:Serena"
    assert tp.project_tts_voice("qwen3_local:", template_preset="") == "qwen3_local:Vivian"
    assert tp.project_tts_voice("", template_preset="").startswith("edge:")


# ---- 本機 Qwen3-TTS 服務腳本（假引擎，零 GPU）----
def _server_app(ready=True, fail=False):
    import importlib.util

    spec = importlib.util.spec_from_file_location("qwen3_srv", Path(__file__).resolve().parents[1] / "scripts" / "local_qwen3_tts_server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class Fake:
        def ready(self): return ready
        def loaded(self): return False
        def release_if_idle(self): pass
        def synthesize(self, text, voice, language, instruct=None):
            if fail:
                raise MemoryError("oom")
            return [0.0] * 10, 24000

    return mod, mod.create_app(Fake(), encoder=lambda w, sr, fmt: (b"AUDIO" * 300, "audio/mpeg"))


def test_server_binds_loopback_only_and_health_and_speech_contract():
    from fastapi.testclient import TestClient
    mod, app = _server_app()
    assert mod.HOST == "127.0.0.1"
    c = TestClient(app)
    h = c.get("/health").json()
    assert h["status"] == "ok" and h["model_ready"] is True and "Vivian" in h["voices"]
    assert h["voice_labels"]["Eric"] == "四川男聲"
    r = c.post("/v1/audio/speech", json={"text": "你好", "voice": "Vivian", "language": "Chinese"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("audio/") and len(r.content) > 1000
    assert c.post("/v1/audio/speech", json={"text": "你好", "voice": "NoSuch"}).status_code == 400
    assert c.post("/v1/audio/speech", json={"text": ""}).status_code == 422


def test_server_reports_503_when_model_missing_and_500_on_synthesis_failure():
    from fastapi.testclient import TestClient
    _, app = _server_app(ready=False)
    assert TestClient(app).post("/v1/audio/speech", json={"text": "你好"}).status_code == 503
    _, app = _server_app(fail=True)
    assert TestClient(app).post("/v1/audio/speech", json={"text": "你好"}).status_code == 500
