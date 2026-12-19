"""KNIFE 01-A Shot Contract tests (skeleton interface test)."""


def test_shot_contract_importable():
    from app.director_core.contract import ShotContract

    assert ShotContract is not None


def test_required_fields_present():
    from app.director_core.contract import ShotContract

    fields = ShotContract.model_fields
    assert {"shot_id", "project_id", "director_mode", "revision"} <= set(fields)
