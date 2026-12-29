import asyncio
from datetime import datetime, timezone

import pytest

from app.services import fl2va_workflow_thin as workflow
from app.services.fl2va_dispatch import Fl2vaDispatchError
from app.services.fl2va_manifest import Fl2vaManifestRegistry
from app.services.fl2va_route_day_log import RouteDayLog


def test_log_filters_job_and_utc_date(tmp_path):
    log = RouteDayLog(tmp_path / "routes.db")
    midnight = datetime(2026, 12, 29, tzinfo=timezone.utc)
    log.append("job-a", {"result": "submitted"}, at=midnight)
    log.append("job-b", {"result": "refused"}, at=midnight)
    rows = RouteDayLog(log.path).query(job_id="job-a", date=midnight.date())
    assert [(row["job_id"], row["result"]) for row in rows] == [("job-a", "submitted")]
    assert log.query(date=midnight.date().replace(day=28)) == []


def test_dispatch_records_selected_engines_and_strips_extra_fields(tmp_path, monkeypatch):
    log = RouteDayLog(tmp_path / "routes.db")
    registry = Fl2vaManifestRegistry()
    shot = dict(prompt="scene", duration=4, resolution="480p", aspect_ratio="16:9", model_id="model")
    engines = ["minimax-h3-fl2va", "minimax-h3-ref2va-comfyui"]

    async def dispatch(job, *, shot, registry, authorization):
        assert set(shot) == {"prompt", "duration", "resolution", "aspect_ratio", "model_id"}
        assert shot["duration"] == 4
        return {"engine": engines[int(job["manifest_id"])], "route_id": job["manifest_id"], "task_id": "task"}

    monkeypatch.setattr(workflow, "dispatch_fl2va", dispatch)
    for i in range(2):
        registry.register({"manifest_id": str(i), "lora_refs": []})
        result = asyncio.run(workflow.dispatch_shot({"job_id": "job", "manifest_id": str(i)},
                             shot={**shot, "extra": True}, registry=registry, authorization=None, route_log=log))
        assert result["engine"] == engines[i]

    rows = [row for row in log.query(job_id="job") if row["result"] == "submitted"]
    assert [(row["engine_id"], row["manifest_registered"], row["route_id"]) for row in rows] == [
        (engines[0], True, "0"), (engines[1], True, "1")
    ]


def test_invalid_shot_does_not_dispatch(tmp_path, monkeypatch):
    log = RouteDayLog(tmp_path / "routes.db")

    async def dispatch(*args, **kwargs):
        pytest.fail("invalid shot reached dispatch")

    monkeypatch.setattr(workflow, "dispatch_fl2va", dispatch)
    with pytest.raises(Fl2vaDispatchError) as caught:
        asyncio.run(workflow.dispatch_shot({"job_id": "job", "manifest_id": "missing"}, shot={},
                    registry=Fl2vaManifestRegistry(), authorization=None, route_log=log))
    assert caught.value.cause == "SHOT_INVALID"
    row, = log.query(job_id="job")
    assert (row["result"], row["cause"], row["manifest_registered"]) == ("refused", "SHOT_INVALID", False)
