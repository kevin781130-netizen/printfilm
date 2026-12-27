"""H3-2：六段 prompt 模板（fail-closed）＋與鏡位三維／節拍表整合＋路由。"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.printfilm_studio.production_routes as pr
from app.printfilm_studio import six_section as ss
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    build_shot_h3_prompt,
    set_beat_table,
    update_shot_director_fields,
)

SID = "shot-01"
KEYS = ["subject_definitions", "summary", "retention_analysis", "detailed_description",
        "overall_soundscape", "non_diegetic_music"]


def _six(**kw):
    d = {k: f"內容-{k}" for k in KEYS}
    d.update(kw)
    return d


def _beat():
    return {"beat_id": "b1", "sequence": 1, "scene": "S1", "summary": "開場", "duration_sec": 5.0,
            "function": "setup", "emotion": "平靜"}


def _doc():
    return {"version": 1, "nodes": [], "edges": [],
            "production": {"schema_version": 1, "project_id": 7, "assets": {}, "shots": {SID: {"shot_id": SID, "order": 1}}}}


def _ready_doc():
    d, _ = set_beat_table(_doc(), project_id=7, beats=[_beat()])
    d, _ = update_shot_director_fields(d, project_id=7, shot_id=SID, shot_size="wide", camera_angle="eye_level",
                                       camera_movement="static", beat_id="b1", six_section=_six())
    return d


# ---- 純函式 ----
def test_section_keys_and_order_are_the_six_official_names():
    assert list(ss.SECTION_KEYS) == KEYS


def test_valid_six_sections_roundtrip_and_strip():
    out = ss.coerce_six_section(_six(summary="  摘要  "))
    assert list(out) == KEYS and out["summary"] == "摘要"


def test_reordered_input_is_normalized_to_fixed_order():
    rev = {k: f"x-{k}" for k in reversed(KEYS)}
    assert list(ss.coerce_six_section(rev)) == KEYS


@pytest.mark.parametrize("drop", KEYS)
def test_missing_any_single_section_rejected(drop):
    d = _six()
    del d[drop]
    with pytest.raises(ss.SixSectionError) as e:
        ss.coerce_six_section(d)
    assert e.value.code == "SIX_SECTION_MISSING" and drop in e.value.message


def test_extra_section_rejected():
    with pytest.raises(ss.SixSectionError) as e:
        ss.coerce_six_section(_six(seventh="x"))
    assert e.value.code == "SIX_SECTION_EXTRA"


@pytest.mark.parametrize("bad", ["", "   ", "\n\t", None, 3, ["a"], {"a": 1}, True, "x" * 2001, "ab\x00c", "ab\x1bc", "a\rb"])
def test_bad_section_value_rejected(bad):
    with pytest.raises(ss.SixSectionError) as e:
        ss.coerce_six_section(_six(summary=bad))
    assert e.value.code == "SIX_SECTION_FIELD_INVALID"


@pytest.mark.parametrize("bad", [None, [], "x", 3, [("a", "b")]])
def test_non_object_rejected(bad):
    with pytest.raises(ss.SixSectionError) as e:
        ss.coerce_six_section(bad)
    assert e.value.code == "SIX_SECTION_INVALID"


def test_multiline_and_max_length_allowed():
    out = ss.coerce_six_section(_six(detailed_description="鏡1\n鏡2\t細節", summary="x" * 2000))
    assert "\n" in out["detailed_description"] and len(out["summary"]) == 2000


def test_view_not_built_ready_invalid():
    assert ss.six_section_view({}) == {"status": "not_built", "sections": None}
    assert ss.six_section_view({"six_section": _six()})["status"] == "ready"
    assert ss.six_section_view({"six_section": {"summary": "x"}}) == {"status": "invalid", "sections": None}


# ---- 管線整合（與鏡位三維／節拍） ----
def test_update_writes_six_section_and_is_atomic_on_invalid():
    d = _doc()
    d, shot = update_shot_director_fields(d, project_id=7, shot_id=SID, six_section=_six())
    assert shot["six_section"] == _six()
    before = deepcopy(d)
    bad = _six()
    del bad["summary"]
    with pytest.raises(ProductionPipelineError) as e:
        update_shot_director_fields(d, project_id=7, shot_id=SID, shot_size="wide", six_section=bad)
    assert e.value.code == "SIX_SECTION_MISSING"
    assert d == before  # 另一合法欄位（shot_size）也未寫入


def test_invalid_grammar_with_valid_six_section_writes_nothing():
    d = _doc()
    with pytest.raises(ProductionPipelineError) as e:
        update_shot_director_fields(d, project_id=7, shot_id=SID, shot_size="zoom", six_section=_six())
    assert e.value.code == "INVALID_SHOT_SIZE"


def test_prompt_renders_plain_text_six_headers_in_order():
    text = build_shot_h3_prompt(_ready_doc(), project_id=7, shot_id=SID)
    heads = [ln for ln in text.splitlines() if ln.startswith("## ")]
    assert heads == [f"## {k}" for k in KEYS]
    assert not text.lstrip().startswith("{")
    for k in KEYS:
        assert f"內容-{k}" in text


def test_prompt_refuses_when_six_section_not_built():
    d, _ = set_beat_table(_doc(), project_id=7, beats=[_beat()])
    d, _ = update_shot_director_fields(d, project_id=7, shot_id=SID, shot_size="wide", camera_angle="low",
                                       camera_movement="pan", beat_id="b1")
    with pytest.raises(ProductionPipelineError) as e:
        build_shot_h3_prompt(d, project_id=7, shot_id=SID)
    assert e.value.code == "SIX_SECTION_NOT_BUILT"


def test_prompt_refuses_when_not_traceable_missing_grammar_or_beat():
    d, _ = update_shot_director_fields(_doc(), project_id=7, shot_id=SID, six_section=_six())
    with pytest.raises(ProductionPipelineError) as e:
        build_shot_h3_prompt(d, project_id=7, shot_id=SID)
    assert e.value.code == "SHOT_NOT_TRACEABLE"
    d2, _ = set_beat_table(d, project_id=7, beats=[_beat()])
    d2, _ = update_shot_director_fields(d2, project_id=7, shot_id=SID, shot_size="wide", camera_angle="low", camera_movement="pan")
    with pytest.raises(ProductionPipelineError) as e:  # 三維齊全但未綁節拍
        build_shot_h3_prompt(d2, project_id=7, shot_id=SID)
    assert e.value.code == "SHOT_NOT_TRACEABLE"


def test_prompt_refuses_corrupted_stored_six_section():
    d = _ready_doc()
    del d["production"]["shots"][SID]["six_section"]["summary"]
    with pytest.raises(ProductionPipelineError) as e:
        build_shot_h3_prompt(d, project_id=7, shot_id=SID)
    assert e.value.code == "SIX_SECTION_NOT_BUILT"


def test_prompt_unknown_shot_404_code():
    with pytest.raises(ProductionPipelineError) as e:
        build_shot_h3_prompt(_ready_doc(), project_id=7, shot_id="nope-1")
    assert e.value.code == "SHOT_NOT_FOUND"


def test_prompt_is_read_only():
    d = _ready_doc()
    before = deepcopy(d)
    build_shot_h3_prompt(d, project_id=7, shot_id=SID)
    assert d == before


# ---- 路由 ----
class FakeDB:
    def __init__(self, document, version=4):
        self.row = SimpleNamespace(id=11, project_id=7, document=document, document_version=version)

    async def scalar(self, stmt):
        from sqlalchemy.sql.dml import Update as SAUpdate

        if isinstance(stmt, SAUpdate):
            params = stmt.compile().params
            self.row.document = params["document"]
            self.row.document_version = params["document_version"]
            return self.row.id
        return self.row

    async def commit(self):
        pass

    async def rollback(self):
        pass


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(pr, "ensure_enabled", lambda: None)
    db = FakeDB(_doc())
    app = FastAPI()
    app.include_router(pr.router)
    app.dependency_overrides[pr.get_db] = lambda: db
    app.dependency_overrides[pr.get_current_user] = lambda: SimpleNamespace(id=9)
    import app.printfilm_studio.sharing as sharing

    async def fake_project_for(db_, project_id, user, *, lock=False):
        return SimpleNamespace(id=project_id, team_id=1)

    monkeypatch.setattr(sharing, "project_for", fake_project_for)
    return TestClient(app), db


def _url(tail):
    return f"/printfilm-studio/projects/7/production/{tail}"


def test_route_patch_invalid_six_section_is_422(client):
    c, _ = client
    for bad in ({"summary": "x"}, _six(seventh="x"), _six(summary=" ")):
        r = c.patch(_url(f"shots/{SID}/director"), json={"six_section": bad})
        assert r.status_code == 422, r.text
        assert r.json()["detail"]["code"].startswith("SIX_SECTION_")


def test_route_flow_not_built_409_then_ready_then_prompt(client):
    c, _ = client
    r = c.get(_url(f"shots/{SID}/h3-prompt"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "SIX_SECTION_NOT_BUILT"
    assert c.patch(_url(f"shots/{SID}/director"), json={"six_section": _six()}).status_code == 200
    r = c.get(_url(f"shots/{SID}/h3-prompt"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "SHOT_NOT_TRACEABLE"
    assert c.put(_url("beats"), json={"beats": [_beat()]}).status_code == 200
    r = c.patch(_url(f"shots/{SID}/director"),
                json={"shot_size": "close_up", "camera_angle": "high", "camera_movement": "push_in", "beat_id": "b1"})
    assert r.status_code == 200
    r = c.get(_url(f"shots/{SID}/h3-prompt"))
    assert r.status_code == 200 and r.json()["prompt"].startswith("## subject_definitions\n")


def test_route_prompt_unknown_shot_is_404(client):
    c, _ = client
    assert c.get(_url("shots/nope-1/h3-prompt")).status_code == 404


def test_route_prompt_unwritable_shot_id_rejected(client):
    c, _ = client
    r = c.get(_url("shots/BAD ID/h3-prompt"))
    assert r.status_code in (404, 422)


def test_production_view_exposes_six_section_status():
    v = pr.production_view(_ready_doc(), 5)
    assert v["shots"][SID]["six_section"]["status"] == "ready"
    v2 = pr.production_view(_doc(), 1)
    assert v2["shots"][SID]["six_section"] == {"status": "not_built", "sections": None}
