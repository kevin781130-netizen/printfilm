"""FP W7 字幕併入輸出層 REST 測試（CPU；工作執行器／檔案解析器皆注入樁，零 ffmpeg／GPU）。

涵蓋：subtitle_mode（none/sidecar/burn/both）與 sidecar_format（srt/vtt/both）進請求與回應契約；
產物清單（master.srt／master.vtt）命名與內容（偏移＝累計鏡頭時長）；無字幕軌 fail-closed
（SUBTITLE_TRACK_MISSING，不假成功、不起工作）；軌內容缺陷（SUBTITLE_TRACK_INVALID）；
burn/both 誠實拒絕（SUBTITLE_BURN_UNAVAILABLE，輸出層不重編碼）；格式／模式非法 422；
既有閘門（owner／burned 計畫）維持。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_output_layer_routes import BATCH_ID, _client, _setup, _url, _write_plan

CUES_SCHEMA = "filmprint.cues/v1"


def _cues(shot_id: str, env, cues: list[dict] | None = None, *, raw: str | None = None) -> Path:
    path = env.media_dir / f"{shot_id}.cues.json"
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
    else:
        path.write_text(json.dumps({"schema": CUES_SCHEMA, "source": "measured_tts", "cues": cues}),
                        encoding="utf-8")
    return path


def _cue(start: float, end: float, text: str, speaker: str = "A") -> dict:
    return {"start_ms": start, "end_ms": end, "text": text, "speaker": speaker}


def _batch_dir(env) -> Path:
    return env.plan_root / str(env.proj_id) / BATCH_ID


async def _post(env, **extra):
    async with _client(env) as client:
        return await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID, **extra})


async def _get(env):
    async with _client(env) as client:
        return await client.get(_url(env.proj_id), params={"batch_job_id": BATCH_ID})


@pytest.mark.asyncio
async def test_default_mode_none_has_no_subtitle_artifacts(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        _cues("shot-1", env, [_cue(0, 1000, "你好")])
        resp = await _post(env)
        assert resp.status_code == 200
        assert resp.json()["subtitles"] == {
            "mode": "none", "formats": [], "files": [], "cue_count": 0, "shots_without_cues": 0}
        assert not (_batch_dir(env) / "master.srt").exists()
        assert not (_batch_dir(env) / "master.vtt").exists()
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
async def test_sidecar_srt_offsets_by_cumulative_shot_duration(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)  # shot-1 5s, shot-2 5s
        _cues("shot-1", env, [_cue(0, 1500, "第一句"), _cue(2000, 3250.4, "第二句")])
        _cues("shot-2", env, [_cue(500, 1000, "第三句")])
        resp = await _post(env, subtitle_mode="sidecar", sidecar_format="srt")
        assert resp.status_code == 200
        sub = resp.json()["subtitles"]
        assert sub["mode"] == "sidecar" and sub["formats"] == ["srt"] and sub["cue_count"] == 3
        assert sub["files"] == [{"name": "master.srt", "format": "srt", "cue_count": 3}]
        assert sub["shots_without_cues"] == 0
        text = (_batch_dir(env) / "master.srt").read_text(encoding="utf-8")
        assert text == (
            "1\n00:00:00,000 --> 00:00:01,500\n第一句\n\n"
            "2\n00:00:02,000 --> 00:00:03,250\n第二句\n\n"
            "3\n00:00:05,500 --> 00:00:06,000\n第三句\n")
        assert not (_batch_dir(env) / "master.vtt").exists()
        assert "\r" not in text
        assert str(tmp_path) not in resp.text
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
async def test_sidecar_vtt_header_dot_millis_and_escaping(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        _cues("shot-1", env, [_cue(0, 1000, "a <b> & c")])
        resp = await _post(env, subtitle_mode="sidecar", sidecar_format="vtt")
        assert resp.status_code == 200
        assert resp.json()["subtitles"]["files"] == [{"name": "master.vtt", "format": "vtt", "cue_count": 1}]
        text = (_batch_dir(env) / "master.vtt").read_text(encoding="utf-8")
        assert text == "WEBVTT\n\n1\n00:00:00.000 --> 00:00:01.000\na &lt;b&gt; &amp; c\n"
        assert not (_batch_dir(env) / "master.srt").exists()
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
async def test_sidecar_both_formats_and_status_reports_artifacts(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        _cues("shot-1", env, [_cue(0, 1000, "你好")])
        resp = await _post(env, subtitle_mode="sidecar", sidecar_format="both")
        assert resp.status_code == 200
        sub = resp.json()["subtitles"]
        assert sub["formats"] == ["srt", "vtt"]
        assert [f["name"] for f in sub["files"]] == ["master.srt", "master.vtt"]
        assert sub["shots_without_cues"] == 1  # shot-2 沒有 cues 檔：如實記錄，不捏造
        assert (_batch_dir(env) / "master.srt").is_file() and (_batch_dir(env) / "master.vtt").is_file()
        status = (await _get(env)).json()
        assert status["status"] == "completed" and status["subtitles"] == sub
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
async def test_status_before_trigger_has_no_subtitles_key(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        status = (await _get(env)).json()
        assert status["status"] == "none" and "subtitles" not in status
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
async def test_no_subtitle_track_fails_closed_without_starting_job(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        resp = await _post(env, subtitle_mode="sidecar", sidecar_format="srt")
        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "SUBTITLE_TRACK_MISSING"
        assert not (_batch_dir(env) / "output_job.json").exists()
        assert not (_batch_dir(env) / "master.srt").exists()
        assert (await _get(env)).json()["status"] == "none"
        assert str(tmp_path) not in resp.text
    finally:
        await env.engine.dispose()


def _bad_tracks():
    ok = [_cue(0, 1000, "ok")]
    return [
        ("not-json", dict(raw="{nope")),
        ("wrong-schema", dict(raw=json.dumps({"schema": "x/v9", "cues": ok}))),
        ("cues-not-list", dict(raw=json.dumps({"schema": CUES_SCHEMA, "cues": "no"}))),
        ("end-before-start", dict(cues=[_cue(2000, 1000, "bad")])),
        ("zero-length", dict(cues=[_cue(1000, 1000, "bad")])),
        ("negative-start", dict(cues=[_cue(-5, 1000, "bad")])),
        ("beyond-shot-duration", dict(cues=[_cue(0, 6000, "bad")])),
        ("non-finite", dict(raw='{"schema":"filmprint.cues/v1","cues":[{"start_ms":0,"end_ms":NaN,"text":"x"}]}')),
        ("bool-time", dict(cues=[{"start_ms": True, "end_ms": 1000, "text": "x"}])),
        ("empty-text", dict(cues=[_cue(0, 1000, "   ")])),
        ("non-string-text", dict(cues=[{"start_ms": 0, "end_ms": 1000, "text": 7}])),
        ("arrow-in-text", dict(cues=[_cue(0, 1000, "a --> b")])),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("name,kwargs", _bad_tracks(), ids=[n for n, _ in _bad_tracks()])
async def test_invalid_track_content_rejected_without_artifacts(tmp_path, monkeypatch, name, kwargs):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        _cues("shot-1", env, **kwargs)
        resp = await _post(env, subtitle_mode="sidecar", sidecar_format="both")
        assert resp.status_code == 409, name
        assert resp.json()["detail"]["code"] == "SUBTITLE_TRACK_INVALID", name
        assert not (_batch_dir(env) / "output_job.json").exists()
        assert not (_batch_dir(env) / "master.srt").exists() and not (_batch_dir(env) / "master.vtt").exists()
        assert str(tmp_path) not in resp.text
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["burn", "both"])
async def test_burn_modes_are_honestly_unavailable(tmp_path, monkeypatch, mode):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        _cues("shot-1", env, [_cue(0, 1000, "你好")])
        resp = await _post(env, subtitle_mode=mode, sidecar_format="srt")
        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "SUBTITLE_BURN_UNAVAILABLE"
        assert not (_batch_dir(env) / "output_job.json").exists()
        assert not (_batch_dir(env) / "master.srt").exists()
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [
    {"subtitle_mode": "ass"}, {"subtitle_mode": "SIDECAR"}, {"subtitle_mode": None},
    {"subtitle_mode": "sidecar", "sidecar_format": "ass"}, {"subtitle_mode": "sidecar", "sidecar_format": "SRT"},
    {"subtitle_mode": "sidecar", "sidecar_format": ""}, {"unknown_field": 1},
])
async def test_invalid_mode_or_format_rejected_422(tmp_path, monkeypatch, extra):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        _cues("shot-1", env, [_cue(0, 1000, "你好")])
        resp = await _post(env, **extra)
        assert resp.status_code == 422
        assert not (_batch_dir(env) / "output_job.json").exists()
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
async def test_none_mode_ignores_even_a_broken_track(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        _cues("shot-1", env, raw="{nope")
        resp = await _post(env, subtitle_mode="none")
        assert resp.status_code == 200 and resp.json()["subtitles"]["files"] == []
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
async def test_retry_after_failure_replaces_stale_subtitle_artifacts(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env, fail=True)
        _cues("shot-1", env, [_cue(0, 1000, "你好")])
        first = await _post(env, subtitle_mode="sidecar", sidecar_format="both")
        assert first.status_code == 200
        assert (await _get(env)).json()["status"] == "failed"
        assert (_batch_dir(env) / "master.srt").exists() and (_batch_dir(env) / "master.vtt").exists()
        second = await _post(env, subtitle_mode="sidecar", sidecar_format="srt")
        assert second.status_code == 200
        assert (_batch_dir(env) / "master.srt").exists()
        assert not (_batch_dir(env) / "master.vtt").exists()  # 舊產物不殘留
        assert (await _get(env)).json()["subtitles"]["formats"] == ["srt"]
    finally:
        await env.engine.dispose()


@pytest.mark.asyncio
async def test_existing_gates_unchanged_with_subtitle_fields(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env, burn=True)
        burned = await _post(env, subtitle_mode="sidecar")
        assert burned.status_code == 409 and burned.json()["detail"]["code"] == "OUTPUT_NOT_APPLICABLE_BURNED"
        async with _client(env, "other") as client:
            denied = await client.post(_url(env.proj_id), json={
                "batch_job_id": BATCH_ID, "subtitle_mode": "sidecar"})
        assert denied.status_code == 404
        assert not (_batch_dir(env) / "master.srt").exists()
    finally:
        await env.engine.dispose()


def test_renderer_rejects_unknown_format_even_if_api_validation_is_bypassed():
    from app.api.output_layer import OutputLayerError, _render_subtitles

    cues = [{"start_ms": 0.0, "end_ms": 1000.0, "text": "x"}]
    for bad in ("ass", "SRT", "", "txt"):
        with pytest.raises(OutputLayerError) as exc:
            _render_subtitles(cues, bad)
        assert exc.value.code == "SUBTITLE_FORMAT_INVALID"
