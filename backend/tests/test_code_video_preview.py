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
