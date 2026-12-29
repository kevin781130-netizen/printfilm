"""既有 Edge/豆包預設音色 → Qwen3 speaker 的確定性映射；未知音色 fail-closed；Qwen3 失敗不降級 Edge。"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.services import storage, tts_provider as tp
from app.services.ark import ArkGateway
from app.services.voices import EDGE_TTS_BY_SPEAKER, VOICE_ALIASES, VOICE_PRESETS

QWEN_ZH = {"Vivian", "Serena", "Uncle_Fu", "Dylan", "Eric"}


def test_every_default_preset_alias_and_edge_name_maps_to_a_qwen3_chinese_speaker():
    keys = [p["id"] for p in VOICE_PRESETS] + list(VOICE_ALIASES) + sorted(set(EDGE_TTS_BY_SPEAKER.values()))
    for key in keys:
        assert tp.resolve_qwen3_speaker(key) in QWEN_ZH, key


def test_mapping_respects_gender():
    for p in VOICE_PRESETS:
        got = tp.resolve_qwen3_speaker(p["id"])
        female = got in {"Vivian", "Serena"}
        assert female == (p["gender"] == "female"), (p["id"], got)


def test_mapping_is_deterministic_table_and_native_voices_pass_through():
    assert tp.EDGE_TO_QWEN3_SPEAKER_MAP["zh_female_cancan_uranus_bigtts"] == "Vivian"
    assert tp.resolve_qwen3_speaker("zh_male_m191_uranus_bigtts") == "Uncle_Fu"
    for native in QWEN_ZH:
        assert tp.resolve_qwen3_speaker(native) == native
    assert tp.resolve_qwen3_speaker("") == "Vivian"


def test_native_voice_labels_describe_the_voice():
    labels = {v["id"]: v["label"] for v in tp.QWEN3_VOICES}
    assert labels == {"Vivian": "Vivian（知性女聲）", "Serena": "Serena（溫柔女聲）", "Uncle_Fu": "Uncle_Fu（沉穩男聲）",
                      "Dylan": "Dylan（北京男聲）", "Eric": "Eric（四川男聲）"}


@pytest.mark.parametrize("bad", ["NoSuchVoice", "zh_female_made_up_bigtts", "Ryan'; drop"])
def test_unknown_voice_is_rejected_not_swallowed(bad):
    with pytest.raises(ValueError, match="Qwen3"):
        tp.resolve_qwen3_speaker(bad)
    with pytest.raises(ValueError):
        tp.project_tts_voice(f"qwen3_local:{bad}")


def test_project_voice_maps_edge_preset_when_provider_is_qwen3():
    assert tp.project_tts_voice("qwen3_local:zh_female_tianmeixiaoyuan_uranus_bigtts") == "qwen3_local:Serena"
    assert tp.project_tts_voice("qwen3_local:") == "qwen3_local:Vivian"
    assert tp.project_tts_voice("zh_female_cancan_uranus_bigtts").startswith("edge:")  # edge 不受影響


async def test_ark_sends_mapped_speaker_to_local_server(tmp_path, monkeypatch):
    import json, subprocess
    monkeypatch.setattr(storage, "project_dir", lambda _p: tmp_path)
    monkeypatch.setattr(storage, "publish_local", lambda p: f"/static/{Path(p).name}")
    ref = tmp_path / "r.mp3"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=1.5", "-c:a", "libmp3lame", str(ref)], check=True)
    seen = []
    real = httpx.AsyncClient

    def make(*a, **k):
        k.pop("transport", None)
        return real(*a, transport=httpx.MockTransport(lambda r: (seen.append(json.loads(r.content)), httpx.Response(200, content=ref.read_bytes()))[1]), **k)

    with patch("app.services.ark.httpx.AsyncClient", make):
        await ArkGateway().tts("你好", "qwen3_local:zh_male_baqiqingshu_uranus_bigtts", project_id=1, shot_no=1)
    assert seen[0]["voice"] == tp.EDGE_TO_QWEN3_SPEAKER_MAP["zh_male_baqiqingshu_uranus_bigtts"]


async def test_ark_unknown_voice_and_down_server_never_fall_back_to_edge(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "project_dir", lambda _p: tmp_path)
    gw = ArkGateway()

    def boom(request):
        raise httpx.ConnectError("refused")

    real = httpx.AsyncClient
    make = lambda *a, **k: real(*a, transport=httpx.MockTransport(boom), **{x: y for x, y in k.items() if x != "transport"})  # noqa: E731
    with patch.object(ArkGateway, "_tts_edge", new=AsyncMock()) as edge, patch("app.services.ark.httpx.AsyncClient", make):
        with pytest.raises(ValueError):
            await gw.tts("你好", "qwen3_local:NoSuchVoice", project_id=1, shot_no=1)
        with pytest.raises(RuntimeError, match="Qwen3-TTS"):
            await gw.tts("你好", "qwen3_local:Vivian", project_id=1, shot_no=1)
    edge.assert_not_awaited()


def test_validate_project_voice_for_api_returns_400_on_unknown_qwen3_voice():
    from fastapi import HTTPException
    assert tp.validate_voice_id("qwen3_local:zh_female_cancan_uranus_bigtts") is None
    assert tp.validate_voice_id("whatever-edge-custom") is None  # edge 維持透傳
    with pytest.raises(HTTPException) as exc:
        tp.validate_voice_id("qwen3_local:NoSuchVoice")
    assert exc.value.status_code == 400
