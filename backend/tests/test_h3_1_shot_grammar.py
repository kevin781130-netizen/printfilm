"""H3-1：節拍表＋鏡位三維（純函式／pipeline／路由）。非法值一律拒收、缺節拍表 fail-closed。"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.printfilm_studio import production_routes as pr
from app.printfilm_studio import shot_grammar as sg
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    set_beat_table,
    update_shot_director_fields,
)

SID = "shot-01"


def _beat(i=1, **kw):
    b = {"beat_id": f"b{i}", "sequence": i, "scene": "S1", "summary": "開場", "duration_sec": 5.0,
         "function": "setup", "emotion": "平靜"}
    b.update(kw)
    return b


def _doc():
    return {"version": 1, "nodes": [], "edges": [],
            "production": {"schema_version": 1, "project_id": 7, "assets": {}, "shots": {SID: {"shot_id": SID, "order": 1}}}}


# ---- 純函式 ----
@pytest.mark.parametrize("fn,good", [(sg.coerce_shot_size, "close_up"), (sg.coerce_camera_angle, "dutch"),
                                     (sg.coerce_camera_movement, "track")])
def test_enum_accepts_valid(fn, good):
    assert fn(good) == good


@pytest.mark.parametrize("fn,code", [(sg.coerce_shot_size, "INVALID_SHOT_SIZE"),
                                     (sg.coerce_camera_angle, "INVALID_CAMERA_ANGLE"),
                                     (sg.coerce_camera_movement, "INVALID_CAMERA_MOVEMENT")])
@pytest.mark.parametrize("bad", ["", "CLOSE_UP", " wide", "zoom", None, 3, ["wide"]])
def test_enum_rejects_invalid(fn, code, bad):
    with pytest.raises(sg.ShotGrammarError) as ei:
        fn(bad)
    assert ei.value.code == code


def test_beat_table_view_not_built_is_honest():
    assert sg.beat_table_view({}) == {"status": "not_built", "revision": 0, "beats": []}
    assert sg.beat_table_view({"beats": "oops"})["status"] == "invalid"


def test_normalize_rejects_empty_duplicate_extra_and_bad_values():
    with pytest.raises(sg.ShotGrammarError) as e:
        sg.normalize_beat_table([])
    assert e.value.code == "BEAT_TABLE_EMPTY"
    with pytest.raises(sg.ShotGrammarError) as e:
        sg.normalize_beat_table([_beat(1), _beat(2, beat_id="b1")])
    assert e.value.code == "BEAT_DUPLICATE"
    with pytest.raises(sg.ShotGrammarError) as e:
        sg.normalize_beat_table([_beat(1, extra=1)])
    assert e.value.code == "BEAT_FIELD_INVALID"
    for bad in (_beat(1, function="boring"), _beat(1, duration_sec=0.0), _beat(1, duration_sec=True), _beat(1, beat_id="Bad Id")):
        with pytest.raises(sg.ShotGrammarError):
            sg.normalize_beat_table([bad])


def test_normalize_sorts_by_sequence():
    out = sg.normalize_beat_table([_beat(2), _beat(1)])
    assert [b["beat_id"] for b in out] == ["b1", "b2"]


# ---- pipeline ----
def test_bind_beat_before_table_is_fail_closed():
    with pytest.raises(ProductionPipelineError) as e:
        update_shot_director_fields(_doc(), project_id=7, shot_id=SID, beat_id="b1")
    assert e.value.code == "BEATS_NOT_BUILT"


def test_grammar_and_beat_roundtrip_and_traceable():
    doc, _ = set_beat_table(_doc(), project_id=7, beats=[_beat(1)])
    doc, shot = update_shot_director_fields(doc, project_id=7, shot_id=SID, shot_size="wide",
                                            camera_angle="low", camera_movement="pan", beat_id="b1")
    assert (shot["shot_size"], shot["camera_angle"], shot["camera_movement"], shot["beat_id"]) == ("wide", "low", "pan", "b1")
    view = pr.production_view(doc, 3)
    assert view["beats"]["status"] == "ready" and view["shots"][SID]["traceable"] is True


def test_unknown_beat_rejected_and_nothing_written():
    doc, _ = set_beat_table(_doc(), project_id=7, beats=[_beat(1)])
    with pytest.raises(ProductionPipelineError) as e:
        update_shot_director_fields(doc, project_id=7, shot_id=SID, shot_size="wide", beat_id="nope")
    assert e.value.code == "BEAT_NOT_FOUND"
    assert "shot_size" not in doc["production"]["shots"][SID]


def test_invalid_dimension_rejected_atomically():
    with pytest.raises(ProductionPipelineError) as e:
        update_shot_director_fields(_doc(), project_id=7, shot_id=SID, shot_size="wide", camera_angle="sideways")
    assert e.value.code == "INVALID_CAMERA_ANGLE"


def test_beat_in_use_cannot_be_removed():
    doc, _ = set_beat_table(_doc(), project_id=7, beats=[_beat(1), _beat(2)])
    doc, _ = update_shot_director_fields(doc, project_id=7, shot_id=SID, beat_id="b2")
    with pytest.raises(ProductionPipelineError) as e:
        set_beat_table(doc, project_id=7, beats=[_beat(1)])
    assert e.value.code == "BEAT_IN_USE"


def test_untraceable_when_dimensions_incomplete():
    doc, _ = set_beat_table(_doc(), project_id=7, beats=[_beat(1)])
    doc, _ = update_shot_director_fields(doc, project_id=7, shot_id=SID, beat_id="b1", shot_size="wide")
    assert pr.production_view(doc, 1)["shots"][SID]["traceable"] is False


def test_legacy_view_without_beats_is_not_built():
    v = pr.production_view(_doc(), 1)
    assert v["beats"]["status"] == "not_built" and v["shots"][SID]["traceable"] is False


# ---- 路由 ----
class FakeDB:
    def __init__(self, document, version=4, cas_match=True):
        self.row = SimpleNamespace(id=11, project_id=7, document=document, document_version=version)
        self.cas_match = cas_match  # False＝模擬 CAS 0 rows（document_version 條件不符，併發寫入）
        self.commits = 0

    async def scalar(self, stmt):
        from sqlalchemy.sql.dml import Update as SAUpdate

        if isinstance(stmt, SAUpdate):
            if not self.cas_match:
                return None  # 0 rows：CAS 條件不符
            params = stmt.compile().params
            self.row.document = params["document"]
            self.row.document_version = params["document_version"]
            return self.row.id
        return self.row

    async def commit(self):
        self.commits += 1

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


def test_route_invalid_value_is_422_not_500(client):
    c, _ = client
    r = c.patch(_url(f"shots/{SID}/director"), json={"shot_size": "extreme"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "INVALID_SHOT_SIZE"


def test_route_bind_without_table_is_409(client):
    c, _ = client
    r = c.patch(_url(f"shots/{SID}/director"), json={"beat_id": "b1"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "BEATS_NOT_BUILT"


def test_route_get_beats_not_built_then_put_and_bind(client):
    c, db = client
    g = c.get(_url("beats")).json()
    assert g["status"] == "not_built" and g["beats"] == []
    p = c.put(_url("beats"), json={"beats": [_beat(1)]})
    assert p.status_code == 200 and p.json()["status"] == "ready" and p.json()["document_version"] == 5
    r = c.patch(_url(f"shots/{SID}/director"),
                json={"shot_size": "close_up", "camera_angle": "eye_level", "camera_movement": "static", "beat_id": "b1"})
    assert r.status_code == 200 and r.json()["shot"]["beat_id"] == "b1"
    s = pr.production_view(deepcopy(db.row.document), 6)
    assert s["shots"][SID]["traceable"] is True


def test_route_put_invalid_beats_and_in_use(client):
    c, _ = client
    assert c.put(_url("beats"), json={"beats": []}).status_code == 422
    assert c.put(_url("beats"), json={"beats": [_beat(1, function="x")]}).status_code == 422
    c.put(_url("beats"), json={"beats": [_beat(1), _beat(2)]})
    c.patch(_url(f"shots/{SID}/director"), json={"beat_id": "b2"})
    r = c.put(_url("beats"), json={"beats": [_beat(1)]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "BEAT_IN_USE"


def test_route_put_beats_cas_conflict_is_409_not_500(client):
    # P2-409（Solar QA W2991）：CAS 0 rows（document_version 條件不符）必須回
    # 409 CANVAS_VERSION_CONFLICT（非 500 洩漏），且不寫入、不 commit。
    c, db = client
    before = deepcopy(db.row.document)
    db.cas_match = False
    r = c.put(_url("beats"), json={"beats": [_beat(1)]})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "CANVAS_VERSION_CONFLICT"
    assert db.row.document == before and db.row.document_version == 4
    assert db.commits == 0


def test_route_director_patch_cas_conflict_is_409_not_500(client):
    # P3-1（W2999）：director PATCH 的 CAS 0 rows 必須回 409 CANVAS_VERSION_CONFLICT，
    # 不可直接丟 ProductionDispatchError 洩成 500；且不寫入、不 commit。
    c, db = client
    before = deepcopy(db.row.document)
    db.cas_match = False
    r = c.patch(_url(f"shots/{SID}/director"), json={"shot_size": "wide"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "CANVAS_VERSION_CONFLICT"
    assert db.row.document == before and db.row.document_version == 4
    assert db.commits == 0
