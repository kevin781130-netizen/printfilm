import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.api import blocking
from app.services.blocking import blender_blocking_script as blender
from app.services.blocking.director_planning import (
    DirectorPlanError, compile_director_plan, draft_director_plan,
    plan_confirmation_digest, validate_director_plan,
)
from app.services.blocking.schema import BlockingSpecError, validate_spec


def workspace():
    goals = ["establish", "react", "escalate"]
    texts = ["門燈亮起", "林望向門", "林捏住票根"]
    source = {
        "blocks": {}, "beats": {}, "evidence": {}, "cues": {},
        "anchors": {"hall": {"door": [0, 0, 1.5]}},
        "cast_positions": {"hall": {"lin": [0, 0, -90], "wu": [1, 0, 90]}},
    }
    shots = []
    for i, (goal, quote) in enumerate(zip(goals, texts), 1):
        sid, bid, eid = f"s{i}", f"b{i}", f"e{i}"
        target = "door" if i == 1 else "lin"
        source["blocks"][bid] = quote
        source["beats"][bid] = "hall"
        source["evidence"][eid] = {"scene_id": "hall", "beat_id": bid, "block_id": bid,
                                   "start": 0, "end": len(quote.encode()), "quote": quote,
                                   "targets": [target]}
        source["cues"][sid] = {"beat_id": bid, "goal": goal, "evidence_id": eid, "target_id": target,
                               "observable_change": quote, "frame_in_shot": 10,
                               "character_ids": ["lin", "wu"], "primary": True,
                               "axis_id": "hall-line", "anchor_a": "lin", "anchor_b": "wu", "expected_side": -1}
        shots.append({"id": sid, "shot_no": i, "duration_s": 2.0})
    return {"director_source": source, "shots": shots, "cast": [{"id": "lin"}, {"id": "wu"}]}


def test_three_beats_emit_grounded_decisions_and_cut_frames():
    ws = workspace()
    plan = draft_director_plan(ws)
    spec, stages = compile_director_plan(plan)
    assert spec == validate_spec(json.loads(json.dumps(spec)))
    assert spec == compile_director_plan(draft_director_plan(deepcopy(ws)))[0]
    assert [(s["start_frame"], s["end_frame"]) for s in stages] == [(0,47),(48,95),(96,143)]
    assert [s["shot_size"] for s in stages] == ["wide", "close_up", "medium"]
    assert [s["beat_intent"]["pace"] for s in stages] == ["steady", "hold", "accelerate"]
    assert "林捏住票根" in stages[2]["rationale"]["text"]
    assert [s["camera_move"]["kind"] for s in stages] == ["static", "static", "dolly_in"]
    assert compile_director_plan(plan, ["s2"])[1][0]["start_frame"] == 0
    with pytest.raises(DirectorPlanError, match="DIRECTOR_SHOT_SELECTION"):
        compile_director_plan(plan, ["s1", "s3"])


@pytest.mark.parametrize("defect, code", [
    ("missing", "DIRECTOR_PLAN_INVALID"), ("evidence", "DIRECTOR_EVIDENCE"),
    ("reason", "DIRECTOR_REASON_UNGROUNDED"), ("beat", "DIRECTOR_BEAT_COVERAGE"),
    ("stale", "DIRECTOR_PLAN_STALE"), ("framing", "DIRECTOR_FRAMING"),
    ("time", "DIRECTOR_TIMING"), ("axis", "DIRECTOR_AXIS"),
    ("motion", "DIRECTOR_UNSUPPORTED"), ("speech", "DIRECTOR_TIMING"),
    ("axis_flip", "DIRECTOR_AXIS"), ("cross_without_evidence", "DIRECTOR_AXIS"),
])
def test_fail_closed(defect, code):
    ws = workspace()
    decisions = draft_director_plan(ws).plan.model_dump()["shots"]
    first = decisions[0]
    if defect == "missing": first.pop("rationale")
    if defect == "evidence": ws["director_source"]["evidence"]["e1"]["start"] = 1
    if defect == "reason": first["rationale"]["text"] = "Make it cinematic"
    if defect == "beat": first["primary"] = False
    if defect == "framing": first["shot_size"] = "extreme_close_up"
    if defect == "time": first["emphasis_point"]["frame_in_shot"] = 48
    if defect == "axis": first["camera_start"][1] *= -1; first["camera_end"][1] *= -1
    if defect == "motion": ws["director_source"]["evidence"]["e1"]["requires_actor_motion"] = True
    if defect == "speech": ws["dialogues"] = {"s1": [{"text": "A long line"}]}
    if defect == "axis_flip":
        first["axis_rule"]["anchor_a"], first["axis_rule"]["anchor_b"] = "wu", "lin"
        first["axis_rule"]["expected_side"] = 1
    if defect == "cross_without_evidence":
        first["axis_rule"]["mode"] = "cross"
    with pytest.raises(DirectorPlanError, match=code):
        if defect == "stale":
            ws["director_plan"] = draft_director_plan(ws).plan.model_dump()
            ws["director_source"]["blocks"]["b1"] += " edited"
            validate_director_plan(ws)
        else:
            compile_director_plan(draft_director_plan(ws, decisions))


def test_declared_visible_cross_requires_whitebox():
    ws = workspace()
    decisions = draft_director_plan(ws).plan.model_dump()["shots"]
    crossing = decisions[-1]
    crossing["camera_start"] = [-4.0, -2.0, 1.5]
    crossing["camera_end"] = [-4.0, 2.0, 1.5]
    crossing["camera_move"].update(kind="track", direction="forward", amount=4.0)
    crossing["axis_rule"].update(mode="cross", expected_side=1, transition_evidence_id="e3")
    crossing["blocking"] = "whitebox"
    spec, _ = compile_director_plan(draft_director_plan(ws, decisions))
    assert spec["camera"]["path"][-1]["position"][1] == 2.0
    crossing["blocking"] = "skip"
    with pytest.raises(DirectorPlanError, match="DIRECTOR_WHITEBOX_REQUIRED"):
        compile_director_plan(draft_director_plan(ws, decisions))


def test_real_cross_without_transition_evidence_is_rejected():
    # W4625: A-type counterexample (Solar W4615 F2) — geometry really crosses the axis + mode cross,
    # but without transition evidence: must be rejected by _axis_check's cross-transition requirement (DIRECTOR_AXIS);
    # with e3 it must pass. The old cross_without_evidence param only changes mode without creating geometry crossing,
    # it gets blocked by the geometry branch, can't kill the "delete transition requirement" mutation (M2) —
    # this test supplements both the negative and positive halves of a real axis crossing.
    ws = workspace()
    decisions = draft_director_plan(ws).plan.model_dump()["shots"]
    crossing = decisions[-1]
    crossing["camera_start"] = [-4.0, -2.0, 1.5]
    crossing["camera_end"] = [-4.0, 2.0, 1.5]
    crossing["camera_move"].update(kind="track", direction="forward", amount=4.0)
    crossing["axis_rule"].update(mode="cross", expected_side=1, transition_evidence_id=None)
    crossing["blocking"] = "whitebox"
    with pytest.raises(DirectorPlanError, match="DIRECTOR_AXIS"):
        compile_director_plan(draft_director_plan(ws, decisions))
    crossing["axis_rule"]["transition_evidence_id"] = "e3"
    spec, _ = compile_director_plan(draft_director_plan(ws, decisions))
    assert spec["camera"]["path"][-1]["position"][1] == 2.0



def test_schema_guards_lens_cut_cover():
    spec, _ = compile_director_plan(draft_director_plan(workspace()))
    spec["direction"]["shots"][1]["start_frame"] += 1
    with pytest.raises(BlockingSpecError, match="INVALID_DIRECTION"):
        validate_spec(spec)


class Animatable:
    def __init__(self):
        self.points = []
        curves = [SimpleNamespace(keyframe_points=self.points, update=lambda: None)]
        self.animation_data = SimpleNamespace(action=SimpleNamespace(fcurves=curves))

    def keyframe_insert(self, data_path, frame):
        self.points.append(SimpleNamespace(co=(frame, 0), path=data_path, value=getattr(self, data_path)))


def test_blender_camera_uses_per_shot_lens_hard_cut_and_move_without_rendering():
    ws = workspace()
    decisions = draft_director_plan(ws).plan.model_dump()["shots"]
    decisions[1]["lens_mm"] = 50
    decisions[2]["camera_move"]["start_frame_offset"] = 12
    spec, _ = compile_director_plan(draft_director_plan(ws, decisions))
    camera, lens = Animatable(), Animatable()
    blender._animate_camera(camera, lens, spec, tuple)
    assert [(p.co[0], p.value, p.interpolation) for p in lens.points] == [
        (1, 35, "CONSTANT"), (49, 50, "CONSTANT"), (97, 35, "CONSTANT")]
    locations = {p.co[0]: p for p in camera.points if p.path == "location"}
    assert locations[48].interpolation == locations[96].interpolation == "CONSTANT"
    assert locations[97].value == locations[109].value
    assert locations[109].interpolation == "LINEAR"
    assert locations[144].value != locations[109].value


@pytest.mark.asyncio
async def test_api_draft_then_confirmed_compile_and_failures_never_render(monkeypatch):
    ws = workspace()
    monkeypatch.setattr(blocking.director_state, "load_workspace", lambda *_: ws)
    calls = []
    runner = SimpleNamespace(create_preview=lambda pid, spec: calls.append((pid, spec)) or {"spec": spec})
    app = FastAPI()
    app.include_router(blocking.router)
    app.dependency_overrides[blocking.get_owned_project_id] = lambda: 5
    app.dependency_overrides[blocking.get_service] = lambda: runner
    base = "/projects/5/blocking"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(base+"/director-plan", json={})
        assert resp.status_code == 200, resp.text
        draft = resp.json()
        assert draft["status"] == "pending_review" and not calls
        ws["director_plan"] = draft["plan"]
        for preview in (False, True):
            response = await client.post(base+"/from-shots", json={"preview": preview})
            assert response.status_code == 409 and not calls
        ws["director_review_digest"] = plan_confirmation_digest(validate_director_plan(ws).plan)
        response = await client.post(base+"/from-shots", json={"preview":False})
        assert response.status_code == 200 and not calls
        response = await client.post(base+"/from-shots", json={"preview":True})
        assert response.status_code == 200 and calls[0][1] == draft["spec"]
        ws["shots"][0]["duration_s"] = 3
        for preview in (False, True):
            response = await client.post(base+"/from-shots", json={"preview":preview})
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "DIRECTOR_PLAN_STALE"
        assert len(calls) == 1


def test_rationale_is_grounded_no_placeholder():
    # W4634 ④/F1：rationale 不得带占位符「?」，且必須引用證據原文（RED：占位時期失敗）
    ws = workspace()
    plan = draft_director_plan(ws)
    all_quotes = [ev["quote"] for ev in ws["director_source"]["evidence"].values()]
    assert len(all_quotes) == 3
    for shot in plan.plan.shots:
        text = shot.rationale.text
        assert "?" not in text, f"placeholder survived in rationale: {text!r}"
        assert any(q in text for q in all_quotes), f"rationale lacks quoted evidence: {text!r}"
        assert len(text) >= 8
