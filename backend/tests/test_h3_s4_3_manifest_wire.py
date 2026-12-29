"""Studio task routing through the existing FL2VA workflow and audit log."""
from types import SimpleNamespace

import pytest

from app.services import fl2va_dispatch as dispatch
from app.services import fl2va_workflow_call as workflow
from app.services import studio_generation as studio
from app.services.fl2va_route_log import RouteLog
from tests.test_fl2va_dispatch_wiring import SHOT, decisions, reg, row, submits  # noqa: F401


@pytest.fixture
def task_data(monkeypatch):
    params = {"fl2va_manifest_id": "m-a", "duration": "5s", "resolution": "480p",
              "ratio": "9:16", "model_id": SHOT["model_id"]}
    run = SimpleNamespace(id=3, user_id=4, kind="video", tool_id="t2v", prompt=SHOT["prompt"], params=params)
    task = SimpleNamespace(id=5, requested_by=4, payload={"run_id": 3}, result_payload=None, provider_task_id=None)
    user = SimpleNamespace(id=4)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def get(self, model, pk, **kwargs):
            return {studio.ToolRun: run, studio.TaskRun: task, studio.User: user}[model]

        async def commit(self):
            pass

    async def event(*args, **kwargs):
        pass

    async def legacy(*args, **kwargs):
        pytest.fail("manifest task must not fall back to the legacy video route")

    monkeypatch.setattr(studio, "AsyncSessionLocal", Session)
    monkeypatch.setattr(studio, "append_task_event", event)
    monkeypatch.setattr(studio, "start_video_tool", legacy)
    return task, run


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["minimax-h3-fl2va", "minimax-h3-ref2va-comfyui"])
async def test_studio_uses_registered_auto_route(task_data, reg, submits, tmp_path, monkeypatch, engine):
    task, _ = task_data
    calls, submit = submits

    async def mock_dispatch(job, **kwargs):
        return await dispatch._dispatch_internal(
            job, **kwargs, submit=submit, table=[row("preferred", engine=engine)],
        )

    monkeypatch.setattr(workflow, "dispatch_fl2va", mock_dispatch)
    log = RouteLog(tmp_path / "routes.jsonl")
    authorization = dispatch.GpuAuthorization("test-operator")
    result = await studio.execute_generation(task, fl2va_registry=reg, fl2va_authorization=authorization, fl2va_log=log)
    assert result == {"awaiting_poll": True}
    assert task.provider_task_id == "local-video-task-1"
    assert calls[0]["shot"] == SHOT
    assert log.query(manifest_id="m-a", engine=engine)[0]["route_id"] == "preferred"
    await studio.execute_generation(task)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_payload_cannot_grant_gpu_or_fall_back(task_data, reg, tmp_path):
    task, run = task_data
    run.params["gpu_authorized"] = True
    log = RouteLog(tmp_path / "routes.jsonl")
    with pytest.raises(dispatch.Fl2vaDispatchError, match="GpuAuthorization"):
        await studio.execute_generation(task, fl2va_registry=reg, fl2va_log=log)
    assert task.provider_task_id is None
    assert log.query(outcome="REFUSED")[0]["cause"] == "GPU_NOT_ENABLED"
