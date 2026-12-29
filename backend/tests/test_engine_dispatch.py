"""POST /api/engine-selector/render 契約測試（CPU；runner 以 python 樁取代，不需 node、不跑真渲染）。"""
from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.deps import get_current_user
from app.services import engine_selector_client as esc

CODES = list(esc.ERROR_CODES)
OUT = {"rendered_path": "out/x.mp4", "codec": "h264", "width": 1280, "height": 720, "fps": 30,
       "frame_count": 90, "duration_sec": 3, "sha256": "a" * 64}
SECRET = "C:\\Users\\Frankie\\secret TOKEN=abc123"
RUNNER = textwrap.dedent('''
    import json, os, sys, time
    a = sys.argv[1:]
    inp = json.load(open(a[a.index("--input") + 1], encoding="utf-8"))
    man = json.load(open(a[a.index("--manifest") + 1], encoding="utf-8"))
    with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"argv": a, "cwd": os.getcwd(), "input": inp, "engine": man["engine"]["id"]}) + "\\n")
    s = inp.get("scenario", "ok")
    if s == "ok":
        print(json.dumps({"ok": True, "engine_id": man["engine"]["id"], "engine_version": man["engine"]["version"], "output_contract": %r}))
    elif s.startswith("code:"):
        print(json.dumps({"ok": False, "code": s[5:], "fallback": inp.get("fallback"), "message": %r})); sys.exit(2)
    elif s == "garbage": print("not json " + %r)
    elif s == "died": print(%r, file=sys.stderr); sys.exit(139)
    elif s == "hang": time.sleep(30)
''') % (OUT, SECRET, SECRET, SECRET)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    runner = tmp_path / "runner.py"
    runner.write_text(RUNNER, encoding="utf-8", newline="\n")
    root = tmp_path / "root"
    (root / "engines" / "remotion").mkdir(parents=True)
    (root / "engines" / "remotion" / "manifest.json").write_text(
        json.dumps({"schema_version": 1, "engine": {"id": "remotion", "version": "4.0.551"}}), encoding="utf-8")
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("STUB_LOG", str(log))
    monkeypatch.setenv(esc.ROOT_ENV, str(root))
    monkeypatch.setenv(esc.CMD_ENV, json.dumps([sys.executable, "-B", str(runner)]))
    monkeypatch.setenv("FILMPRINT_ENGINE_TIMEOUT_SEC", "20")
    return type("E", (), {"root": root, "log": log, "tmp": tmp_path})


def calls(env):
    return [json.loads(x) for x in env.log.read_text(encoding="utf-8").splitlines()] if env.log.exists() else []


def app(user=True):
    from app.api import engine_selector as route
    a = FastAPI()
    a.include_router(route.router, prefix="/api")
    if user:
        a.dependency_overrides[get_current_user] = lambda: object()
    return a


async def post(body, user=True):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(user)), base_url="http://t") as c:
        return await c.post("/api/engine-selector/render", json=body)


def inp(**kw):
    return {"engine_id": "remotion", "input": {"scene_id": "S", **kw}}


@pytest.mark.asyncio
async def test_success_returns_ok_envelope(env):
    r = await post(inp(scenario="ok"))
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True and j["code"] is None and j["fallback"] is None
    assert j["engine_id"] == "remotion" and j["engine_version"] == "4.0.551"
    assert sorted(j["output_contract"]) == sorted(esc.OUTPUT_KEYS)


@pytest.mark.asyncio
@pytest.mark.parametrize("code", CODES)
async def test_each_stable_code_is_reported_not_raised(env, code):
    r = await post(inp(scenario=f"code:{code}"))
    assert r.status_code == 200
    assert r.json() == {"ok": False, "code": code, "fallback": None}
    for leak in ("secret", "TOKEN", "abc123", "Frankie"):
        assert leak not in r.text


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["BOOM", "engine_unavailable", "", "NO_LOCKED_IMAGE"])
async def test_unknown_codes_degrade_to_unavailable(env, code):
    r = await post(inp(scenario=f"code:{code}"))
    assert r.json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None}


@pytest.mark.asyncio
async def test_fallback_hint_is_passed_only_for_unavailable_and_known_engines(env):
    r = await post(inp(scenario="code:ENGINE_UNAVAILABLE", fallback="motion_canvas"))
    assert r.json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": "motion_canvas"}
    r = await post(inp(scenario="code:ENGINE_UNAVAILABLE", fallback="blender"))
    assert r.json()["fallback"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["garbage", "died"])
async def test_bad_output_and_dead_process_degrade_without_leak(env, scenario):
    r = await post(inp(scenario=scenario))
    assert r.status_code == 200 and r.json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None}
    assert "secret" not in r.text and "TOKEN" not in r.text


@pytest.mark.asyncio
async def test_timeout_degrades_to_unavailable(env, monkeypatch):
    import time

    monkeypatch.setenv("FILMPRINT_ENGINE_TIMEOUT_SEC", "1")
    t0 = time.monotonic()
    r = await post(inp(scenario="hang"))
    assert r.status_code == 200 and r.json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None}
    assert time.monotonic() - t0 < 15  # the stub sleeps 30s: the configured timeout, not the child, ended it


@pytest.mark.asyncio
async def test_bad_timeout_setting_is_clamped_not_fatal(env, monkeypatch):
    for bad in ("abc", "-5", "0", "999999"):
        monkeypatch.setenv("FILMPRINT_ENGINE_TIMEOUT_SEC", bad)
        r = await post(inp(scenario="ok"))
        assert r.json()["ok"] is True


@pytest.mark.asyncio
async def test_requires_login(env):
    r = await post(inp(scenario="ok"), user=False)
    assert r.status_code in (401, 403) and calls(env) == []


@pytest.mark.asyncio
async def test_unknown_engine_id_never_starts_a_process(env):
    for eid in ("blender", "Remotion", "__proto__", "x" * 32):
        r = await post({"engine_id": eid, "input": {}})
        assert r.status_code == 200 and r.json() == {"ok": False, "code": "ENGINE_NOT_REGISTERED", "fallback": None}, eid
    assert calls(env) == []


@pytest.mark.asyncio
async def test_motion_canvas_without_manifest_file_is_unavailable(env):
    r = await post({"engine_id": "motion_canvas", "input": {}})
    assert r.json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None} and calls(env) == []


@pytest.mark.asyncio
async def test_request_shape_is_validated(env):
    bad = [{"engine_id": "", "input": {}}, {"engine_id": "x" * 33, "input": {}}, {"engine_id": "remotion"},
           {"engine_id": "remotion", "input": []}, {"engine_id": "remotion", "input": "s"},
           {"engine_id": 5, "input": {}},
           {"engine_id": "remotion", "input": {"pad": "x" * 70000}},
           {"engine_id": "remotion", "input": {}, "output_path": "out/evil.mp4"},
           {"engine_id": "remotion", "input": {}, "command": ["calc"]},
           {"engine_id": "remotion", "input": {}, "manifest": {"engine": {"id": "x"}}}]
    for body in bad:
        assert (await post(body)).status_code == 422, str(body)[:60]
    assert calls(env) == []


@pytest.mark.asyncio
async def test_server_fixes_output_path_cwd_and_manifest(env):
    await post(inp(scenario="ok", outputPath="../../evil.mp4"))
    await post(inp(scenario="ok"))
    c = calls(env)
    assert len(c) == 2
    outs = []
    for call in c:
        a = call["argv"]
        assert a.count("--output-path") == 1
        rel = a[a.index("--output-path") + 1]
        assert __import__("re").fullmatch(r"out/[0-9a-f]{32}\.mp4", rel), rel
        outs.append(rel)
        assert Path(call["cwd"]).resolve() == env.root.resolve()
        assert call["engine"] == "remotion"
    assert outs[0] != outs[1]
    assert c[0]["input"]["outputPath"] == "../../evil.mp4"  # user text is only render input, never a flag


@pytest.mark.asyncio
async def test_not_configured_is_unavailable_without_launching(env, monkeypatch):
    monkeypatch.delenv(esc.CMD_ENV)
    assert (await post(inp(scenario="ok"))).json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None}
    monkeypatch.setenv(esc.CMD_ENV, json.dumps([sys.executable]))
    monkeypatch.delenv(esc.ROOT_ENV)
    assert (await post(inp(scenario="ok"))).json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None}
    assert calls(env) == []


@pytest.mark.asyncio
async def test_corrupt_manifest_file_is_unavailable(env):
    (env.root / "engines" / "remotion" / "manifest.json").write_text("{bad", encoding="utf-8")
    assert (await post(inp(scenario="ok"))).json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None}
    assert calls(env) == []


@pytest.mark.asyncio
async def test_responses_never_contain_local_paths(env):
    for sc in ("ok", "code:INPUT_INVALID", "garbage", "died"):
        r = await post(inp(scenario=sc))
        assert str(env.tmp) not in r.text and "runner.py" not in r.text and sys.executable not in r.text


@pytest.mark.asyncio
async def test_unexpected_exception_is_degraded_and_never_leaks(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError(SECRET)
    monkeypatch.setattr(esc, "run_selector", boom)
    r = await post(inp(scenario="ok"))
    assert r.status_code == 200 and r.json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None}
    assert "secret" not in r.text and "TOKEN" not in r.text


@pytest.mark.asyncio
async def test_director_desk_shot_input_shape_three_states(env):
    base_input = {"shot_id": 10, "shot_no": 1, "prompt": "scene 1", "duration_sec": 5, "ratio": "16:9", "resolution": "480p"}
    r_ok = await post({"engine_id": "remotion", "input": {**base_input, "scenario": "ok"}})
    assert r_ok.status_code == 200 and r_ok.json()["ok"] is True and r_ok.json()["code"] is None and r_ok.json()["fallback"] is None
    r_deg = await post({"engine_id": "remotion", "input": {**base_input, "scenario": "code:ENGINE_UNAVAILABLE", "fallback": "motion_canvas"}})
    assert r_deg.status_code == 200 and r_deg.json() == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": "motion_canvas"}
    r_err = await post({"engine_id": "remotion", "input": {**base_input, "scenario": "code:INPUT_INVALID"}})
    assert r_err.status_code == 200 and r_err.json() == {"ok": False, "code": "INPUT_INVALID", "fallback": None}
