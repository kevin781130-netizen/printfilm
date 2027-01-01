from test_director_planning import workspace

from app.services.blocking.director_planning import compile_director_plan, draft_director_plan


def test_rationale_has_specific_camera_treatment():
    plan = draft_director_plan(workspace()).plan
    assert "建立鏡" in plan.shots[0].rationale.text
    assert "？" not in plan.shots[0].rationale.text

