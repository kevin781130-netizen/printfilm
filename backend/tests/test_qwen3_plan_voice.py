"""W4392：code-video 用 Qwen3-TTS 配音候選（CPU stub，不載 qwen-tts、不碰 GPU/實役 TTS）。"""
from __future__ import annotations

import importlib.util
import io
import json
import shutil
import socket
import subprocess
import threading
import time
import wave
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import Response

ENGINE = Path("D:/AI/wt-remotion-shots")
_spec = importlib.util.spec_from_file_location("qwen3_plan_voice", Path(__file__).resolve().parents[1] / "scripts" / "qwen3_plan_voice.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

SCRIPT = {"topic": "t", "scenes": [
    {"id": "shot-1", "title": "a", "durationSec": 5, "narration": "黑洞重力極強。氣體繞成吸積盤。", "visual": "accretion-disk"},
    {"id": "shot-2", "title": "b", "durationSec": 5, "narration": "這條界線叫事件視界。", "visual": "orbits"},
]}


def _wav(seconds: float) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x01\x00" * int(16000 * seconds))
    return buf.getvalue()


class Stub:
    def __init__(self):
        self.mode, self.seconds, self.bodies = "ok", 0.8, []
        app = FastAPI()

        @app.get("/health")
        def health():
            return {"ok": True}

        @app.post("/v1/audio/speech")
        async def speech(req: Request):
            self.bodies.append(await req.json())
            if self.mode == "400":
                return Response("bad voice", status_code=400)
            if self.mode == "500":
                return Response("boom", status_code=500)
            if self.mode == "nonwav":
                return Response(b"ID3-not-a-wav-file" * 10, media_type="audio/mpeg")
            return Response(_wav(self.seconds), media_type="audio/wav")

        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.05)

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}"

    def stop(self):
        self.server.should_exit = True
        self.thread.join(5)


@pytest.fixture
def stub():
    s = Stub()
    yield s
    s.stop()


@pytest.fixture
def plan(tmp_path):
    script = tmp_path / "script.json"
    script.write_text(json.dumps(SCRIPT, ensure_ascii=False), encoding="utf-8")
    d = tmp_path / "plan"
    r = subprocess.run(["node", "scripts/shots.mjs", "split", str(script), str(d)], cwd=ENGINE, capture_output=True)
    assert r.returncode == 0, r.stderr
    return d


def _no_outputs(d: Path):
    assert not (d / "narration.srt").exists() and not (d / "narration.wav").exists()


def test_success_writes_srt_wav_and_engine_cues(stub, plan):
    res = mod.run(plan, "Serena", stub.base)
    assert res["ok"] and res["lines"] == 3 and res["voice"] == "Serena"
    assert all(b["voice"] == "Serena" and b["language"] == "Chinese" and b["response_format"] == "wav" for b in stub.bodies)
    assert [b["text"] for b in stub.bodies] == ["黑洞重力極強", "氣體繞成吸積盤", "這條界線叫事件視界"]
    srt = (plan / "narration.srt").read_text(encoding="utf-8")
    assert "00:00:00,300 --> 00:00:01,100" in srt and "00:00:01,350 --> 00:00:02,150" in srt
    assert "00:00:05,300 --> 00:00:06,100" in srt  # 第二鏡 at=5 + lead
    with wave.open(str(plan / "narration.wav")) as w:
        assert abs(w.getnframes() / w.getframerate() - 10.0) < 0.1
    r = subprocess.run(["node", "scripts/shots.mjs", "cues", str(plan), "--srt", str(plan / "narration.srt")], cwd=ENGINE, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["ok"] and out["changed"] == ["shot-1", "shot-2"]
    assert [c["atSec"] for c in out["cues"]["shot-1"]] == [0.3, 1.35]
    assert [c["atSec"] for c in out["cues"]["shot-2"]] == [0.3]
    saved = json.loads((plan / "shots" / "shot-1.json").read_text(encoding="utf-8"))
    assert [c["atSec"] for c in saved["cues"]] == [0.3, 1.35]


def test_cli_success_prints_ok_json(stub, plan, capsys):
    assert mod.main([str(plan), "--voice", "Uncle_Fu", "--base", stub.base]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_default_voice_is_vivian(stub, plan):
    assert mod.run(plan, None, stub.base)["voice"] == "Vivian"


def test_voice_outside_whitelist_fails_closed_without_calling_service(stub, plan):
    with pytest.raises(mod.VoiceError):
        mod.run(plan, "Ryan", stub.base)  # service 端有、backend 白名單沒有
    assert stub.bodies == []
    _no_outputs(plan)


def test_service_unreachable_fails(plan):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    with pytest.raises(mod.VoiceError, match="不可達"):
        mod.run(plan, "Serena", f"http://127.0.0.1:{port}")
    _no_outputs(plan)


@pytest.mark.parametrize("mode", ["400", "500"])
def test_http_error_fails(stub, plan, mode):
    stub.mode = mode
    with pytest.raises(mod.VoiceError, match=f"HTTP {mode}"):
        mod.run(plan, "Serena", stub.base)
    _no_outputs(plan)


def test_non_wav_audio_fails(stub, plan):
    stub.mode = "nonwav"
    with pytest.raises(mod.VoiceError, match="wav"):
        mod.run(plan, "Serena", stub.base)
    _no_outputs(plan)


def test_overrun_sentence_fails(stub, plan):
    stub.seconds = 3.0  # 0.3 + 3.0 + 0.25 + 3.0 > 5
    with pytest.raises(mod.VoiceError, match="overruns"):
        mod.run(plan, "Serena", stub.base)
    _no_outputs(plan)


def test_cli_failure_exit_nonzero_and_no_ok_output(stub, plan, capsys):
    stub.mode = "500"
    assert mod.main([str(plan), "--voice", "Serena", "--base", stub.base]) == 1
    cap = capsys.readouterr()
    assert '"ok"' not in cap.out and "qwen3_plan_voice" in cap.err
    _no_outputs(plan)
