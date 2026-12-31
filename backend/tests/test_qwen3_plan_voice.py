"""W4392：code-video 用 Qwen3-TTS 配音候選（CPU stub，不載 qwen-tts、不碰 GPU/實役 TTS）。"""
from __future__ import annotations

import importlib.util
import io
import json
import os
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

# 引擎根：優先讀環境變數；VERA 會清掉環境變數，所以再退回本機已知的通用動畫引擎 worktree，都沒有就明確失敗（不 skip，避免靜默漏測）。
_FALLBACK_ROOTS = ("D:/AI/wt-general-animation-engine", "D:/AI/wt-remotion-shots")


def _engine_root() -> Path:
    cands = [os.environ.get("FILMPRINT_REMOTION_PROJECT_ROOT", "").strip(), *_FALLBACK_ROOTS]
    for raw in cands:
        if raw and (Path(raw) / "scripts" / "shots.mjs").is_file():
            return Path(raw)
    raise RuntimeError("找不到含 scripts/shots.mjs 的引擎（設 FILMPRINT_REMOTION_PROJECT_ROOT）")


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
        self.mode, self.seconds, self.bodies, self.fail_after = "ok", 0.8, [], None
        app = FastAPI()

        @app.get("/health")
        def health():
            return {"ok": True}

        @app.post("/v1/audio/speech")
        async def speech(req: Request):
            self.bodies.append(await req.json())
            if self.fail_after is not None and len(self.bodies) > self.fail_after:
                return Response("boom", status_code=500)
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
def plan(tmp_path, monkeypatch):
    engine = _engine_root()
    script = tmp_path / "script.json"
    script.write_text(json.dumps(SCRIPT, ensure_ascii=False), encoding="utf-8")
    d = tmp_path / "plan"
    r = subprocess.run(["node", "scripts/shots.mjs", "split", str(script), str(d)], cwd=engine, capture_output=True)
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
    r = subprocess.run(["node", "scripts/shots.mjs", "cues", str(plan), "--srt", str(plan / "narration.srt")], cwd=_engine_root(), capture_output=True, text=True)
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


def _shot(d: Path, sid: str) -> dict:
    return json.loads((d / "shots" / f"{sid}.json").read_text(encoding="utf-8"))


def test_fit_extends_only_short_shots_and_shifts_later_timecodes(stub, plan):
    stub.seconds = 3.0  # shot-1: 0.3+3+0.25+3+0.4 = 6.95 -> 7.0；shot-2: 0.3+3+0.4 = 3.7 <= 5 不動
    res = mod.run(plan, "Serena", stub.base, fit=True)
    assert res["fitted"] == ["shot-1"] and res["seconds"] == 12.0
    assert _shot(plan, "shot-1")["durationSec"] == 7.0 and _shot(plan, "shot-2")["durationSec"] == 5
    srt = (plan / "narration.srt").read_text(encoding="utf-8")
    assert "00:00:07,300 --> 00:00:10,300" in srt  # 第二鏡 at=7.0（延長後）+ lead
    assert len(stub.bodies) == 3  # 每句只合成一次


def test_fit_noop_when_everything_fits(stub, plan):
    res = mod.run(plan, "Serena", stub.base, fit=True)
    assert res["fitted"] == [] and _shot(plan, "shot-1")["durationSec"] == 5


def test_without_fit_overrun_still_fails(stub, plan):
    stub.seconds = 3.0
    with pytest.raises(mod.VoiceError, match="overruns"):
        mod.run(plan, "Serena", stub.base, fit=False)


def test_fit_beyond_60s_is_infeasible_and_changes_nothing(stub, plan):
    stub.seconds = 40.0  # shot-1 需要 80.95 秒，封頂 60 仍放不下
    before = _shot(plan, "shot-1")
    with pytest.raises(mod.VoiceError, match="overruns"):
        mod.run(plan, "Serena", stub.base, fit=True)
    assert _shot(plan, "shot-1") == before
    _no_outputs(plan)


def test_fit_failure_midway_leaves_shot_files_untouched(stub, plan):
    stub.seconds, stub.fail_after = 3.0, 2  # shot-1 的兩句成功（會被延長），shot-2 失敗
    before = [_shot(plan, "shot-1"), _shot(plan, "shot-2")]
    with pytest.raises(mod.VoiceError, match="HTTP 500"):
        mod.run(plan, "Serena", stub.base, fit=True)
    assert [_shot(plan, "shot-1"), _shot(plan, "shot-2")] == before
    _no_outputs(plan)


def test_cli_fit_flag(stub, plan, capsys):
    stub.seconds = 3.0
    assert mod.main([str(plan), "--voice", "Serena", "--base", stub.base, "--fit"]) == 0
    assert json.loads(capsys.readouterr().out)["fitted"] == ["shot-1"]


# ---- _voice 入口（API）：engine 切換 ----
@pytest.fixture
def api(plan, tmp_path, monkeypatch, stub):
    from app.api import code_video_shots as route
    static = tmp_path / "static"
    d = static / "generated" / "code_video_shots" / "0123456789abcdef0123456789abcdef"
    d.parent.mkdir(parents=True)
    shutil.copytree(plan, d)
    monkeypatch.setattr(route, "STATIC_ROOT", static)
    monkeypatch.setenv("LOCAL_QWEN3_TTS_BASE_URL", stub.base)
    monkeypatch.setenv("FILMPRINT_REMOTION_PROJECT_ROOT", str(_engine_root()))
    return route, d


def test_api_qwen3_local_fits_and_writes_cues(stub, api):
    route, d = api
    stub.seconds = 3.0
    out = route._voice(d, route.VoiceRequest(engine="qwen3_local", voice="Serena"))
    assert out["ok"] and out["fitted"] == ["shot-1"] and out["engine"] == "qwen3_local" and out["lines"] == 3
    assert out["cues_changed"] == ["shot-1", "shot-2"] and out["audio_url"]
    assert all(b["voice"] == "Serena" for b in stub.bodies)
    assert [c["atSec"] for c in _shot(d, "shot-2")["cues"]] == [0.3]  # cue 為鏡內相對秒數


def test_api_qwen3_voice_outside_whitelist_is_voice_failed_without_service_call(stub, api):
    route, d = api
    with pytest.raises(route.EngineError) as e:
        route._voice(d, route.VoiceRequest(engine="qwen3_local", voice="Ryan"))
    assert e.value.code == "VOICE_FAILED" and stub.bodies == []
    _no_outputs(d)


def test_api_qwen3_service_error_is_voice_failed_and_leaves_no_outputs(stub, api):
    route, d = api
    stub.mode = "500"
    with pytest.raises(route.EngineError) as e:
        route._voice(d, route.VoiceRequest(engine="qwen3_local", voice="Serena"))
    assert e.value.code == "VOICE_FAILED"
    _no_outputs(d)


def test_api_qwen3_rejects_non_local_base(stub, api, monkeypatch):
    route, d = api
    monkeypatch.setenv("LOCAL_QWEN3_TTS_BASE_URL", "http://example.com:8190")
    with pytest.raises(route.EngineError) as e:
        route._voice(d, route.VoiceRequest(engine="qwen3_local", voice="Serena"))
    assert e.value.code == "INPUT_INVALID" and stub.bodies == []


def test_api_unknown_engine_rejected_by_model():
    from app.api import code_video_shots as route
    with pytest.raises(Exception):
        route.VoiceRequest(engine="gpt-sovits")
    assert route.VoiceRequest().engine == "windows_sapi"
