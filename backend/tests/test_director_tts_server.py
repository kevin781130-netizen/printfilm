"""W4162：本機 Qwen3-TTS server 的情緒 instruct 接通（零 GPU：fake model/engine 注入）。"""
from __future__ import annotations

import random
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from scripts import local_qwen3_tts_server as mod


@pytest.fixture
def torch_seeds(monkeypatch):
    cpu, gpu = [], []
    fake = SimpleNamespace(manual_seed=cpu.append,
                           cuda=SimpleNamespace(is_available=lambda: True, manual_seed_all=gpu.append))
    monkeypatch.setitem(sys.modules, "torch", fake)
    return cpu, gpu


class _FakeModel:
    def __init__(self, no_instruct: bool = False):
        self.no_instruct = no_instruct
        self.calls: list[dict] = []

    def generate_custom_voice(self, **kw):
        self.calls.append(kw)
        if self.no_instruct and "instruct" in kw:
            raise TypeError("generate_custom_voice() got an unexpected keyword argument 'instruct'")
        return [b"fake-wav"], 24000


class _FakeEngine:
    def __init__(self):
        self.calls: list[dict] = []

    def ready(self) -> bool:
        return True

    def loaded(self) -> bool:
        return bool(self.calls)

    def synthesize(self, text: str, voice: str, language: str, instruct=None):
        self.calls.append({"text": text, "voice": voice, "language": language, "instruct": instruct})
        return b"wav", 24000

    def release_if_idle(self) -> None:
        pass


def test_speech_request_accepts_optional_instruct():
    req = mod.SpeechRequest(text="hi", voice="Vivian", response_format="wav", instruct="用開心的語氣")
    assert req.instruct == "用開心的語氣"
    assert mod.SpeechRequest(text="hi").instruct is None  # 選填：未傳為 None


def test_qwen_engine_instruct_passthrough_and_typeerror_fallback(torch_seeds):
    eng = mod.QwenEngine("dummy-dir")
    # 支援 instruct → 帶入
    m = _FakeModel(no_instruct=False)
    eng._model = m
    eng.synthesize("hi", "Vivian", "Chinese", instruct="用開心的語氣")
    assert m.calls[-1]["instruct"] == "用開心的語氣"
    # 舊版不支援 instruct（TypeError）→ 安全 fallback 不帶
    m2 = _FakeModel(no_instruct=True)
    eng._model = m2
    eng.synthesize("hi", "Vivian", "Chinese", instruct="用生氣的語氣")
    assert "instruct" not in m2.calls[-1]
    # None / 空字串 → 不帶 instruct
    for empty in (None, "   "):
        m3 = _FakeModel(no_instruct=True)
        eng._model = m3
        eng.synthesize("hi", "Vivian", "Chinese", instruct=empty)
        assert "instruct" not in m3.calls[-1]
    cpu, gpu = torch_seeds
    assert len(cpu) == 5 and cpu == gpu and len(set(cpu)) == 1


def test_speech_endpoint_forwards_instruct():
    fake = _FakeEngine()
    app = mod.create_app(fake, encoder=lambda wave, sr, fmt: (b"audio", "audio/wav"))
    client = TestClient(app)
    r = client.post("/v1/audio/speech", json={"text": "hi", "voice": "Vivian",
                                              "response_format": "wav", "instruct": "用驚訝的語氣"})
    assert r.status_code == 200, r.text
    assert fake.calls[0]["instruct"] == "用驚訝的語氣"
    client.post("/v1/audio/speech", json={"text": "hi", "voice": "Vivian", "response_format": "wav"})
    assert fake.calls[1]["instruct"] is None  # 未傳 → None（維持既有行為）

def test_director_proxy_payload_is_accepted_by_real_server_schema(monkeypatch, tmp_path):
    """W4164：director_workflow 代理送出的 payload 必須能被 8190 server 的 SpeechRequest 接受（原先只送 input、缺 text → 422）。"""
    from app.api import director_workflow as dw

    fake = _FakeEngine()
    client = TestClient(mod.create_app(fake, encoder=lambda wave, sr, fmt: (b"audio", "audio/wav")))
    captured = {}

    def post(base, payload):
        captured.update(payload)
        r = client.post("/v1/audio/speech", json=payload)
        assert r.status_code == 200, r.text
        return r.content

    monkeypatch.setattr(dw, "_TTS_POST", post)
    body = dw.TtsPreviewIn(text="你好", voice="Uncle_Fu", emotion="開心")
    import asyncio

    resp = asyncio.run(dw.tts_preview(body, user=object()))
    assert resp.status_code == 200
    assert fake.calls[0]["instruct"] == dw._EMOTION_INSTRUCT["開心"]
    assert captured["text"] == "你好"

def test_synthesizing_reuses_speaker_seed_across_lines(torch_seeds):
    engine = mod.QwenEngine("dummy-dir")
    draws = []

    class Model:
        def generate_custom_voice(self, **kwargs):
            draws.append(random.random())
            return [b"fake-wav"], 24000

    engine._model = Model()
    for text, speaker in (("first", "Vivian"), ("second", "Vivian"), ("third", "Serena")):
        engine.synthesize(text, speaker, "Chinese")
    cpu, gpu = torch_seeds
    assert len(cpu) == 3 and cpu == gpu
    assert cpu[0] == cpu[1] and cpu[1] != cpu[2]
    assert draws[0] == draws[1] and draws[1] != draws[2]
