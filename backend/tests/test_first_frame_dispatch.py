"""G3-S3：首幀派發閘門與注入。以假 DB／假 enqueue 驅動真實 dispatch_production_video（不碰 GPU、不連 DB）。"""
from __future__ import annotations

import hashlib
from copy import deepcopy
from types import SimpleNamespace

import pytest
from sqlalchemy.sql.dml import Update

from app.printfilm_studio import production_dispatch as pd
from app.printfilm_studio.production_dispatch import ProductionDispatchError, dispatch_production_video

SID = "shot-01"
PREVIS = b"PREVIS-BYTES"
FF1 = b"FIRSTFRAME-ONE"
FF2 = b"FIRSTFRAME-TWO"
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


class FakeDB:
    def __init__(self, document, version=3, cas_ok=True):
        self.row = SimpleNamespace(id=1, document=document, document_version=version)
        self.cas_ok, self.task = cas_ok, None

    async def scalar(self, stmt):
        if isinstance(stmt, Update):
            return 1 if self.cas_ok else None
        return self.row

    async def get(self, model, ident):
        return self.task

    async def flush(self):
        pass


class Env:
    def __init__(self, tmp_path, monkeypatch, *, first_frame=True, approved=True):
        self.files = {"previs.png": tmp_path / "previs.png", "ff.png": tmp_path / "ff.png"}
        self.files["previs.png"].write_bytes(PREVIS)
        self.files["ff.png"].write_bytes(FF1)
        shot = {"approval_status": "approved", "execution_mode": "video", "revision": 2, "prompt": "p",
                "previs": {"sha256": sha(PREVIS), "artifact_path": "previs.png", "stale": False}}
        if first_frame:
            shot["first_frame"] = {"sha256": sha(FF1), "artifact_path": "ff.png", "stale": False,
                                   "approval_state": "approved" if approved else "pending",
                                   "approved_sha256": sha(FF1) if approved else None}
        self.document = {"version": 1, "nodes": [], "edges": [],
                         "production": {"schema_version": 1, "project_id": 7, "assets": {}, "shots": {SID: shot}}}
        self.db = FakeDB(self.document)
        self.calls = {"enqueue": [], "events": []}
        self.refs = {"reference_images": ["http://r1", "http://r2"],
                     "subject_bindings": ["<Subject 1>", "<Subject 2>"],
                     "attached_reference_images": ["http://r1", "http://r2"]}

        async def fake_owner(db, project_id, operator, *, lock=True):
            return SimpleNamespace(id=7), SimpleNamespace(id=9, closed_at=None)

        def fake_resolve(project_id, rel):
            if rel not in self.files:
                raise pd.ProjectPathError()
            return self.files[rel]

        async def fake_enqueue(db, owner, **kw):
            # enqueue 前首幀已驗；記錄 files 與 params
            self.calls["enqueue"].append({"files": list(kw["files"]), "params": kw["params"]})
            self.db.task = SimpleNamespace(id=55, status="queued", payload={}, cancelable=False, client_request_id=None)
            return {"platform_task_id": 55, "run_id": "run-1"}

        async def fake_event(db, task_id, **kw):
            self.calls["events"].append(kw)

        monkeypatch.setattr(pd, "_project_and_owner", fake_owner)
        monkeypatch.setattr(pd, "resolve_project_file", fake_resolve)
        monkeypatch.setattr(pd, "prepare_video_generation",
                            lambda document, **kw: {"parameters": {"prompt": "p", "duration": 5, "resolution": "480p", "aspect_ratio": "16:9"}})
        monkeypatch.setattr(pd, "resolve_character_references", lambda *a, **k: deepcopy(self.refs))
        monkeypatch.setattr(pd, "append_task_event", fake_event)
        real_mark = pd.mark_video_pending
        self.saved = {}

        def spy_mark(document, **kw):
            new_doc, record = real_mark(document, **kw)
            self.saved["doc"], self.saved["record"], self.saved["kw"] = new_doc, record, kw
            return new_doc, record
        monkeypatch.setattr(pd, "mark_video_pending", spy_mark)
        import app.services.studio_generation as sg
        monkeypatch.setattr(sg, "enqueue_generation", fake_enqueue)

    async def dispatch(self, **over):
        kw = dict(operator=SimpleNamespace(id=7), project_id=7, shot_id=SID, model_id="m",
                  expected_previs_sha256=sha(PREVIS), expected_storyboard_revision=2,
                  expected_first_frame_sha256=sha(FF1))
        kw.update(over)
        return await dispatch_production_video(self.db, **kw)


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


async def rejected(env, code, status, **over):
    with pytest.raises(ProductionDispatchError) as e:
        await env.dispatch(**over)
    assert (e.value.code, e.value.status) == (code, status)
    assert env.calls["enqueue"] == []          # 所有拒絕都發生在 enqueue 之前


@pytest.mark.asyncio
async def test_approved_first_frame_replaces_previs_and_references_unchanged(env):
    out = await env.dispatch()
    call = env.calls["enqueue"][0]
    assert call["files"] == [env.files["ff.png"]]                      # 首幀取代 previs
    assert env.files["previs.png"] not in call["files"]
    assert call["params"]["reference_images"] == ["http://r1", "http://r2"]
    assert call["params"]["subject_bindings"] == ["<Subject 1>", "<Subject 2>"]
    assert out["attached_reference_images"] == ["http://r1", "http://r2"]
    assert out["first_frame_sha256"] == sha(FF1) and out["first_frame_used"] is True
    assert call["params"]["production"]["first_frame_sha256"] == sha(FF1)
    assert env.calls["events"][0]["payload"]["first_frame_sha256"] == sha(FF1)
    # video_task 綁定（S2 mark_video_pending）
    assert env.saved["record"]["first_frame_sha256"] == sha(FF1)
    assert env.saved["kw"]["expected_first_frame_sha256"] == sha(FF1)


@pytest.mark.asyncio
async def test_no_first_frame_legacy_path_unchanged(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, first_frame=False)
    out = await env.dispatch(expected_first_frame_sha256=None)
    assert env.calls["enqueue"][0]["files"] == [env.files["previs.png"]]
    assert out["first_frame_sha256"] is None and out["first_frame_used"] is False   # 欄位存在、值 None
    assert env.calls["events"][0]["payload"]["first_frame_sha256"] is None
    assert "first_frame_sha256" not in env.calls["enqueue"][0]["params"]["production"]   # TaskRun payload 形狀不變
    assert "first_frame_sha256" not in env.saved["record"]
    assert env.saved["kw"]["expected_first_frame_sha256"] is None
    # 舊 client 即使帶了多餘的 expected_first_frame_sha256 也不影響（無首幀不強制）
    env2 = Env(tmp_path, monkeypatch, first_frame=False)
    await env2.dispatch(expected_first_frame_sha256="x" * 64)
    assert env2.calls["enqueue"][0]["files"] == [env2.files["previs.png"]]


@pytest.mark.asyncio
async def test_unapproved_first_frame_rejected_409(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, approved=False)
    await rejected(env, "FIRST_FRAME_NOT_APPROVED", 409)


@pytest.mark.asyncio
async def test_approved_sha_must_equal_current_sha(env):
    ff = env.document["production"]["shots"][SID]["first_frame"]
    ff["approved_sha256"] = sha(FF2)                                   # 核准的是別的 sha
    await rejected(env, "FIRST_FRAME_NOT_APPROVED", 409)


@pytest.mark.asyncio
async def test_swapped_sha_after_approval_is_stale(env):
    # 核准後 first_frame.sha256 被換成 FF2（approved_sha256 仍是 FF1）：未核准；
    # 且呼叫端仍帶舊 expected → 不得派發
    ff = env.document["production"]["shots"][SID]["first_frame"]
    ff["sha256"] = sha(FF2)
    await rejected(env, "FIRST_FRAME_NOT_APPROVED", 409)
    # 連核准一起換（approved==current==FF2）但呼叫端 expected 仍是 FF1 → STALE_FIRST_FRAME
    ff["approved_sha256"] = sha(FF2)
    env.files["ff.png"].write_bytes(FF2)
    await rejected(env, "STALE_FIRST_FRAME", 409)
    out = await env.dispatch(expected_first_frame_sha256=sha(FF2))      # 帶新 sha 才通過
    assert out["first_frame_sha256"] == sha(FF2)


@pytest.mark.asyncio
async def test_stale_first_frame_rejected_not_skipped(env):
    env.document["production"]["shots"][SID]["first_frame"]["stale"] = True
    await rejected(env, "STALE_FIRST_FRAME", 409)                       # stale 即拒絕，不退回 previs


@pytest.mark.asyncio
async def test_missing_expected_binding_is_422(env):
    await rejected(env, "INCOMPLETE_BINDING", 422, expected_first_frame_sha256=None)
    await rejected(env, "INCOMPLETE_BINDING", 422, expected_first_frame_sha256="")


@pytest.mark.asyncio
async def test_first_frame_file_missing_or_foreign_is_422(env):
    env.document["production"]["shots"][SID]["first_frame"]["artifact_path"] = "../other-project/x.png"
    await rejected(env, "MISSING_FIRST_FRAME_ASSET", 422)
    env.document["production"]["shots"][SID]["first_frame"]["artifact_path"] = "ff.png"
    env.files["ff.png"].unlink()
    await rejected(env, "MISSING_FIRST_FRAME_ASSET", 422)


@pytest.mark.asyncio
async def test_first_frame_file_tampered_is_409(env):
    env.files["ff.png"].write_bytes(b"TAMPERED")
    await rejected(env, "FIRST_FRAME_ARTIFACT_MISMATCH", 409)


@pytest.mark.asyncio
async def test_previs_still_required_even_with_first_frame(env):
    env.files["previs.png"].write_bytes(b"ALTERED-PREVIS")
    await rejected(env, "PREVIS_ARTIFACT_MISMATCH", 409)


@pytest.mark.asyncio
async def test_toctou_swap_between_verify_and_enqueue_is_caught(env, monkeypatch):
    real = pd._verified_first_frame_file

    def verify_then_swap(first_frame, shot_id, project_id):
        path = real(first_frame, shot_id, project_id)      # 驗過了
        path.write_bytes(b"SWAPPED-AFTER-VERIFY")          # 之後被換
        return path
    monkeypatch.setattr(pd, "_verified_first_frame_file", verify_then_swap)
    await rejected(env, "FIRST_FRAME_ARTIFACT_MISMATCH", 409)           # enqueue 前重驗擋下


@pytest.mark.asyncio
async def test_swap_during_enqueue_is_caught_after_enqueue(env, monkeypatch):
    import app.services.studio_generation as sg
    orig = sg.enqueue_generation

    async def swap_in_enqueue(db, owner, **kw):
        res = await orig(db, owner, **kw)
        kw["files"][0].write_bytes(b"SWAPPED-DURING-ENQUEUE")
        return res
    monkeypatch.setattr(sg, "enqueue_generation", swap_in_enqueue)
    with pytest.raises(ProductionDispatchError) as e:
        await env.dispatch()
    assert e.value.code == "FIRST_FRAME_ARTIFACT_MISMATCH"              # 交易由呼叫端回滾；此處不寫入 canvas
    assert env.db.row.document["production"]["shots"][SID].get("video_task") is None


@pytest.mark.asyncio
async def test_gate_order_stale_before_binding_before_approval(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, approved=False)
    env.document["production"]["shots"][SID]["first_frame"]["stale"] = True
    await rejected(env, "STALE_FIRST_FRAME", 409, expected_first_frame_sha256=None)   # stale 先於 binding
    env.document["production"]["shots"][SID]["first_frame"]["stale"] = False
    await rejected(env, "INCOMPLETE_BINDING", 422, expected_first_frame_sha256=None)  # binding 先於未核准
    await rejected(env, "FIRST_FRAME_NOT_APPROVED", 409)


@pytest.mark.asyncio
async def test_shot_level_gates_precede_first_frame_gates(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, approved=False)
    env.document["production"]["shots"][SID]["approval_status"] = "draft"
    await rejected(env, "SHOT_NOT_APPROVED", 403)


def test_pure_gate_returns_none_without_first_frame():
    assert pd.resolve_first_frame_gate({"prompt": "x"}, SID, 1, None) is None
