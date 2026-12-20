"""K02-S2：派發／重試的劇本來源閘門（resolve_storyboard_gate 接線）。假 DB／假 enqueue，不碰 GPU、不連 DB。"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from app.printfilm_studio import production_dispatch as pd
from app.printfilm_studio import production_lifecycle as lc
from app.printfilm_studio import story_source_tracking as sst
from tests.test_first_frame_dispatch import FF1, PREVIS, SID, Env, sha
from tests.test_first_frame_retry import make_env as make_retry_env


def _track(env, *, approval: str = "approved", text: str = "v1"):
    """在 env.document 上登錄劇本並把 SID 綁到現行版本；回傳 (revision, sha)。"""
    doc, _ = sst.register_script_revision(env.document, "ep1", "EP1", text, "t", now=1.0)
    script = doc["production"]["scripts"]["ep1"]
    doc = sst.rebind_shot_source(doc, SID, "ep1", script["revision"], script["source_sha256"])
    doc["production"]["shots"][SID]["approval_status"] = approval
    env.document["production"] = doc["production"]
    return script["revision"], script["source_sha256"]


def _revise(env, text: str = "v2 changed", *, apply: bool = True):
    doc, _ = sst.register_script_revision(env.document, "ep1", "EP1", text, "t", now=2.0)
    if apply:
        doc, _ = sst.apply_script_revision(doc, "ep1", [SID])
    env.document["production"] = doc["production"]
    s = doc["production"]["scripts"]["ep1"]
    return s["revision"], s["source_sha256"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


async def rejected(env, code, status, **over):
    with pytest.raises(pd.ProductionDispatchError) as e:
        await env.dispatch(**over)
    assert (e.value.code, e.value.status) == (code, status)
    assert env.calls["enqueue"] == []  # 全部在 enqueue 之前拒絕


# ------------------------------------------------------------------ 映射與簽名
def test_status_map_has_k02_codes_with_expected_http_status():
    m = pd._STATUS_BY_CODE
    assert (m["STALE_STORYBOARD"], m["SHOT_NEEDS_UPDATE"]) == (409, 409)
    assert (m["INCOMPLETE_BINDING"], m["INVALID_SCRIPT_SHA"], m["SCRIPT_NOT_FOUND"]) == (422, 422, 422)
    assert m["STALE_FIRST_FRAME"] == 409 and m["FIRST_FRAME_REQUIRED"] == 409  # G3 既有映射不變


@pytest.mark.parametrize("fn", [pd.dispatch_production_video, lc.retry_production_video])
def test_signatures_have_optional_script_params_default_none_keyword_only(fn):
    params = inspect.signature(fn).parameters
    for name in ("expected_script_revision", "expected_script_sha256"):
        assert params[name].default is None and params[name].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["expected_first_frame_sha256"].default is None  # G3 參數仍在


# ------------------------------------------------------------------ dispatch：擋下
@pytest.mark.asyncio
async def test_approved_shot_affected_by_script_revision_is_409_stale_storyboard(env):
    rev, sha_ = _track(env)
    _revise(env)
    await rejected(env, "STALE_STORYBOARD", 409, expected_script_revision=rev, expected_script_sha256=sha_)
    assert env.document["production"]["shots"][SID]["approval_status"] == "approved"  # 擋下不改核准狀態


@pytest.mark.asyncio
async def test_unapproved_affected_shot_is_409_shot_needs_update(env):
    rev, sha_ = _track(env, approval="draft")
    _revise(env)
    await rejected(env, "SHOT_NEEDS_UPDATE", 409, expected_script_revision=rev, expected_script_sha256=sha_)


@pytest.mark.asyncio
async def test_script_drift_without_apply_is_still_blocked(env):
    rev, sha_ = _track(env)
    _revise(env, apply=False)  # 劇本改了但沒人標記
    await rejected(env, "STALE_STORYBOARD", 409, expected_script_revision=rev, expected_script_sha256=sha_)


@pytest.mark.asyncio
async def test_tracked_shot_without_expected_script_binding_is_422_incomplete(env):
    _track(env)
    await rejected(env, "INCOMPLETE_BINDING", 422)
    await rejected(env, "INCOMPLETE_BINDING", 422, expected_script_revision=1)
    await rejected(env, "INCOMPLETE_BINDING", 422, expected_script_sha256="a" * 64)


@pytest.mark.asyncio
async def test_invalid_script_sha_is_422(env):
    rev, _ = _track(env)
    await rejected(env, "INVALID_SCRIPT_SHA", 422, expected_script_revision=rev, expected_script_sha256="XYZ")


@pytest.mark.asyncio
async def test_binding_to_unregistered_script_is_422(env):
    rev, sha_ = _track(env)
    del env.document["production"]["scripts"]["ep1"]
    await rejected(env, "INCOMPLETE_BINDING", 422, expected_script_revision=rev, expected_script_sha256=sha_)


@pytest.mark.asyncio
async def test_old_expected_script_sha_after_rebind_is_rejected(env):
    rev1, sha1 = _track(env)
    rev2, sha2 = _revise(env)
    env.document["production"] = sst.rebind_shot_source(env.document, SID, "ep1", rev2, sha2)["production"]
    await rejected(env, "STALE_STORYBOARD", 409, expected_script_revision=rev1, expected_script_sha256=sha1)


@pytest.mark.asyncio
async def test_unapproved_untracked_shot_still_gets_403_not_approved(env):
    env.document["production"]["shots"][SID]["approval_status"] = "draft"
    await rejected(env, "SHOT_NOT_APPROVED", 403)  # 舊行為保留


# ------------------------------------------------------------------ dispatch：放行
@pytest.mark.asyncio
async def test_matching_binding_dispatches_and_records_source_in_payload_event_and_result(env):
    rev, sha_ = _track(env)
    out = await env.dispatch(expected_script_revision=rev, expected_script_sha256=sha_)
    source = {"script_id": "ep1", "script_revision": rev, "source_sha256": sha_}
    assert env.calls["enqueue"][0]["params"]["production"]["storyboard_source"] == source
    assert "script_revision" not in out and "source_tracked" not in out  # REST 回應契約不變（契約快照）
    assert env.calls["events"][0]["payload"]["script_sha256"] == sha_
    assert env.calls["events"][0]["payload"]["script_revision"] == rev
    # G3 首幀行為不變：仍以首幀取代 previs，且回報首幀 sha
    assert env.calls["enqueue"][0]["files"] == [env.files["ff.png"]]
    assert out["first_frame_sha256"] == sha(FF1) and out["first_frame_used"] is True


@pytest.mark.asyncio
async def test_rebind_after_revision_allows_dispatch_again(env):
    _track(env)
    rev2, sha2 = _revise(env)
    env.document["production"] = sst.rebind_shot_source(env.document, SID, "ep1", rev2, sha2)["production"]
    await env.dispatch(expected_script_revision=rev2, expected_script_sha256=sha2)
    assert env.calls["enqueue"][0]["params"]["production"]["storyboard_source"]["script_revision"] == rev2


@pytest.mark.asyncio
async def test_legacy_shot_without_storyboard_source_dispatches_unchanged(env):
    out = await env.dispatch()  # 不帶任何 script 參數
    assert "source_tracked" not in out and env.calls["events"][0]["payload"]["script_sha256"] is None
    production = env.calls["enqueue"][0]["params"]["production"]
    assert "storyboard_source" not in production  # payload 形狀不變
    assert env.calls["enqueue"][0]["files"] == [env.files["ff.png"]]
    assert out["first_frame_sha256"] == sha(FF1)


@pytest.mark.asyncio
async def test_legacy_shot_ignores_extra_script_params(env):
    await env.dispatch(expected_script_revision=9, expected_script_sha256="b" * 64)
    assert "storyboard_source" not in env.calls["enqueue"][0]["params"]["production"]


@pytest.mark.asyncio
async def test_first_frame_binding_still_enforced_for_tracked_shot(env):
    rev, sha_ = _track(env)
    await rejected(env, "INCOMPLETE_BINDING", 422, expected_first_frame_sha256=None,
                   expected_script_revision=rev, expected_script_sha256=sha_)
    await rejected(env, "STALE_FIRST_FRAME", 409, expected_first_frame_sha256=sha(b"other"),
                   expected_script_revision=rev, expected_script_sha256=sha_)


@pytest.mark.asyncio
async def test_feature_off_never_blocks_even_when_flagged(env):
    _track(env)
    _revise(env)
    env.document["features"] = {"story_source_tracking": False}
    await env.dispatch()
    assert "storyboard_source" not in env.calls["enqueue"][0]["params"]["production"]


@pytest.mark.asyncio
async def test_no_first_frame_tracked_shot_dispatches_with_previs(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch, first_frame=False)
    rev, sha_ = _track(e)
    out = await e.dispatch(expected_first_frame_sha256=None, expected_script_revision=rev, expected_script_sha256=sha_)
    assert e.calls["enqueue"][0]["files"] == [e.files["previs.png"]]
    assert "storyboard_source" in e.calls["enqueue"][0]["params"]["production"] and out["first_frame_sha256"] is None


# ------------------------------------------------------------------ retry（真實 lifecycle→dispatch）
async def retry(e, **over):
    kw = dict(operator=SimpleNamespace(id=7), project_id=7, shot_id=SID, model_id="m",
              expected_previs_sha256=sha(PREVIS), expected_storyboard_revision=2,
              expected_first_frame_sha256=sha(FF1))
    kw.update(over)
    return await lc.retry_production_video(e.db, **kw)


async def retry_rejected(e, code, status, **over):
    with pytest.raises(pd.ProductionDispatchError) as ex:
        await retry(e, **over)
    assert (ex.value.code, ex.value.status) == (code, status)
    assert e.calls["enqueue"] == []


@pytest.mark.asyncio
async def test_retry_forwards_script_binding_and_passes(tmp_path, monkeypatch):
    e = make_retry_env(tmp_path, monkeypatch)
    rev, sha_ = _track(e)
    out = await retry(e, expected_script_revision=rev, expected_script_sha256=sha_)
    prod = e.calls["enqueue"][0]["params"]["production"]
    assert prod["storyboard_source"]["source_sha256"] == sha_ and prod["retry_of"] == "task-1"
    assert out["retry_of"] == "task-1"


@pytest.mark.asyncio
async def test_retry_with_old_script_sha_is_rejected(tmp_path, monkeypatch):
    e = make_retry_env(tmp_path, monkeypatch)
    rev1, sha1 = _track(e)
    rev2, sha2 = _revise(e)
    e.document["production"] = sst.rebind_shot_source(e.document, SID, "ep1", rev2, sha2)["production"]
    await retry_rejected(e, "STALE_STORYBOARD", 409, expected_script_revision=rev1, expected_script_sha256=sha1)
    await retry(e, expected_script_revision=rev2, expected_script_sha256=sha2)  # 帶新綁定才成功
    assert e.calls["enqueue"][0]["params"]["production"]["storyboard_source"]["script_revision"] == rev2


@pytest.mark.asyncio
async def test_retry_without_script_binding_on_tracked_shot_is_422(tmp_path, monkeypatch):
    e = make_retry_env(tmp_path, monkeypatch)
    _track(e)
    await retry_rejected(e, "INCOMPLETE_BINDING", 422)


@pytest.mark.asyncio
async def test_retry_blocked_when_script_revised_and_shot_flagged(tmp_path, monkeypatch):
    e = make_retry_env(tmp_path, monkeypatch)
    rev, sha_ = _track(e)
    _revise(e)
    await retry_rejected(e, "STALE_STORYBOARD", 409, expected_script_revision=rev, expected_script_sha256=sha_)


@pytest.mark.asyncio
async def test_retry_legacy_shot_unchanged(tmp_path, monkeypatch):
    e = make_retry_env(tmp_path, monkeypatch)
    out = await retry(e)  # 不帶 script 參數
    assert out["first_frame_used"] is True and e.calls["enqueue"][0]["files"] == [e.files["ff.png"]]
    assert "storyboard_source" not in e.calls["enqueue"][0]["params"]["production"]
