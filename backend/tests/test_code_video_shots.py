"""W4371：程式碼影片逐鏡 API（建方案／改單鏡／靜幀／配音對時／單鏡重算）。

用假 runner 驗證：指令只走伺服器固定的 shots.mjs 子命令、路徑不可逃逸、回應只給 /static URL 不洩漏本機路徑。
真引擎串接由 Playwright 端到端另行驗證。
"""
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.api import code_video_shots as route
from app.deps import get_current_user

SEGMENTS = [
    {"title": "什麼是黑洞", "seconds": 5, "narration": "黑洞重力極強。氣體繞成吸積盤。", "visual": "accretion-disk"},
    {"title": "事件視界", "seconds": 5, "narration": "這條界線叫事件視界。越過就無法返回。", "visual": "orbits"},
]


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = tmp_path / "engine"
    (engine / "scripts").mkdir(parents=True)
    (engine / "scripts" / "shots.mjs").write_text("// fake", encoding="utf-8")
    (engine / "scripts" / "voice_sapi.py").write_text("# fake", encoding="utf-8")
    static = tmp_path / "static"
    static.mkdir()
    monkeypatch.setenv("FILMPRINT_REMOTION_PROJECT_ROOT", str(engine))
    monkeypatch.setattr(route, "STATIC_ROOT", static)
    calls = []
    scripts = []

    def fake_run(argv, cwd, timeout):
        calls.append(argv)
        cmd = argv[2] if argv[0] == "node" else "voice"
        plan = Path(argv[3] if cmd in {"split"} else argv[3 if cmd != "voice" else 3])
        if cmd == "split":
            plan = Path(argv[4])
            script = json.loads(Path(argv[3]).read_text(encoding="utf-8"))
            scripts.append(script)
            (plan / "shots").mkdir(parents=True)
            (plan / "plan.json").write_text(json.dumps({"topic": script["topic"], "order": [s["id"] for s in script["scenes"]]}), encoding="utf-8")
            return {"ok": True}
        if cmd == "show":
            plan = Path(argv[3])
            order = json.loads((plan / "plan.json").read_text(encoding="utf-8"))["order"]
            return {"ok": True, "topic": "t", "hasFull": (plan / "out" / "full.mp4").exists(),
                    "shots": [{"id": i, "title": i, "stale": True, "rendered": None, "hash": "h"} for i in order]}
        if cmd == "still":
            out = Path(argv[5]); out.parent.mkdir(parents=True, exist_ok=True); out.write_bytes(b"png")
            return {"ok": True, "frame": 30}
        if cmd == "render":
            plan = Path(argv[3]); (plan / "out").mkdir(exist_ok=True)
            only = argv[argv.index("--only") + 1] if "--only" in argv else None
            for sid in ([only] if only else ["shot-1", "shot-2"]):
                (plan / "out" / f"{sid}.mp4").write_bytes(b"v")
            (plan / "out" / "full.mp4").write_bytes(b"full")
            return {"ok": True, "rendered": [only] if only else ["shot-1", "shot-2"], "skipped": [], "full": str(plan / "out" / "full.mp4")}
        if cmd == "save":
            return {"ok": True, "scene": json.loads(Path(argv[5]).read_text(encoding="utf-8"))}
        if cmd == "voice":
            (Path(argv[3]) / "narration.wav").write_bytes(b"RIFF")
            return {"ok": True, "lines": 4, "seconds": 20.0, "fitted": [], "wav": "x", "srt": "y"}
        if cmd == "cues":
            return {"ok": True, "changed": ["shot-1"], "cues": {}}
        raise AssertionError(argv)

    monkeypatch.setattr(route, "_run_json", fake_run)
    app = FastAPI()
    app.include_router(route.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: object()
    app.state.scripts = scripts
    return app, calls, static


async def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local")


@pytest.mark.asyncio
async def test_create_plan_splits_into_per_shot_files_under_static(env):
    app, calls, static = env
    async with await _client(app) as c:
        r = (await c.post("/api/engine-selector/shots/plans", json={"topic": "黑洞是什麼", "segments": SEGMENTS})).json()
    assert r["ok"] is True and len(r["plan_id"]) == 32
    assert [s["id"] for s in r["shots"]] == ["shot-1", "shot-2"]
    split = next(a for a in calls if a[2] == "split")
    script = app.state.scripts[0]
    assert script["scenes"][1] == {"id": "shot-2", "title": "事件視界", "narration": SEGMENTS[1]["narration"], "durationSec": 5, "visual": "orbits"}
    assert Path(split[4]).resolve().is_relative_to(static.resolve())
    assert str(static) not in json.dumps(r, ensure_ascii=False)


@pytest.mark.asyncio
async def test_render_only_one_shot_passes_only_flag_and_returns_urls(env):
    app, calls, _ = env
    async with await _client(app) as c:
        pid = (await c.post("/api/engine-selector/shots/plans", json={"topic": "t", "segments": SEGMENTS})).json()["plan_id"]
        r = (await c.post(f"/api/engine-selector/shots/plans/{pid}/render", json={"only": "shot-2"})).json()
    argv = calls[-2]
    assert argv[2] == "render" and argv[-2:] == ["--only", "shot-2"]
    assert r["rendered"] == ["shot-2"]
    assert r["full_url"].startswith(f"/static/generated/code_video_shots/{pid}/out/full.mp4?v=")


@pytest.mark.asyncio
async def test_still_save_voice(env):
    app, calls, _ = env
    async with await _client(app) as c:
        pid = (await c.post("/api/engine-selector/shots/plans", json={"topic": "t", "segments": SEGMENTS})).json()["plan_id"]
        still = (await c.post(f"/api/engine-selector/shots/plans/{pid}/shots/shot-2/still", json={"at": 3.0})).json()
        assert still["ok"] and still["url"].startswith(f"/static/generated/code_video_shots/{pid}/stills/shot-2-")
        assert calls[-1][2] == "still" and calls[-1][-2:] == ["--at", "3.0"]
        saved = (await c.put(f"/api/engine-selector/shots/plans/{pid}/shots/shot-2",
                             json={"cues": [{"atSec": 0.3, "starts": ["label"]}], "camera": {"zoom": [1, 1.3], "pan": [-40, 0]}})).json()
        assert saved["ok"] and saved["scene"]["camera"]["zoom"] == [1, 1.3]
        voice = (await c.post(f"/api/engine-selector/shots/plans/{pid}/voice", json={})).json()
        assert voice["ok"] and voice["cues_changed"] == ["shot-1"]
        assert voice["audio_url"].startswith(f"/static/generated/code_video_shots/{pid}/narration.wav")
        assert "--fit" in calls[-3] and calls[-2][2] == "cues" and calls[-1][2] == "show"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "/api/engine-selector/shots/plans/..%2F..%2Fetc/render",
    "/api/engine-selector/shots/plans/0123456789abcdef0123456789abcdef/render",
])
async def test_bad_or_missing_plan_ids_are_rejected(env, path):
    app, calls, _ = env
    async with await _client(app) as c:
        r = await c.post(path, json={})
    assert r.status_code in (404, 422)
    assert not [a for a in calls if a[2] == "render"]


@pytest.mark.asyncio
async def test_bad_shot_id_and_extra_fields_rejected(env):
    app, calls, _ = env
    async with await _client(app) as c:
        pid = (await c.post("/api/engine-selector/shots/plans", json={"topic": "t", "segments": SEGMENTS})).json()["plan_id"]
        assert (await c.put(f"/api/engine-selector/shots/plans/{pid}/shots/BAD..id", json={})).status_code in (404, 422)
        assert (await c.put(f"/api/engine-selector/shots/plans/{pid}/shots/shot-1", json={"narration": "x"})).status_code == 422
        assert (await c.post(f"/api/engine-selector/shots/plans/{pid}/render", json={"only": "../x"})).status_code == 422


@pytest.mark.asyncio
async def test_engine_missing_reports_stable_code(env, monkeypatch):
    app, _, _ = env
    monkeypatch.setenv("FILMPRINT_REMOTION_PROJECT_ROOT", "")
    async with await _client(app) as c:
        r = (await c.post("/api/engine-selector/shots/plans", json={"topic": "t", "segments": SEGMENTS})).json()
    assert r == {"ok": False, "code": "ENGINE_UNAVAILABLE", "detail": None}


def test_engine_selector_router_mounts_shots():
    from app.api import engine_selector
    paths = {getattr(r, "path", "") for r in engine_selector.router.routes}
    assert "/engine-selector/shots/plans" in paths


@pytest.mark.asyncio
async def test_non_hex_plan_dir_is_rejected_even_if_it_exists(env):
    app, calls, static = env
    odd = static / "generated" / "code_video_shots" / "Not-A-Plan"
    odd.mkdir(parents=True)
    (odd / "plan.json").write_text('{"topic":"t","order":[]}', encoding="utf-8")
    async with await _client(app) as c:
        r = await c.post("/api/engine-selector/shots/plans/Not-A-Plan/render", json={})
    assert r.status_code == 422
    assert not [a for a in calls if a[2] == "render"]


@pytest.mark.asyncio
async def test_engine_root_without_shots_cli_is_unavailable(env, tmp_path, monkeypatch):
    app, calls, _ = env
    empty = tmp_path / "not-engine"
    empty.mkdir()
    monkeypatch.setenv("FILMPRINT_REMOTION_PROJECT_ROOT", str(empty))
    async with await _client(app) as c:
        r = (await c.post("/api/engine-selector/shots/plans", json={"topic": "t", "segments": SEGMENTS})).json()
    assert r["code"] == "ENGINE_UNAVAILABLE" and calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [None, {}, {"engine": "windows_sapi"}, {"engine": "windows_sapi", "voice": "Serena"}])
async def test_voice_default_and_sapi_keep_old_behaviour(env, body):
    app, calls, _ = env
    async with await _client(app) as c:
        pid = (await c.post("/api/engine-selector/shots/plans", json={"topic": "t", "segments": SEGMENTS})).json()["plan_id"]
        kw = {} if body is None else {"json": body}
        r = (await c.post(f"/api/engine-selector/shots/plans/{pid}/voice", **kw)).json()
    assert r["ok"] and r["fitted"] == [] and r["cues_changed"] == ["shot-1"]
    voice_calls = [a for a in calls if a[0] != "node"]
    assert len(voice_calls) == 1 and "scripts/voice_sapi.py" in voice_calls[0] and voice_calls[0][-1] == "--fit"
    assert "qwen3" not in " ".join(voice_calls[0]).lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"engine": "bogus"}, {"engine": "qwen3_local", "extra": 1}])
async def test_voice_rejects_unknown_engine_or_fields(env, body):
    app, _, _ = env
    async with await _client(app) as c:
        pid = (await c.post("/api/engine-selector/shots/plans", json={"topic": "t", "segments": SEGMENTS})).json()["plan_id"]
        assert (await c.post(f"/api/engine-selector/shots/plans/{pid}/voice", json=body)).status_code == 422
