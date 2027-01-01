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

def test_prop_only_shot_keeps_explicit_prop_geometry():
    data = workspace()
    data["shots"] = data["shots"][:1]
    src = data["director_source"]
    src["beats"] = {"b1": "hall"}
    src["props"] = {"hall": {"door": {"position": [0, 0], "size_m": 0.2}}}
    src["cues"]["s1"].update(character_ids=[], axis_id=None, anchor_a=None,
                             anchor_b=None, expected_side=None)
    spec, _ = compile_director_plan(draft_director_plan(data))
    assert spec["characters"] == []
    assert spec["props"][0]["name"] == "door"

def test_multiple_scenes_restage_shared_actor_at_cut():
    data = workspace()
    src = data["director_source"]
    src["beats"]["b3"] = src["evidence"]["e3"]["scene_id"] = "entrance"
    src["cast_positions"]["entrance"] = {"lin": [1, 0, -90], "wu": [2, 0, 90]}
    src["cues"]["s3"]["character_ids"] = ["lin"]
    spec, stages = compile_director_plan(draft_director_plan(data))
    assert [stage["scene_id"] for stage in stages] == ["hall", "hall", "entrance"]
    assert stages[2]["characters"] == ["lin"] and stages[2]["start_frame"] == 96
    lin = next(c for c in spec["characters"] if c["id"] == "lin")
    points = {key["frame"]: key["position"] for key in lin["path"]}
    assert points[95] == [0, 0] and points[96] == [1, 0]
