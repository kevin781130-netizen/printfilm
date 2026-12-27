"""H3-4：9/3/3 參考槽位分配器（圖≤9／影≤3／音≤3）——純函式 fail-closed＋管線＋路由（寫入 422、渲染重驗 409、CAS）。"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.printfilm_studio.production_routes as pr
from app.printfilm_studio import slot_allocator as sa
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    build_shot_slot_allocation,
    set_shot_reference_bundle,
)

A, B = "shot-01", "shot-02"


def it(kind, role, ref, primary=False):
    d = {"kind": kind, "role": role, "ref": ref}
    if primary:
        d["primary"] = True
    return d


def base():
    return [it("picture", "face_lock", "char/hero.png", True), it("picture", "scene_anchor", "scene/plate.png")]


def _doc():
    return {"version": 1, "nodes": [], "edges": [],
            "production": {"schema_version": 1, "project_id": 7, "assets": {}, "shots": {
                A: {"shot_id": A, "order": 1}, B: {"shot_id": B, "order": 2}}}}


def refs(lst):
    return [x["ref"] for x in lst]


# ------------------------------------------------------------------ 純函式：形狀
@pytest.mark.parametrize("bad", [
    None, {}, "x", [1], [{"kind": "picture", "role": "style"}],
    [{"kind": "picture", "role": "style", "ref": "a.png", "extra": 1}],
    [it("movie", "style", "a.png")], [it("picture", "voice", "a.png")], [it("audio", "style", "a.wav")],
    [it("picture", "style", "")], [it("picture", "style", "../a.png")], [it("picture", "style", "/etc/a.png")],
    [it("picture", "style", "C:/a.png")], [it("picture", "style", "a\\b.png")], [it("picture", "style", "http://x/a.png")],
    [it("picture", "style", "a//b.png")], [it("picture", "style", "a/./b.png")], [it("picture", "style", "a.png\n")],
    [it("picture", "style", " a.png")], [it("picture", "style", 5)], [it("picture", "style", "a" * 201)],
    [{"kind": "picture", "role": "style", "ref": "a.png", "primary": True}],
    [{"kind": "picture", "role": "face_lock", "ref": "a.png", "primary": "yes"}],
    [{"kind": "picture", "role": "face_lock", "ref": "a.png", "primary": 1}],
    [it("picture", "style", f"s{i}.png") for i in range(sa.MAX_ITEMS + 1)],
])
def test_bad_shapes_rejected_bundle_invalid(bad):
    with pytest.raises(sa.SlotError) as e:
        sa.coerce_reference_bundle(bad)
    assert e.value.code == sa.SLOT_BUNDLE_INVALID


def test_empty_bundle_is_valid_clear():
    assert sa.coerce_reference_bundle([]) == []


def test_overlap_duplicate_ref_case_insensitive_and_across_kinds():
    for b in ([it("picture", "style", "A.png"), it("picture", "prop", "a.PNG")],
              [it("picture", "style", "x"), it("video", "motion_demo", "x")]):
        with pytest.raises(sa.SlotError) as e:
            sa.coerce_reference_bundle(b)
        assert e.value.code == sa.SLOT_DUPLICATE_REF


def test_two_first_frames_overlap():
    with pytest.raises(sa.SlotError) as e:
        sa.coerce_reference_bundle([it("picture", "first_frame", "f1.png"), it("picture", "first_frame", "f2.png")])
    assert e.value.code == sa.SLOT_FIRST_FRAME_DUPLICATE


# ------------------------------------------------------------------ 缺槽
@pytest.mark.parametrize("bundle", [
    [], [it("picture", "scene_anchor", "plate.png")],
    [it("picture", "face_lock", "h.png"), it("picture", "scene_anchor", "plate.png")],          # 非 primary 不算主角
    [it("picture", "face_lock", "h.png", True)],
    [it("picture", "face_lock", "h.png", True), it("audio", "voice", "v.wav")],
])
def test_required_missing_is_blocker(bundle):
    with pytest.raises(sa.SlotError) as e:
        sa.allocate_slots(bundle)
    assert e.value.code == sa.SLOT_REQUIRED_MISSING


# ------------------------------------------------------------------ 分配與降級
def test_within_limits_is_ready_no_log():
    a = sa.allocate_slots(base() + [it("video", "tail_bridge", "v1.mp4"), it("audio", "voice", "a1.wav")])
    assert a["status"] == "ready" and a["decision_log"] == []
    assert a["counts"] == {"pictures": 2, "videos": 1, "audios": 1, "visual": 3, "reference": 4}
    assert a["limits"] == {"pictures": 9, "videos": 3, "audios": 3, "visual": 12, "reference": 15, "input_keys": 18}


def test_exactly_at_limits_nothing_dropped():
    b = base() + [it("picture", "style", f"s{i}.png") for i in range(7)] \
        + [it("video", "camera_move", f"v{i}.mp4") for i in range(3)] + [it("audio", "ambient", f"a{i}.wav") for i in range(3)]
    a = sa.allocate_slots(b)
    assert (a["counts"]["pictures"], a["counts"]["videos"], a["counts"]["audios"]) == (9, 3, 3)
    assert a["status"] == "ready" and a["decision_log"] == []


DEGRADE_ORDER = ["sty2.png", "sty.png", "ang.png", "prop.png", "cos.png", "turn.png", "sec.png"]


def _droppables():
    return [it("picture", "face_lock", "sec.png"), it("picture", "turnaround", "turn.png"), it("picture", "costume", "cos.png"),
            it("picture", "prop", "prop.png"), it("picture", "scene_angle", "ang.png"), it("picture", "style", "sty.png"),
            it("picture", "style", "sty2.png")]


def test_picture_nine_exactly_with_seven_droppables_no_degrade():
    assert sa.allocate_slots(base() + _droppables())["status"] == "ready"      # 2 + 7 = 9


@pytest.mark.parametrize("extra_protected", range(0, 7))
def test_picture_degrade_order_style_angle_prop_costume_turnaround_secondary(extra_protected):
    protected = [it("picture", "first_frame", "ff.png")] + [it("picture", "face_lock", f"p{i}.png", True) for i in range(extra_protected)]
    a = sa.allocate_slots(base() + _droppables() + protected)
    n = 1 + extra_protected
    assert [d["ref"] for d in a["decision_log"]] == DEGRADE_ORDER[:n]
    assert a["counts"]["pictures"] == 9 and a["status"] == "degraded"
    kept = refs(a["pictures"])
    for must in ("char/hero.png", "scene/plate.png", "ff.png", *[f"p{i}.png" for i in range(extra_protected)]):
        assert must in kept


def test_same_rank_later_item_dropped_first():
    b = base() + [it("picture", "style", f"s{i}.png") for i in range(8)]   # 10 → 砍 1 個
    a = sa.allocate_slots(b)
    assert [d["ref"] for d in a["decision_log"]] == ["s7.png"]
    assert "s0.png" in refs(a["pictures"]) and "s7.png" not in refs(a["pictures"])


def test_lower_rank_dropped_before_higher_rank():
    b = base() + [it("picture", "prop", f"p{i}.png") for i in range(5)] + [it("picture", "style", "s.png")] \
        + [it("picture", "face_lock", "sec.png"), it("picture", "turnaround", "t.png"), it("picture", "costume", "c.png")]  # 11
    a = sa.allocate_slots(b)
    assert [d["role"] for d in a["decision_log"]] == ["style", "prop"]
    assert "sec.png" in refs(a["pictures"]) and "t.png" in refs(a["pictures"]) and "c.png" in refs(a["pictures"])


def test_kept_items_preserve_input_order():
    b = [it("picture", "style", "s0.png")] + base() + [it("picture", "prop", f"p{i}.png") for i in range(8)]
    a = sa.allocate_slots(b)
    assert refs(a["pictures"]) == [r for r in refs(b) if r not in {d["ref"] for d in a["decision_log"]}]


def test_video_degrade_motion_then_camera_never_beyond_three():
    b = base() + [it("video", "tail_bridge", "t.mp4"), it("video", "camera_move", "c.mp4"),
                  it("video", "motion_demo", "m.mp4"), it("video", "motion_demo", "m2.mp4")]
    a = sa.allocate_slots(b)
    assert a["counts"]["videos"] == 3 and [d["ref"] for d in a["decision_log"]] == ["m2.mp4"]
    a2 = sa.allocate_slots(b + [it("video", "camera_move", "c2.mp4"), it("video", "tail_bridge", "t2.mp4")])
    assert [d["ref"] for d in a2["decision_log"]] == ["m2.mp4", "m.mp4", "c2.mp4"]
    assert a2["counts"]["videos"] == 3 and set(refs(a2["videos"])) == {"t.mp4", "c.mp4", "t2.mp4"}


def test_audio_ambient_dropped_voice_rhythm_protected():
    b = base() + [it("audio", "ambient", "amb.wav"), it("audio", "voice", "v.wav"), it("audio", "rhythm", "r.wav"),
                  it("audio", "voice", "v2.wav")]
    a = sa.allocate_slots(b)
    assert [d["ref"] for d in a["decision_log"]] == ["amb.wav"]
    assert set(refs(a["audios"])) == {"v.wav", "r.wav", "v2.wav"}


def test_protected_overflow_audio_is_blocker_not_silent_cut():
    b = base() + [it("audio", "voice", f"v{i}.wav") for i in range(4)]
    with pytest.raises(sa.SlotError) as e:
        sa.allocate_slots(b)
    assert e.value.code == sa.SLOT_PROTECTED_OVERFLOW


def test_protected_overflow_pictures_is_blocker():
    b = [it("picture", "face_lock", f"p{i}.png", True) for i in range(9)] + [it("picture", "scene_anchor", "plate.png")]
    with pytest.raises(sa.SlotError) as e:
        sa.allocate_slots(b)
    assert e.value.code == sa.SLOT_PROTECTED_OVERFLOW


def test_exactly_nine_protected_pictures_ok():
    b = [it("picture", "face_lock", f"p{i}.png", True) for i in range(7)] + [it("picture", "scene_anchor", "plate.png"),
                                                                         it("picture", "first_frame", "ff.png"),
                                                                         it("picture", "style", "s.png")]
    a = sa.allocate_slots(b)
    assert a["counts"]["pictures"] == 9 and [d["ref"] for d in a["decision_log"]] == ["s.png"]


def test_limits_constants_are_9_3_3_and_shared_source():
    from app.services import ref2va_slot_budget as rb
    assert (rb.MAX_PICTURES, rb.MAX_VIDEOS, rb.MAX_AUDIOS) == (9, 3, 3)
    assert (sa.MAX_REFERENCE, sa.MAX_INPUT_KEYS) == (15, 18)


def test_allocate_is_deterministic_and_does_not_mutate_input():
    b = base() + [it("picture", "style", f"s{i}.png") for i in range(8)]
    snap = deepcopy(b)
    assert sa.allocate_slots(b) == sa.allocate_slots(b) and b == snap


# ------------------------------------------------------------------ slot_view／重驗
def test_slot_view_states():
    assert sa.slot_view({}) == {"status": "not_built", "allocation": None}
    assert sa.slot_view({"reference_bundle": base()})["status"] == "ready"
    over = {"reference_bundle": base() + [it("picture", "style", f"s{i}.png") for i in range(8)]}
    assert sa.slot_view(over)["status"] == "degraded"
    for bad in ([], "x", [{"kind": "picture"}], [it("picture", "style", "a.png")]):
        assert sa.slot_view({"reference_bundle": bad}) == {"status": "invalid", "allocation": None}


def test_revalidate_stored_raises_invalid_stored():
    assert sa.revalidate_stored({}) is None
    with pytest.raises(sa.SlotError) as e:
        sa.revalidate_stored({"reference_bundle": [{"kind": "picture", "role": "style", "ref": "../x"}]})
    assert e.value.code == sa.SLOT_INVALID_STORED


# ------------------------------------------------------------------ 管線
def test_pipeline_set_then_view_and_clear():
    d, v = set_shot_reference_bundle(_doc(), project_id=7, shot_id=A, items=base())
    assert v["status"] == "ready" and d["production"]["shots"][A]["reference_bundle"][0]["primary"] is True
    d2, v2 = set_shot_reference_bundle(d, project_id=7, shot_id=A, items=[])
    assert v2["status"] == "not_built" and "reference_bundle" not in d2["production"]["shots"][A]


@pytest.mark.parametrize("items,code", [
    ([it("picture", "style", "a.png")], sa.SLOT_REQUIRED_MISSING),
    ([{"kind": "x"}], sa.SLOT_BUNDLE_INVALID),
    (base() + [it("picture", "style", "char/hero.png")], sa.SLOT_DUPLICATE_REF),
    (base() + [it("audio", "voice", f"v{i}.wav") for i in range(4)], sa.SLOT_PROTECTED_OVERFLOW),
])
def test_pipeline_rejects_without_writing(items, code):
    doc = _doc()
    before = deepcopy(doc)
    with pytest.raises(ProductionPipelineError) as e:
        set_shot_reference_bundle(doc, project_id=7, shot_id=A, items=items)
    assert e.value.code == code
    assert doc["production"]["shots"] == before["production"]["shots"]


def test_pipeline_unknown_shot_fails_closed():
    with pytest.raises(ProductionPipelineError):
        set_shot_reference_bundle(_doc(), project_id=7, shot_id="shot-99", items=base())


def test_pipeline_replace_is_whole_not_merge():
    d, _ = set_shot_reference_bundle(_doc(), project_id=7, shot_id=A, items=base() + [it("picture", "prop", "p.png")])
    d, _ = set_shot_reference_bundle(d, project_id=7, shot_id=A, items=base())
    assert refs(d["production"]["shots"][A]["reference_bundle"]) == ["char/hero.png", "scene/plate.png"]


def test_pipeline_does_not_touch_other_shot_or_fields():
    d, _ = set_shot_reference_bundle(_doc(), project_id=7, shot_id=A, items=base())
    assert "reference_bundle" not in d["production"]["shots"][B]


def test_build_allocation_not_built_and_invalid_stored():
    v = build_shot_slot_allocation(_doc(), project_id=7, shot_id=A)
    assert v["status"] == "not_built" and v["allocation"] is None
    d = _doc()
    d["production"]["shots"][A]["reference_bundle"] = [it("picture", "style", "x.png")]
    with pytest.raises(ProductionPipelineError) as e:
        build_shot_slot_allocation(d, project_id=7, shot_id=A)
    assert e.value.code == sa.SLOT_INVALID_STORED


def test_build_allocation_is_read_only():
    d, _ = set_shot_reference_bundle(_doc(), project_id=7, shot_id=A, items=base())
    snap = deepcopy(d)
    build_shot_slot_allocation(d, project_id=7, shot_id=A)
    assert d == snap


# ------------------------------------------------------------------ 路由
class FakeDB:
    def __init__(self, document, version=4):
        self.row = SimpleNamespace(id=11, project_id=7, document=document, document_version=version)
        self.cas_fail = False

    async def scalar(self, stmt):
        from sqlalchemy.sql.dml import Update as SAUpdate

        if isinstance(stmt, SAUpdate):
            if self.cas_fail:
                return None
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


def test_route_put_get_flow_and_version_bump(client):
    c, db = client
    r = c.put(_url(f"shots/{A}/reference-bundle"), json={"items": base(), "expected_document_version": 4})
    assert r.status_code == 200 and r.json()["status"] == "ready" and r.json()["document_version"] == 5, r.text
    g = c.get(_url(f"shots/{A}/slots"))
    assert g.status_code == 200 and g.json()["status"] == "ready" and g.json()["allocation"]["counts"]["pictures"] == 2
    assert g.json()["document_version"] == 5


def test_route_get_not_built_is_honest_200(client):
    c, _ = client
    g = c.get(_url(f"shots/{A}/slots"))
    assert g.status_code == 200 and g.json()["status"] == "not_built"


def test_route_invalid_writes_are_422_and_do_not_write(client):
    c, db = client
    before = deepcopy(db.row.document)
    for items, code in (([it("picture", "style", "a.png")], sa.SLOT_REQUIRED_MISSING),
                        ([{"kind": "x"}], sa.SLOT_BUNDLE_INVALID),
                        (base() + [it("picture", "style", "char/hero.png")], sa.SLOT_DUPLICATE_REF),
                        (base() + [it("audio", "voice", f"v{i}.wav") for i in range(4)], sa.SLOT_PROTECTED_OVERFLOW)):
        r = c.put(_url(f"shots/{A}/reference-bundle"), json={"items": items})
        assert r.status_code == 422 and r.json()["detail"]["code"] == code, r.text
    assert db.row.document == before and db.row.document_version == 4


def test_route_stale_expected_version_is_409(client):
    c, db = client
    r = c.put(_url(f"shots/{A}/reference-bundle"), json={"items": base(), "expected_document_version": 3})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CANVAS_VERSION_CONFLICT"
    assert db.row.document_version == 4 and "reference_bundle" not in db.row.document["production"]["shots"][A]


def test_route_cas_loss_is_409(client):
    c, db = client
    db.cas_fail = True
    r = c.put(_url(f"shots/{A}/reference-bundle"), json={"items": base()})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "CANVAS_VERSION_CONFLICT"


def test_route_extra_body_field_forbidden_and_unknown_shot(client):
    c, _ = client
    assert c.put(_url(f"shots/{A}/reference-bundle"), json={"items": base(), "zzz": 1}).status_code == 422
    r = c.put(_url("shots/shot-99/reference-bundle"), json={"items": base()})
    assert r.status_code >= 400 and r.status_code != 500


def test_route_get_corrupted_stored_is_409(client):
    c, db = client
    db.row.document["production"]["shots"][A]["reference_bundle"] = [{"kind": "picture", "role": "style", "ref": "../x"}]
    r = c.get(_url(f"shots/{A}/slots"))
    assert r.status_code == 409 and r.json()["detail"]["code"] == sa.SLOT_INVALID_STORED


def test_route_degraded_returns_decision_log(client):
    c, _ = client
    items = base() + [it("picture", "style", f"s{i}.png") for i in range(8)]
    r = c.put(_url(f"shots/{A}/reference-bundle"), json={"items": items})
    assert r.status_code == 200 and r.json()["status"] == "degraded"
    g = c.get(_url(f"shots/{A}/slots")).json()
    assert [d["ref"] for d in g["allocation"]["decision_log"]] == ["s7.png"]


def test_production_view_exposes_reference_slots():
    d, _ = set_shot_reference_bundle(_doc(), project_id=7, shot_id=A, items=base())
    v = pr.production_view(d, 5)["shots"]
    assert v[A]["reference_slots"]["status"] == "ready" and v[A]["reference_slots"]["allocation"]["counts"]["pictures"] == 2
    assert v[B]["reference_slots"] == {"status": "not_built", "allocation": None}
    d["production"]["shots"][B]["reference_bundle"] = "garbage"
    assert pr.production_view(d, 5)["shots"][B]["reference_slots"]["status"] == "invalid"


def test_slot_module_has_no_io_or_process_imports():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(sa))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not (names & {"os", "subprocess", "socket", "requests", "httpx", "pathlib", "shutil"}), names
