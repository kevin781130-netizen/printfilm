"""G3-S5b：retry_production_video 首幀綁定——與 S3 dispatch 同閘門／重驗；無首幀行為不變。"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from app.printfilm_studio import production_dispatch as pd
from app.printfilm_studio import production_lifecycle as lc
from tests.test_first_frame_dispatch import FF1, FF2, PREVIS, SID, Env, sha


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


def make_env(tmp_path, monkeypatch, **kw):
    e = Env(tmp_path, monkeypatch, **kw)

    async def fake_locate(db, operator, project_id, shot_id, lock=False):
        shot = e.document["production"]["shots"][SID]
        shot["video_task"] = {"task_id": "task-1", "status": "failed"}
        return None, None, None, SID, shot, None

    async def fake_preconditions(db, document, *, project_id, shot_id, retry_of):
        assert retry_of == "task-1"
        return document, 2
    monkeypatch.setattr(lc, "_locate", fake_locate)
    import app.printfilm_studio.production_lifecycle as lifecycle
    monkeypatch.setattr(lifecycle, "apply_retry_preconditions", fake_preconditions)
    return e


async def retry(e, **over):
    kw = dict(operator=SimpleNamespace(id=7), project_id=7, shot_id=SID, model_id="m",
              expected_previs_sha256=sha(PREVIS), expected_storyboard_revision=2,
              expected_first_frame_sha256=sha(FF1))
    kw.update(over)
    return await lc.retry_production_video(e.db, **kw)


async def rejected(e, code, status, **over):
    with pytest.raises(pd.ProductionDispatchError) as ex:
        await retry(e, **over)
    assert (ex.value.code, ex.value.status) == (code, status)
    assert e.calls["enqueue"] == []


def test_signature_has_optional_first_frame_param_default_none():
    p = inspect.signature(lc.retry_production_video).parameters["expected_first_frame_sha256"]
    assert p.default is None and p.kind is inspect.Parameter.KEYWORD_ONLY


@pytest.mark.asyncio
async def test_retry_with_approved_first_frame_uses_it_and_keeps_references(env):
    out = await retry(env)
    call = env.calls["enqueue"][0]
    assert call["files"] == [env.files["ff.png"]]
    assert call["params"]["reference_images"] == ["http://r1", "http://r2"]
    assert call["params"]["subject_bindings"] == ["<Subject 1>", "<Subject 2>"]
    assert call["params"]["production"]["retry_of"] == "task-1" and call["params"]["production"]["attempt"] == 2
    assert out["first_frame_sha256"] == sha(FF1) and out["retry_of"] == "task-1"


@pytest.mark.asyncio
async def test_retry_without_expected_sha_is_incomplete_binding_for_first_frame_shot(env):
    await rejected(env, "INCOMPLETE_BINDING", 422, expected_first_frame_sha256=None)


@pytest.mark.asyncio
async def test_retry_unapproved_or_swapped_first_frame_rejected(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch, approved=False)
    await rejected(e, "FIRST_FRAME_NOT_APPROVED", 409)
    (tmp_path / "b").mkdir()
    e2 = make_env(tmp_path / "b", monkeypatch)
    e2.document["production"]["shots"][SID]["first_frame"].update(sha256=sha(FF2), approved_sha256=sha(FF2))
    e2.files["ff.png"].write_bytes(FF2)
    await rejected(e2, "STALE_FIRST_FRAME", 409)                            # 帶舊 expected 重試被拒


@pytest.mark.asyncio
async def test_retry_stale_first_frame_rejected_not_skipped(env):
    env.document["production"]["shots"][SID]["first_frame"]["stale"] = True
    await rejected(env, "STALE_FIRST_FRAME", 409)


@pytest.mark.asyncio
async def test_retry_toctou_swap_caught_before_enqueue(env, monkeypatch):
    real = pd._verified_first_frame_file

    def verify_then_swap(first_frame, shot_id, project_id):
        path = real(first_frame, shot_id, project_id)
        path.write_bytes(b"SWAPPED")
        return path
    monkeypatch.setattr(pd, "_verified_first_frame_file", verify_then_swap)
    await rejected(env, "FIRST_FRAME_ARTIFACT_MISMATCH", 409)


@pytest.mark.asyncio
async def test_retry_without_first_frame_is_unchanged(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch, first_frame=False)
    out = await lc.retry_production_video(           # 舊呼叫：完全不帶新參數
        e.db, operator=SimpleNamespace(id=7), project_id=7, shot_id=SID, model_id="m",
        expected_previs_sha256=sha(PREVIS), expected_storyboard_revision=2)
    assert e.calls["enqueue"][0]["files"] == [e.files["previs.png"]]
    assert out["first_frame_sha256"] is None and out["first_frame_used"] is False
    assert "first_frame_sha256" not in e.calls["enqueue"][0]["params"]["production"]
