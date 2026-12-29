"""引擎 selector 子行程包裝＋可用引擎路由的契約測試（CPU；不跑真渲染、不需要 node，runner 以 python 樁取代）。

契約來源：STEPForge engines/engine_selector.ts（切片 3）的 8 個穩定碼；未知碼降級 ENGINE_UNAVAILABLE；
Python 端白名單解析，不轉出 runner 的原訊息／stderr／路徑。
"""
from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.services import engine_selector_client as esc

CODES = ["ENGINE_NOT_REGISTERED", "MANIFEST_INVALID", "VERSION_MISMATCH", "CAPABILITY_UNSUPPORTED",
         "INPUT_INVALID", "ENGINE_UNAVAILABLE", "OUTPUT_INCOMPLETE", "OUTPUT_MISMATCH"]
OUT = {"rendered_path": "out/x.mp4", "codec": "h264", "width": 1280, "height": 720, "fps": 30,
       "frame_count": 90, "duration_sec": 3, "sha256": "a" * 64}
MANIFEST = {"engine": {"id": "remotion", "version": "4.0.551"}}
SECRET = "C:\\Users\\Frankie\\secret\\path TOKEN=abc123"

RUNNER = textwrap.dedent('''
    import json, sys, time
    args = sys.argv[1:]
    inp = json.load(open(args[args.index("--input") + 1], encoding="utf-8"))
    man = json.load(open(args[args.index("--manifest") + 1], encoding="utf-8"))
    s = inp["scenario"]
    out = %r
    secret = %r
    if s == "ok":
        print(json.dumps({"ok": True, "engine_id": man["engine"]["id"], "engine_version": man["engine"]["version"], "output_contract": out}))
    elif s.startswith("code:"):
        print(json.dumps({"ok": False, "code": s[5:], "message": secret, "fallback": inp.get("fallback")}))
        print(secret, file=sys.stderr); sys.exit(2)
    elif s == "fail_zero_exit":
        print(json.dumps({"ok": False, "code": "INPUT_INVALID"}))
    elif s == "garbage":
        print("not json " + secret)
    elif s == "died":
        print(secret, file=sys.stderr); sys.exit(139)
    elif s == "hang":
        time.sleep(30)
    elif s == "ok_but_nonzero":
        print(json.dumps({"ok": True, "engine_id": "remotion", "engine_version": "1", "output_contract": out})); sys.exit(1)
    elif s == "bad_shape":
        print(json.dumps({"ok": True, "engine_id": "remotion", "engine_version": "1", "output_contract": {"rendered_path": "x"}}))
    elif s == "huge":
        sys.stdout.write("x" * 3_000_000)
''') % (OUT, SECRET)


@pytest.fixture()
def cmd(tmp_path):
    p = tmp_path / "runner.py"
    p.write_text(RUNNER, encoding="utf-8", newline="\n")
    return [sys.executable, "-B", str(p)]


def run(cmd, scenario, **kw):
    inp = {"scene_id": "s", "scenario": scenario, **kw.pop("inp", {})}
    return esc.run_selector(MANIFEST, inp, command=cmd, timeout_sec=kw.pop("timeout_sec", 20), **kw)


def test_success_returns_validated_envelope(cmd):
    r = run(cmd, "ok")
    assert r["engine_id"] == "remotion" and r["engine_version"] == "4.0.551"
    assert sorted(r["output_contract"]) == sorted(esc.OUTPUT_KEYS)


@pytest.mark.parametrize("code", CODES)
def test_each_stable_code_maps_to_safe_error_without_leaking(cmd, code):
    with pytest.raises(esc.EngineSelectorError) as ei:
        run(cmd, f"code:{code}")
    e = ei.value
    assert e.code == code
    assert str(e) == f"{code}: {esc.SAFE_MESSAGES[code]}"
    for leak in ("secret", "TOKEN", "abc123", "Frankie"):
        assert leak not in str(e) and leak not in repr(e) and leak not in repr(e.args)


def test_code_classes(cmd):
    for code in ("MANIFEST_INVALID", "INPUT_INVALID"):
        with pytest.raises(ValueError):
            run(cmd, f"code:{code}")
    for code in ("ENGINE_NOT_REGISTERED", "VERSION_MISMATCH", "CAPABILITY_UNSUPPORTED", "OUTPUT_INCOMPLETE", "OUTPUT_MISMATCH", "ENGINE_UNAVAILABLE"):
        with pytest.raises(esc.EngineSelectorError) as ei:
            run(cmd, f"code:{code}")
        assert not isinstance(ei.value, ValueError)


@pytest.mark.parametrize("code", ["BOOM", "engine_unavailable", "", "NO_LOCKED_IMAGE", "SUBMIT_FAILED", "__proto__", "ENGINE_UNAVAILABLE "])
def test_unknown_or_non_allowlisted_codes_degrade_to_unavailable(cmd, code):
    with pytest.raises(esc.EngineSelectorError) as ei:
        run(cmd, f"code:{code}")
    assert ei.value.code == "ENGINE_UNAVAILABLE"
    assert str(ei.value) == "ENGINE_UNAVAILABLE: engine is unavailable"


def test_non_string_code_degrades(tmp_path):
    p = tmp_path / "r.py"
    p.write_text('import json;print(json.dumps({"ok": False, "code": ["ENGINE_UNAVAILABLE"]}))', encoding="utf-8")
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {}, command=[sys.executable, "-B", str(p)], timeout_sec=20)
    assert ei.value.code == "ENGINE_UNAVAILABLE"


def test_fallback_hint_only_for_unavailable_and_only_known_engines(cmd):
    with pytest.raises(esc.EngineSelectorError) as ei:
        run(cmd, "code:ENGINE_UNAVAILABLE", inp={"fallback": "motion_canvas"})
    assert ei.value.fallback == "motion_canvas"
    for fb in ("blender", "../x", 5, None):
        with pytest.raises(esc.EngineSelectorError) as ei:
            run(cmd, "code:ENGINE_UNAVAILABLE", inp={"fallback": fb})
        assert ei.value.fallback is None
    with pytest.raises(esc.EngineSelectorError) as ei:
        run(cmd, "code:INPUT_INVALID", inp={"fallback": "remotion"})
    assert ei.value.fallback is None


def test_failure_json_with_zero_exit_is_still_a_failure(cmd):
    with pytest.raises(ValueError):
        run(cmd, "fail_zero_exit")


def test_garbage_stdout_and_died_process_are_unavailable_without_leak(cmd):
    for sc in ("garbage", "died", "bad_shape", "ok_but_nonzero", "huge"):
        with pytest.raises(esc.EngineSelectorError) as ei:
            run(cmd, sc)
        assert ei.value.code in {"ENGINE_UNAVAILABLE", "OUTPUT_INCOMPLETE"}, sc
        assert "secret" not in str(ei.value) and "TOKEN" not in repr(ei.value), sc
    with pytest.raises(esc.EngineSelectorError) as ei:
        run(cmd, "died")
    assert ei.value.kind == "died" and ei.value.retry_safe is False


def test_timeout_is_unavailable_not_retry_safe_and_kills_child(cmd):
    with pytest.raises(esc.EngineSelectorError) as ei:
        run(cmd, "hang", timeout_sec=1)
    assert ei.value.code == "ENGINE_UNAVAILABLE" and ei.value.kind == "timeout" and ei.value.retry_safe is False


def test_missing_binary_and_empty_command_are_unavailable_or_config_error(tmp_path):
    with pytest.raises(esc.EngineSelectorError) as ei:
        esc.run_selector(MANIFEST, {}, command=[str(tmp_path / "nope.exe")], timeout_sec=5)
    assert ei.value.code == "ENGINE_UNAVAILABLE" and str(tmp_path) not in str(ei.value)
    with pytest.raises(ValueError):
        esc.run_selector(MANIFEST, {}, command=[], timeout_sec=5)


def test_unconfirmed_resume_after_timeout_then_success(cmd):
    """簡報教訓：UNCONFIRMED（逾時）之後允許人工續跑，不得被前一次失敗狀態卡死。"""
    with pytest.raises(esc.EngineSelectorError):
        run(cmd, "hang", timeout_sec=1)
    assert run(cmd, "ok")["engine_id"] == "remotion"


def test_temp_files_are_removed_and_no_shell(cmd, tmp_path, monkeypatch):
    seen = {}
    import subprocess
    real = subprocess.run

    def spy(argv, **kw):
        seen["shell"] = kw.get("shell", False)
        seen["argv0"] = argv
        for i, a in enumerate(argv):
            if a in ("--manifest", "--input"):
                seen[a] = Path(argv[i + 1])
        return real(argv, **kw)
    monkeypatch.setattr(esc.subprocess, "run", spy)
    run(cmd, "ok")
    assert seen["shell"] is False and isinstance(seen["argv0"], list)
    assert not seen["--manifest"].exists() and not seen["--input"].exists()


# ---------------- 可用引擎（只讀 manifest） ----------------

def _engine_root(tmp_path, *, remotion_version="4.0.551", motion=True):
    root = tmp_path / "root"
    (root / "engines" / "remotion").mkdir(parents=True)
    (root / "engines" / "remotion" / "manifest.json").write_text(json.dumps({"engine": {"id": "remotion", "version": remotion_version}}), encoding="utf-8")
    if motion:
        (root / "engines" / "motioncanvas").mkdir()
        (root / "engines" / "motioncanvas" / "manifest.schema.json").write_text(json.dumps(
            {"$defs": {"motion_canvas": {"properties": {"id": {"const": "motion_canvas"}, "version": {"const": "3.17.2"}}}}}), encoding="utf-8")
    return root


def test_list_engines_reads_manifests_only(tmp_path):
    out = esc.list_engines(_engine_root(tmp_path))
    assert out == [{"id": "remotion", "version": "4.0.551", "available": True},
                   {"id": "motion_canvas", "version": "3.17.2", "available": True}]


def test_list_engines_missing_or_malformed_is_unavailable_never_raises(tmp_path):
    assert esc.list_engines(None) == [{"id": "remotion", "version": None, "available": False},
                                      {"id": "motion_canvas", "version": None, "available": False}]
    root = _engine_root(tmp_path, motion=False)
    (root / "engines" / "remotion" / "manifest.json").write_text("{bad", encoding="utf-8")
    assert all(not e["available"] and e["version"] is None for e in esc.list_engines(root))
    root2 = _engine_root(tmp_path / "b", remotion_version=5)
    assert esc.list_engines(root2)[0]["available"] is False


def _app(user=True):
    pytest.importorskip("jose")  # 路由依賴完整後端環境；純包裝測試不需要
    from app.api import engine_selector as route
    from app.deps import get_current_user
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    if user:
        app.dependency_overrides[get_current_user] = lambda: object()
    return app


@pytest.mark.asyncio
async def test_route_reports_engines_codes_and_never_paths(tmp_path, monkeypatch):
    root = _engine_root(tmp_path)
    monkeypatch.setenv(esc.ROOT_ENV, str(root))
    monkeypatch.setenv(esc.CMD_ENV, json.dumps([sys.executable, "x.py"]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://t") as c:
        r = await c.get("/api/engine-selector/engines")
    assert r.status_code == 200
    body = r.json()
    assert body["selector_configured"] is True
    assert [e["id"] for e in body["engines"]] == ["remotion", "motion_canvas"]
    assert body["error_codes"] == CODES
    assert set(body) == {"selector_configured", "engines", "error_codes"}
    assert all(set(e) == {"id", "version", "available"} for e in body["engines"])
    assert r.json() == body and tmp_path.name not in r.text and "python" not in r.text.lower()


@pytest.mark.asyncio
async def test_route_unconfigured_is_200_with_not_configured(monkeypatch):
    monkeypatch.delenv(esc.ROOT_ENV, raising=False)
    monkeypatch.delenv(esc.CMD_ENV, raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://t") as c:
        r = await c.get("/api/engine-selector/engines")
    assert r.status_code == 200 and r.json()["selector_configured"] is False
    assert all(e["available"] is False for e in r.json()["engines"])


@pytest.mark.asyncio
async def test_route_requires_login(monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(user=False)), base_url="http://t") as c:
        r = await c.get("/api/engine-selector/engines")
    assert r.status_code in (401, 403)


@pytest.mark.asyncio
async def test_route_rejects_bad_command_config_without_leaking(monkeypatch):
    monkeypatch.setenv(esc.CMD_ENV, "not-json C:\\secret")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://t") as c:
        r = await c.get("/api/engine-selector/engines")
    assert r.status_code == 200 and r.json()["selector_configured"] is False
    assert "secret" not in r.text


def test_router_is_registered_in_main():
    src = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")
    assert "engine_selector" in src and "include_router(_engine_selector.router" in src
