from test_director_planning import workspace

from app.services.blocking.director_planning import compile_director_plan, draft_director_plan


def test_rationale_has_specific_camera_treatment():
    plan = draft_director_plan(workspace()).plan
    assert "建立鏡" in plan.shots[0].rationale.text
    assert "？" not in plan.shots[0].rationale.text


def test_grounded_entrance_writes_three_actor_keys():
    data = workspace()
    data["director_source"]["evidence"]["e3"]["requires_actor_motion"] = True
    data["director_source"]["cues"]["s3"]["entrance"] = {
        "actor_id": "lin", "start_frame": 0, "arrival_frame": 12,
        "origin": [-1.0, 0.0, -90.0],
    }
    src = data["director_source"]
    src["anchors"]["hall"].update(left=[0, 0, 0], right=[1, 0, 0])
    for cue in src["cues"].values():
        cue.update(anchor_a="left", anchor_b="right")
    spec, _ = compile_director_plan(draft_director_plan(data))
    path = next(c["path"] for c in spec["characters"] if c["id"] == "lin")
    keys = {key["frame"]: key["position"] for key in path}
    assert keys[96] == [-1, 0]
    assert keys[108] == keys[143] == [0, 0]
