"""fl2va_workflow_thin: the 4 route-log call sites, wired to RouteDayLog (coexists with RouteLog)."""

import asyncio
import sqlite3

import pytest

from app.services import fl2va_route_day_log, fl2va_route_log
from app.services import fl2va_workflow_thin as workflow
from app.services.fl2va_dispatch import Fl2vaDispatchError
from app.services.fl2va_manifest import Fl2vaManifestRegistry
from app.services.fl2va_route_day_log import RouteDayLog

SHOT = dict(prompt="scene", duration=4, resolution="480p", aspect_ratio="16:9", model_id="model")


def _run(log, job=None, shot=SHOT):
    return asyncio.run(workflow.dispatch_shot(job or {"job_id": "job", "manifest_id": "m"}, shot=shot,
                       registry=Fl2vaManifestRegistry(), authorization=None, route_log=log))


class _BrokenLog:
    def __init__(self, fail_on):
        self.fail_on, self.events = fail_on, []

    def append(self, job_id, event):
        if event["result"] in self.fail_on:
            raise sqlite3.OperationalError("disk gone")
        self.events.append(event)


def test_coexistence_names_do_not_collide():
    assert workflow.RouteDayLog is RouteDayLog
    assert fl2va_route_log.RouteLog is not RouteDayLog
    assert not hasattr(fl2va_route_day_log, "RouteLog")
    assert "entry" in fl2va_route_log.RouteLog.append.__code__.co_varnames


@pytest.mark.parametrize("job", [{"manifest_id": "m"}, {"job_id": "  "}, "not-a-dict"])
def test_invalid_job_id_refused_without_logging(tmp_path, job):
    log = RouteDayLog(tmp_path / "r.db")
    with pytest.raises(Fl2vaDispatchError) as caught:
        _run(log, job=job)
    assert caught.value.cause == "JOB_ID_INVALID"
    assert log.query() == []


def test_started_then_submitted_events(tmp_path, monkeypatch):
    async def ok(job, **kw):
        return {"engine": "e1", "route_id": "r1", "task_id": "t1"}

    monkeypatch.setattr(workflow, "dispatch_fl2va", ok)
    log = RouteDayLog(tmp_path / "r.db")
    _run(log)
    rows = log.query(job_id="job")
    assert [r["result"] for r in rows] == ["started", "submitted"]
    assert (rows[1]["engine_id"], rows[1]["route_id"], rows[1]["task_id"]) == ("e1", "r1", "t1")
    assert rows[0]["manifest_registered"] is False and rows[0]["gpu_grant_present"] is False


@pytest.mark.parametrize("retry_safe,result", [(True, "refused"), (False, "unconfirmed")])
def test_dispatch_refusal_recorded(tmp_path, monkeypatch, retry_safe, result):
    async def boom(job, **kw):
        raise Fl2vaDispatchError("submit", "X", "no", retry_safe=retry_safe)

    monkeypatch.setattr(workflow, "dispatch_fl2va", boom)
    log = RouteDayLog(tmp_path / "r.db")
    with pytest.raises(Fl2vaDispatchError):
        _run(log)
    last = log.query(job_id="job")[-1]
    assert (last["result"], last["stage"], last["cause"], last["retry_safe"]) == (result, "submit", "X", retry_safe)


def test_log_failure_before_dispatch_blocks_submit(monkeypatch):
    async def never(*a, **k):
        pytest.fail("dispatched without audit")

    monkeypatch.setattr(workflow, "dispatch_fl2va", never)
    with pytest.raises(Fl2vaDispatchError) as caught:
        _run(_BrokenLog({"started"}))
    assert (caught.value.stage, caught.value.cause, caught.value.retry_safe) == ("audit", "ROUTE_LOG_UNAVAILABLE", False)


def test_log_failure_after_submit_names_task(monkeypatch):
    async def ok(job, **kw):
        return {"engine": "e", "route_id": "r", "task_id": "T-42"}

    monkeypatch.setattr(workflow, "dispatch_fl2va", ok)
    with pytest.raises(Fl2vaDispatchError) as caught:
        _run(_BrokenLog({"submitted"}))
    assert caught.value.cause == "ROUTE_LOG_UNAVAILABLE" and "T-42" in str(caught.value)
    assert caught.value.retry_safe is False


def test_refusal_log_failure_keeps_original_error(monkeypatch):
    async def boom(job, **kw):
        raise Fl2vaDispatchError("route", "NO_ROUTE", "no")

    monkeypatch.setattr(workflow, "dispatch_fl2va", boom)
    with pytest.raises(Fl2vaDispatchError) as caught:
        _run(_BrokenLog({"refused"}))
    assert caught.value.cause == "NO_ROUTE"
    assert any("could not be recorded" in n for n in caught.value.__notes__)
