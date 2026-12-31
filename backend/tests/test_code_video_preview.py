import json
import os
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api import engine_selector as route
from app.deps import get_current_user


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["published", "outside", "motion"])
async def test_render_preview_is_served_only_from_engine_workspace(tmp_path, monkeypatch, kind):
    root = tmp_path / "engine"
    root.mkdir()
    monkeypatch.setenv("FILMPRINT_MOTION_CANVAS_PROJECT_ROOT", str(root))
    for name in ("montage/build.mjs", "montage/lib.mjs", "src/main.ts"):
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
    static = tmp_path / "static"
    static.mkdir()
    monkeypatch.setattr(route, "STATIC_ROOT", static, raising=False)
    monkeypatch.setenv(route.client.ROOT_ENV, str(root))
    monkeypatch.setattr(route.client, "command_from_env", lambda: ["fake"])
    monkeypatch.setattr(route, "_load_manifest", lambda *_: {})
    data = b"local preview bytes"

    def render(_manifest, _input, *, command, cwd, **_kw):
        rel = command[command.index("--output-path") + 1]
        source = Path(cwd) / rel
        if kind == "outside":
            source = tmp_path / "secret.mp4"
            rel = os.path.relpath(source, cwd)
        if kind == "motion":
            source = Path(command[command.index("--output-root") + 1]) / "motion-canvas-test/rendered/master.mp4"
            rel = str(source)
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)
        return {"engine_id": "motion_canvas" if kind == "motion" else "remotion", "engine_version": "1.0.0",
                "output_contract": {**dict.fromkeys(route.client.OUTPUT_KEYS, 1), "rendered_path": rel}}

    monkeypatch.setattr(route.client, "run_selector", render)
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    app.mount("/static", StaticFiles(directory=static))
    app.dependency_overrides[get_current_user] = lambda: object()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
        response = await client.post("/api/engine-selector/render", json={
            "engine_id": "motion_canvas" if kind == "motion" else "remotion", "input": {},
        })
        result = response.json()
        assert result["ok"] is True
        assert set(result["output_contract"]) == set(route.client.OUTPUT_KEYS)
        if kind == "outside":
            assert "preview_url" not in result
            assert list(static.rglob("*.mp4")) == []
        else:
            url = result["preview_url"]
            assert url.startswith("/static/generated/code_video/")
            video = await client.get(url)
            assert video.status_code == 200
            assert video.content == data
            assert (static / url.removeprefix("/static/")).read_bytes() == data

def test_frontend_code_video_node_contracts():
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    result = subprocess.run(
        ["node", "--test", "tests/codeVideoWorkbench.test.mjs", "tests/episodeIntegrity.test.mjs"],
        cwd=frontend, capture_output=True, text=True, encoding="utf8", timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr

@pytest.mark.asyncio
async def test_motion_project_or_schema_missing_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv(route.client.ROOT_ENV, str(tmp_path))
    monkeypatch.setenv("FILMPRINT_MOTION_CANVAS_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(route.client, "command_from_env", lambda: ["fake"])
    manifests = tmp_path / "engines"
    remotion = manifests / "remotion" / "manifest.json"
    remotion.parent.mkdir(parents=True)
    remotion.write_text(json.dumps({"engine": {"id": "remotion", "version": "1"}}), encoding="utf8")
    schema = manifests / "motioncanvas" / "manifest.schema.json"
    schema.parent.mkdir()
    schema.write_text(json.dumps({"$defs": {"motion_canvas": {"properties": {
        "id": {"const": "motion_canvas"}, "version": {"const": "1"},
    }}}}), encoding="utf8")
    monkeypatch.setattr(route.client, "run_selector", lambda *a, **kw: pytest.fail("must not dispatch"))
    for name in ("montage/build.mjs", "src/main.ts"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
    for missing in ("montage/lib.mjs", "src/main.ts"):
        (tmp_path / missing).unlink(missing_ok=True)
        result = await route.list_available_engines(object())
        assert [entry["available"] for entry in result["engines"]] == [True, False]
        body = route.RenderRequest(engine_id="motion_canvas", input={})
        assert route._dispatch(body) == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None}
        (tmp_path / missing).touch()

    ready = await route.list_available_engines(object())
    assert [entry["available"] for entry in ready["engines"]] == [True, True]
    schema.unlink()
    result = await route.list_available_engines(object())
    assert [entry["available"] for entry in result["engines"]] == [True, False]
    assert route._dispatch(body) == {"ok": False, "code": "ENGINE_UNAVAILABLE", "fallback": None}


@pytest.mark.parametrize("visual", ["aureole-lamp", "prism-light", "pulse-grid"])
@pytest.mark.parametrize("encode", [False, True])
def test_motion_rejects_explicit_visual_before_dispatch(tmp_path, monkeypatch, visual, encode):
    monkeypatch.setenv(route.client.ROOT_ENV, str(tmp_path))
    monkeypatch.setattr(route.client, "command_from_env", lambda: ["fake"])
    monkeypatch.setattr(route, "_load_manifest", lambda *_: {})
    monkeypatch.setattr(route, "_motion_project_ready", lambda _: True)
    monkeypatch.setattr(route.client, "run_selector", lambda *a, **kw: pytest.fail("must not dispatch"))
    props = {"script": {"scenes": [{"visual": visual}]}}
    body = route.RenderRequest(engine_id="motion_canvas", input={
        "props_json": json.dumps(props) if encode else props,
    })
    assert route._dispatch(body) == {"ok": False, "code": "INPUT_INVALID", "fallback": None}
    assert not (tmp_path / "out").exists()
