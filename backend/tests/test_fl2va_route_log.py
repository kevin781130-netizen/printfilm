"""S4-3b: route decision log (write + query) and the manifest-routed workflow call layer."""
from __future__ import annotations

import ast
import asyncio
import json
from functools import partial
from pathlib import Path

import pytest

from app.services import fl2va_dispatch as d
from app.services import fl2va_route_log as rl
from app.services import fl2va_workflow_call as wc
from app.services.fl2va_manifest import Fl2vaManifestRegistry
from tests.test_fl2va_dispatch_wiring import SHOT, row, submits  # noqa: F401  (fixtures)
from tests.test_fl2va_dispatch_wiring import decisions, mref, reg, CLEARED  # noqa: F401

APP = Path(__file__).resolve().parents[1] / "app"
AUTH = d.GpuAuthorization(granted_by="test:user")
OK = {"manifest_id": "m-a", "outcome": "SUBMITTED", "route_id": "r1", "engine": "minimax-h3-fl2va",
      "channel_id": "local-video", "est_cost": 1.5, "basis": "ESTIMATED", "data_source": "MOCK", "task_id": "t-1"}
REFUSED = {"manifest_id": "m-a", "outcome": "REFUSED", "stage": "route", "cause": "NO_ELIGIBLE_ROUTE", "retry_safe": True}


def clock():
    return "2026-12-29T00:00:00Z"


@pytest.fixture
def log(tmp_path):
    return rl.RouteLog(tmp_path / "routes.jsonl", clock=clock)


# ---- log: write / query ----------------------------------------------------------------------------------
def test_append_then_query_round_trips(log):
    log.append(OK)
    log.append(REFUSED)
    rows = log.read()
    assert [r["outcome"] for r in rows] == ["SUBMITTED", "REFUSED"] and rows[0]["ts"] == "2026-12-29T00:00:00Z"
    assert log.query(outcome="REFUSED")[0]["cause"] == "NO_ELIGIBLE_ROUTE"
    assert log.query(manifest_id="m-a", engine="minimax-h3-fl2va") == [rows[0]]
    assert log.query(route_id="nope") == [] and len(log.query(limit=1)) == 1 and log.query(limit=1)[0] == rows[1]


def test_file_is_one_json_object_per_lf_line(log):
    log.append(OK)
    log.append(OK)
    raw = log.path.read_bytes()
    assert raw.count(b"\n") == 2 and b"\r" not in raw
    assert all(json.loads(line) for line in raw.splitlines())


@pytest.mark.parametrize("bad", [
    {**OK, "extra": "x"}, {**OK, "outcome": "DONE"}, {**OK, "manifest_id": ""}, {**OK, "manifest_id": "a\nb"},
    {**OK, "est_cost": float("nan")}, {**OK, "est_cost": -1}, {**OK, "est_cost": True}, {**OK, "engine": 5},
    {**OK, "engine": "x" * 129}, {k: v for k, v in OK.items() if k != "route_id"},
    {k: v for k, v in REFUSED.items() if k != "stage"}, {**REFUSED, "retry_safe": "yes"}, "not a mapping", None,
])
def test_invalid_entries_are_rejected_and_nothing_is_written(log, bad):
    with pytest.raises(rl.RouteLogError):
        log.append(bad)
    assert not log.path.exists() or log.path.read_bytes() == b""


@pytest.mark.parametrize("line", [b"{broken\n", b'{"v":1,"ts":"t","manifest_id":"m","outcome":"SUBMITTED"}\n',
                                  b'{"v":2,"ts":"t","manifest_id":"m","outcome":"REFUSED","stage":"s","cause":"c"}\n',
                                  b'{"v":1,"ts":"t","manifest_id":"m","outcome":"REFUSED","stage":"s","cause":"c","est_cost":NaN}\n',
                                  b"[1]\n", b"\xff\xfe\n"])
def test_read_fails_closed_on_any_bad_line(log, line):
    log.append(OK)
    with open(log.path, "ab") as f:
        f.write(line)
    for call in (log.read, log.query, log.engines):
        with pytest.raises(rl.RouteLogError, match="line 2"):
            call()


def test_unknown_stored_field_is_rejected_on_read(log):
    log.path.write_text(json.dumps({"v": 1, "ts": "t", **OK, "prompt": "leak"}) + "\n", encoding="utf-8")
    with pytest.raises(rl.RouteLogError):
        log.read()


def test_query_filter_validation(log):
    with pytest.raises(rl.RouteLogError):
        log.query(outcome="x")
    for limit in (0, -1, True, 1.5):
        with pytest.raises(rl.RouteLogError):
            log.query(limit=limit)


def test_ensure_requires_existing_parent_and_is_idempotent(tmp_path, log):
    assert log.ensure() == log.path and log.path.read_bytes() == b""
    log.append(OK)
    log.ensure()
    assert len(log.read()) == 1
    with pytest.raises(rl.RouteLogError):
        rl.RouteLog(tmp_path / "missing" / "x.jsonl").ensure()


def test_concurrent_appends_never_interleave(tmp_path):
    import threading
    lg = rl.RouteLog(tmp_path / "c.jsonl", clock=clock)
    ts = [threading.Thread(target=lambda i=i: [lg.append({**OK, "route_id": f"r{i}-{j}"}) for j in range(20)]) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(lg.read()) == 160


def test_log_never_stores_prompt_or_secrets(log):
    log.append({**OK, "task_id": "t-9"})
    assert "prompt" not in log.path.read_text(encoding="utf-8")


# ---- workflow call layer ------------------------------------------------------------------------------------
def call(reg, log, submit, table, manifest="m-a", auth=AUTH):
    disp = partial(d._dispatch_internal, submit=submit, table=table)
    return asyncio.run(wc._run_internal(manifest, SHOT, registry=reg, authorization=auth, log=log, dispatcher=disp))


def test_success_is_routed_by_manifest_and_logged(reg, log, submits):
    calls, submit = submits
    out = call(reg, log, submit, [row("r-a", manifest_id="m-a"), row("r-b", manifest_id="m-b", cost=0.1)])
    assert out["route_id"] == "r-a" and out["route_logged"] is True and len(calls) == 1
    (logged,) = log.read()
    assert (logged["manifest_id"], logged["route_id"], logged["outcome"]) == ("m-a", "r-a", "SUBMITTED")
    assert logged["engine"] == "minimax-h3-fl2va" and logged["task_id"] == "local-video-task-1"


def test_engine_switch_is_visible_in_the_log(reg, log, submits):
    calls, submit = submits
    call(reg, log, submit, [row("r-x", engine="minimax-h3-fl2va", cost=1.0), row("r-y", engine="minimax-h3-ref2va-comfyui", cost=2.0)])
    call(reg, log, submit, [row("r-x", engine="minimax-h3-fl2va", cost=1.0, available=False),
                            row("r-y", engine="minimax-h3-ref2va-comfyui", cost=2.0)])
    assert [r["engine"] for r in log.read()] == ["minimax-h3-fl2va", "minimax-h3-ref2va-comfyui"]
    assert log.engines("m-a") == ["minimax-h3-fl2va", "minimax-h3-ref2va-comfyui"]
    assert [r["channel_id"] for r in log.query(manifest_id="m-a")] == [d.ENGINE_CHANNELS["minimax-h3-fl2va"],
                                                                      d.ENGINE_CHANNELS["minimax-h3-ref2va-comfyui"]]
    assert len(calls) == 2


def test_refusals_are_logged_and_the_original_error_is_raised(reg, log, submits):
    calls, submit = submits
    with pytest.raises(d.Fl2vaDispatchError) as e:
        call(reg, log, submit, [row("r-a", manifest_id="m-b")])          # no route serves m-a
    assert e.value.cause == "ROUTE_TABLE_EMPTY" and not calls
    (r,) = log.read()
    assert (r["outcome"], r["stage"], r["cause"], r["retry_safe"]) == ("REFUSED", "route", "ROUTE_TABLE_EMPTY", True)


def test_no_gpu_authorization_is_refused_and_logged(reg, log, submits):
    calls, submit = submits
    with pytest.raises(d.Fl2vaDispatchError):
        call(reg, log, submit, [row("r-a")], auth=None)
    assert not calls and log.read()[0]["cause"] == "GPU_NOT_ENABLED"


def test_unregistered_manifest_is_refused_before_dispatch(reg, log, submits):
    calls, submit = submits
    with pytest.raises(d.Fl2vaDispatchError) as e:
        call(reg, log, submit, [row("r-a", manifest_id="ghost")], manifest="ghost")
    assert e.value.cause == "MANIFEST_NOT_REGISTERED" and not calls
    assert log.read()[0]["stage"] == "registry"


@pytest.mark.parametrize("manifest", ["", None, 5])
def test_bad_manifest_id_is_refused(reg, log, submits, manifest):
    with pytest.raises(d.Fl2vaDispatchError) as e:
        call(reg, log, submits[1], [row("r-a")], manifest=manifest)
    assert e.value.cause == "MANIFEST_ID_INVALID"


def test_bad_registry_and_bad_log_are_refused(reg, log, submits):
    disp = partial(d._dispatch_internal, submit=submits[1], table=[row("r-a")])
    with pytest.raises(d.Fl2vaDispatchError):
        asyncio.run(wc._run_internal("m-a", SHOT, registry={}, authorization=AUTH, log=log, dispatcher=disp))
    with pytest.raises(rl.RouteLogError):
        asyncio.run(wc._run_internal("m-a", SHOT, registry=reg, authorization=AUTH, log="x.log", dispatcher=disp))


def test_log_failure_after_submit_does_not_hide_the_submission(reg, tmp_path, submits, monkeypatch):
    calls, submit = submits
    lg = rl.RouteLog(tmp_path / "r.jsonl", clock=clock)
    monkeypatch.setattr(rl.RouteLog, "append", lambda self, e: (_ for _ in ()).throw(rl.RouteLogError("disk")))
    out = call(reg, lg, submit, [row("r-a")])
    assert out["task_id"] == "local-video-task-1" and out["route_logged"] is False and len(calls) == 1


def test_log_failure_on_refusal_keeps_the_original_error(reg, tmp_path, submits, monkeypatch):
    lg = rl.RouteLog(tmp_path / "r.jsonl", clock=clock)
    monkeypatch.setattr(rl.RouteLog, "append", lambda self, e: (_ for _ in ()).throw(rl.RouteLogError("disk")))
    with pytest.raises(d.Fl2vaDispatchError) as e:
        call(reg, lg, submits[1], [row("r-a", manifest_id="zz")])
    assert e.value.cause == "ROUTE_TABLE_EMPTY"


def test_unconfirmed_submit_is_logged_as_not_retry_safe(reg, log):
    async def boom(*, channel_id, decision, shot):
        raise TimeoutError("after post")
    with pytest.raises(d.Fl2vaDispatchError) as e:
        call(reg, log, boom, [row("r-a")])
    assert e.value.cause == "SUBMIT_UNCONFIRMED"
    (r,) = log.read()
    assert (r["cause"], r["retry_safe"]) == ("SUBMIT_UNCONFIRMED", False)


def test_log_file_serves_as_preflight_route_log(reg, log, submits):
    assert not log.path.exists()
    call(reg, log, submits[1], [row("r-a")])        # preflight demands route_log to exist: ensure() created it
    assert log.path.is_file()


def test_public_entry_has_no_injectable_dependencies():
    import inspect
    params = set(inspect.signature(wc.run_shot_via_manifest).parameters)
    assert params == {"manifest_id", "shot", "registry", "authorization", "log"}


def test_public_entry_refuses_mock_routes_for_real_gateway(reg, log):
    with pytest.raises(d.Fl2vaDispatchError) as e:
        asyncio.run(wc.run_shot_via_manifest("m-a", SHOT, registry=reg, authorization=AUTH, log=log))
    assert e.value.cause in ("MOCK_ROUTE_REAL_SUBMIT", "ROUTE_TABLE_EMPTY")
    assert log.read()[0]["outcome"] == "REFUSED"


def test_new_modules_import_only_whitelisted_app_modules():
    allowed = {"app.services.fl2va_dispatch", "app.services.fl2va_manifest", "app.services.fl2va_route_log"}
    for name in ("fl2va_route_log.py", "fl2va_workflow_call.py"):
        tree = ast.parse((APP / "services" / name).read_text(encoding="utf-8"))
        mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("app.")}
        assert mods <= allowed, (name, mods)
        assert not any(isinstance(n, ast.ImportFrom) and n.module == "app.services.studio_generation" for n in ast.walk(tree))


def test_multi_process_appends_never_interleave(tmp_path):
    import subprocess
    import sys
    target = tmp_path / "mp.jsonl"
    code = ("import sys\nfrom app.services.fl2va_route_log import RouteLog\nlg = RouteLog(sys.argv[1])\n"
            "for j in range(25):\n    lg.append({'manifest_id': 'm', 'outcome': 'REFUSED', 'stage': sys.argv[2], 'cause': 'c%d' % j})\n")
    procs = [subprocess.Popen([sys.executable, "-B", "-c", code, str(target), f"p{i}"], cwd=str(APP.parent)) for i in range(4)]
    assert [p.wait(timeout=60) for p in procs] == [0, 0, 0, 0]
    assert len(rl.RouteLog(target).read()) == 100


def test_null_stored_field_does_not_round_trip(log):
    line = {"v": 1, "ts": "t", **REFUSED, "engine": None}
    log.path.write_text(json.dumps(line) + "\n", encoding="utf-8")
    with pytest.raises(rl.RouteLogError, match="line 1"):
        log.read()


def test_engines_counts_only_submitted_dispatches(log):
    log.append(OK)
    log.append({**REFUSED, "engine": "minimax-h3-ref2va-comfyui"})
    assert log.engines("m-a") == ["minimax-h3-fl2va"]


# ---- W3714 P3-3: file-tail tear guard --------------------------------------------------------------------
def test_append_rejects_half_line_tear(tmp_path):
    log = rl.RouteLog(tmp_path / "routes.jsonl", clock=clock)
    log.ensure()
    with open(log.path, "ab") as f:
        f.write(b'{"partial": no closing brace')          # torn tail: not LF-terminated
    torn = log.path.read_bytes()
    with pytest.raises(rl.RouteLogError, match="does not end with a newline"):
        log.append(OK)
    assert log.path.read_bytes() == torn                   # nothing glued onto the torn line


def test_append_after_final_lf_still_succeeds(tmp_path):
    log = rl.RouteLog(tmp_path / "routes.jsonl", clock=clock)
    log.append(OK)                                          # normal LF-terminated file
    log.append(REFUSED)                                     # append must still work
    assert [r["outcome"] for r in log.read()] == ["SUBMITTED", "REFUSED"]


def test_append_to_empty_file_succeeds(tmp_path):
    log = rl.RouteLog(tmp_path / "routes.jsonl", clock=clock)
    log.ensure()                                            # 0-byte file exists
    log.append(OK)                                          # first line on an empty file is fine
    assert log.read()[0]["manifest_id"] == OK["manifest_id"]


# ---- W3714 P3-4: unregistered manifest id is never logged raw --------------------------------------------
BAD_ID = "../evil/path manifest with token=abc123"
SAFE_ID_RE = r"len\d+:sha256:[0-9a-f]{12}"


def _unregistered(tmp_path):
    log = rl.RouteLog(tmp_path / "routes.jsonl", clock=clock)
    reg = Fl2vaManifestRegistry()                            # empty registry: nothing registered

    async def never(*a, **k):
        raise AssertionError("dispatcher must not run for unregistered manifests")

    return log, reg, never


def test_unregistered_manifest_id_masked_in_log(tmp_path):
    log, reg, never = _unregistered(tmp_path)
    with pytest.raises(d.Fl2vaDispatchError) as ei:
        asyncio.run(wc._run_internal(BAD_ID, {}, registry=reg, authorization=AUTH, log=log, dispatcher=never))
    assert ei.value.cause == "MANIFEST_NOT_REGISTERED"
    rows = log.read()
    assert len(rows) == 1 and rows[0]["outcome"] == "REFUSED"
    import re as _re
    assert _re.fullmatch(SAFE_ID_RE, rows[0]["manifest_id"]), rows[0]["manifest_id"]
    text = log.path.read_text(encoding="utf-8")
    assert "token=abc123" not in text and "evil" not in text and BAD_ID not in text


def test_registered_manifest_id_still_logged_as_is(tmp_path):
    log, reg, never = _unregistered(tmp_path)
    reg._entries["m-reg"] = {"manifest_id": "m-reg"}

    result = {**OK, "manifest_id": "m-reg"}

    async def ok_dispatch(job, shot=None, registry=None, authorization=None):
        return result

    out = asyncio.run(wc._run_internal("m-reg", {}, registry=reg, authorization=AUTH, log=log, dispatcher=ok_dispatch))
    rows = log.read()
    assert rows[-1]["manifest_id"] == "m-reg" and out["route_logged"] is True
