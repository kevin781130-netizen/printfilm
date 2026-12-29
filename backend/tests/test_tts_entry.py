"""W3917: voice-line TTS task entry (Qwen3-TTS ComfyUI request, real submit default-off) and the GPU priority rule:
image/video lanes may not claim while (a) the same project still has an unfinished voice task, or (b) any local
TTS voice line is holding the GPU (leased/running). No GPU, no network: SQLite + injected submitters only."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, select

from app.models_tasks import TaskRun

REAL = "FILMPRINT_TTS_REAL_SUBMIT"
URL = "FILMPRINT_TTS_COMFYUI_URL"
LINE = {"text": "快走，雨要下大了。", "voice_preset": "Ryan", "language": "Chinese", "line_id": "ep1-s3-l2"}


def tts():
    from app.services import tts_voice
    return tts_voice


def vp():
    from app.services.tasks import voice_priority
    return voice_priority


# ------------------------------------------------------------------ request building
def test_prompt_wires_engine_text_and_mp3_save():
    p = tts().build_voice_line_prompt(LINE, project_ref="p7")
    eng, txt, save = p["1"], p["2"], p["3"]
    assert eng["class_type"] == "Qwen3TTSEngineNode"
    assert eng["inputs"]["model_variant"] == "local:Qwen3-TTS-12Hz-1.7B-CustomVoice"
    assert eng["inputs"]["voice_preset"] == "Ryan" and eng["inputs"]["language"] == "Chinese"
    assert {k: eng["inputs"][k] for k in ("top_k", "top_p", "temperature", "repetition_penalty", "max_new_tokens")} == \
        {"top_k": 50, "top_p": 1.0, "temperature": 0.9, "repetition_penalty": 1.05, "max_new_tokens": 2048}
    assert txt["class_type"] == "UnifiedTTSTextNode" and txt["inputs"]["TTS_engine"] == ["1", 0]
    assert txt["inputs"]["text"] == LINE["text"] and txt["inputs"]["narrator_voice"] == "none"
    assert save["class_type"] == "SaveAudioMP3" and save["inputs"]["audio"] == ["2", 0]
    assert save["inputs"]["filename_prefix"] == "filmprint/tts/p7_ep1-s3-l2"


def test_defaults_language_auto_and_seed_zero():
    p = tts().build_voice_line_prompt({"text": "hi", "voice_preset": "Vivian"}, project_ref="p1")
    assert p["1"]["inputs"]["language"] == "Auto" and p["2"]["inputs"]["seed"] == 0
    assert p["3"]["inputs"]["filename_prefix"] == "filmprint/tts/p1_line"


@pytest.mark.parametrize("bad,code", [
    ({"text": "  ", "voice_preset": "Ryan"}, "TTS_TEXT_INVALID"),
    ({"text": "x" * 2001, "voice_preset": "Ryan"}, "TTS_TEXT_INVALID"),
    ({"text": "hi", "voice_preset": "Bob"}, "TTS_VOICE_INVALID"),
    ({"text": "hi", "voice_preset": "None (Zero-shot / Custom)"}, "TTS_VOICE_INVALID"),
    ({"text": "hi", "voice_preset": "Ryan", "language": "Klingon"}, "TTS_LANGUAGE_INVALID"),
    ({"text": "hi", "voice_preset": "Ryan", "seed": True}, "TTS_SEED_INVALID"),
    ({"text": "hi", "voice_preset": "Ryan", "seed": -1}, "TTS_SEED_INVALID"),
    ({"text": "hi", "voice_preset": "Ryan", "line_id": "../x"}, "TTS_LINE_ID_INVALID"),
    ({"text": "hi", "voice_preset": "Ryan", "evil": 1}, "TTS_PAYLOAD_INVALID"),
    (None, "TTS_PAYLOAD_INVALID"),
])
def test_bad_payload_is_refused(bad, code):
    with pytest.raises(tts().TtsRequestError) as e:
        tts().build_voice_line_prompt(bad, project_ref="p1")
    assert e.value.code == code


# ------------------------------------------------------------------ submit gate (default off)
async def test_real_submit_is_off_by_default_and_only_builds(monkeypatch):
    monkeypatch.delenv(REAL, raising=False)
    sub = AsyncMock(return_value="pid-1")
    out = await tts().run_voice_line(LINE, project_ref="p7", submitter=sub)
    assert out["submitted"] is False and out["prompt"]["1"]["class_type"] == "Qwen3TTSEngineNode"
    sub.assert_not_called()


@pytest.mark.parametrize("val", ["0", "", "true ", "yes", "TRUE"])
async def test_only_exact_one_enables_real_submit(monkeypatch, val):
    monkeypatch.setenv(REAL, val)
    sub = AsyncMock(return_value="pid-1")
    out = await tts().run_voice_line(LINE, project_ref="p7", submitter=sub)
    assert out["submitted"] is False and not sub.called


async def test_enabled_submit_hands_the_prompt_to_comfyui(monkeypatch):
    monkeypatch.setenv(REAL, "1")
    seen = {}

    async def sub(prompt):
        seen["prompt"] = prompt
        return "pid-9"

    out = await tts().run_voice_line(LINE, project_ref="p7", submitter=sub)
    assert out == {"ok": True, "submitted": True, "prompt_id": "pid-9", "prompt": seen["prompt"]}


async def test_enabled_submit_without_prompt_id_is_an_error(monkeypatch):
    monkeypatch.setenv(REAL, "1")
    with pytest.raises(tts().TtsRequestError) as e:
        await tts().run_voice_line(LINE, project_ref="p7", submitter=AsyncMock(return_value=""))
    assert e.value.code == "TTS_SUBMIT_NO_PROMPT_ID"


async def test_default_submitter_posts_to_the_configured_comfyui(monkeypatch):
    import httpx
    monkeypatch.setenv(URL, "http://127.0.0.1:8189")
    calls = []

    def handler(request):
        calls.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"prompt_id": "abc"})

    sub = tts().comfyui_submitter(transport=httpx.MockTransport(handler))
    assert await sub({"1": {}}) == "abc"
    assert calls == [("http://127.0.0.1:8189/prompt", {"prompt": {"1": {}}})]


# ------------------------------------------------------------------ handler + lane
async def test_handler_is_registered_and_uses_the_task_project(monkeypatch):
    from app.services.tasks.handlers import get_task_handler
    from app.services.tasks.queues import task_queue
    monkeypatch.delenv(REAL, raising=False)
    h = get_task_handler("tts", "voice_line")
    assert h is not None and h.task_type == "voice_line"
    assert task_queue("voice_line") == "text"
    out = await h.executor(SimpleNamespace(payload=dict(LINE), project_id=7, drama_project_id=None, id=1))
    assert out["submitted"] is False and out["prompt"]["3"]["inputs"]["filename_prefix"] == "filmprint/tts/p7_ep1-s3-l2"
    out = await h.executor(SimpleNamespace(payload=dict(LINE), project_id=None, drama_project_id=3, id=2))
    assert out["prompt"]["3"]["inputs"]["filename_prefix"] == "filmprint/tts/d3_ep1-s3-l2"


# ------------------------------------------------------------------ GPU priority gate (SQLite, real SQL)
@pytest.fixture
def conn():
    engine = create_engine("sqlite://")
    md = MetaData()
    for name in sorted({fk.target_fullname.split(".")[0] for fk in TaskRun.__table__.foreign_keys}):   # FK targets as empty stubs
        Table(name, md, Column("id", Integer, primary_key=True))
    tbl = TaskRun.__table__.to_metadata(md)
    with engine.begin() as c:
        c.exec_driver_sql("PRAGMA foreign_keys=OFF")
        md.create_all(c, tables=[tbl])
    with engine.connect() as c:
        yield c, tbl


_N = [0]


def add(c, tbl, task_type, queue, status, project=None, drama=None):
    _N[0] += 1
    c.execute(tbl.insert().values(id=_N[0], domain="x", task_type=task_type, queue_type=queue, status=status, priority=100,
                                  requested_by=1, cancel_requested=False, cancelable=True, project_id=project,
                                  drama_project_id=drama, created_at=datetime.now(UTC), updated_at=datetime.now(UTC)))
    return _N[0]


def claimable(c, tbl, queue):
    gate = vp().voice_gate(tbl) if queue in vp().GATED_QUEUES else True
    rows = c.execute(select(tbl.c.id).where(tbl.c.status == "pending", tbl.c.queue_type == queue, gate)).scalars().all()
    return set(rows)


@pytest.mark.parametrize("voice_status", ["pending", "leased", "running", "awaiting_poll", "cancel_requested"])
def test_same_project_image_and_video_wait_for_unfinished_voice(conn, voice_status):
    c, tbl = conn
    add(c, tbl, "voice_line", "text", voice_status, project=7)
    img = add(c, tbl, "shot_regen_image", "image", "pending", project=7)
    vid = add(c, tbl, "shot_regen_video", "video", "pending", project=7)
    other = add(c, tbl, "shot_regen_image", "image", "pending", project=8)
    expect_other = {other} if voice_status == "pending" else set()   # submitted/held TTS occupies the GPU
    assert claimable(c, tbl, "image") == expect_other
    assert img not in claimable(c, tbl, "image") and vid not in claimable(c, tbl, "video")


@pytest.mark.parametrize("done", ["succeeded", "failed", "cancelled"])
def test_finished_voice_releases_the_project(conn, done):
    c, tbl = conn
    add(c, tbl, "voice_line", "text", done, project=7)
    img = add(c, tbl, "shot_regen_image", "image", "pending", project=7)
    assert claimable(c, tbl, "image") == {img}


def test_drama_project_is_gated_too_and_ids_do_not_cross(conn):
    c, tbl = conn
    add(c, tbl, "voice_line", "text", "pending", drama=3)
    blocked = add(c, tbl, "asset_image", "image", "pending", drama=3)
    free_drama = add(c, tbl, "asset_image", "image", "pending", drama=4)
    free_kepu = add(c, tbl, "shot_regen_image", "image", "pending", project=3)   # kepu project 3 != drama project 3
    assert claimable(c, tbl, "image") == {free_drama, free_kepu} and blocked not in claimable(c, tbl, "image")


def test_running_tts_holds_the_gpu_for_every_project(conn):
    c, tbl = conn
    add(c, tbl, "voice_line", "text", "running", project=1)
    add(c, tbl, "shot_regen_video", "video", "pending", project=2)
    add(c, tbl, "tool_video", "video", "pending")
    assert claimable(c, tbl, "video") == set()


def test_other_project_audio_does_not_hold_the_gpu(conn):
    c, tbl = conn
    add(c, tbl, "shot_regen_audio", "text", "running", project=1)   # cloud/legacy audio: project-scoped only
    vid = add(c, tbl, "shot_regen_video", "video", "pending", project=2)
    assert claimable(c, tbl, "video") == {vid}


def test_existing_audio_regen_tasks_also_gate_their_project(conn):
    c, tbl = conn
    add(c, tbl, "project_regen_audio", "text", "pending", project=5)
    img = add(c, tbl, "shot_regen_image", "image", "pending", project=5)
    assert img not in claimable(c, tbl, "image")


def test_text_lane_and_projectless_tasks_are_not_blocked_by_pending_voice(conn):
    c, tbl = conn
    add(c, tbl, "voice_line", "text", "pending", project=7)
    txt = add(c, tbl, "voice_line", "text", "pending", project=7)
    solo = add(c, tbl, "tool_image", "image", "pending")
    assert txt in claimable(c, tbl, "text") and claimable(c, tbl, "image") == {solo}


# ------------------------------------------------------------------ scheduler wiring
@pytest.mark.parametrize("queue,gated", [("image", True), ("video", True), ("text", False)])
async def test_claim_queue_applies_the_gate_only_on_image_and_video(monkeypatch, queue, gated):
    from app.services.tasks import scheduler
    stmts = []

    class DB:
        bind = None

        async def scalar(self, stmt, *a, **k):
            return 0

        async def execute(self, stmt, *a, **k):
            stmts.append(str(stmt.compile(compile_kwargs={"literal_binds": False})))
            return SimpleNamespace(all=lambda: [])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def commit(self):
            pass

    monkeypatch.setattr(scheduler, "AsyncSessionLocal", lambda: DB())
    monkeypatch.setattr(scheduler, "get_settings", lambda: SimpleNamespace(
        task_runtime_max_concurrency=2, task_user_max_concurrency=2, task_team_max_concurrency=4,
        task_queue_text_concurrency=2, task_queue_image_concurrency=2, task_queue_video_concurrency=2))
    monkeypatch.setattr(scheduler, "_running_jobs", {})
    monkeypatch.setattr(scheduler, "_running_queues", {})
    await scheduler._claim_queue(queue, datetime.now(UTC))
    candidate = [s for s in stmts if "task_runs.status = " in s and "ORDER BY" in s]
    assert candidate, stmts
    assert ("voice_gate_" in candidate[0]) is gated
