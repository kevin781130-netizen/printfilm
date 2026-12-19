"""KNIFE 01-D tests：Registry / Events / Dispatcher / Context / API（fake A、C 依賴）。"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

import app as app_pkg
from app.api import director_core as api
from app.deps import get_current_user
from app.director_core import context as ctx
from app.director_core import events
from app.director_core.dispatcher import (
    CommandDispatcher,
    CommandEnvelope,
    ConflictError,
    InMemoryIdempotencyStore,
    ValidationFailed,
)
from app.director_core.registry import (
    EXPECTED_MODULE_COUNT,
    MODULE_ENTRIES,
    ModuleStatus,
    engine_snapshot,
    registry_view,
)


# ------------------------------------------------------------------ fakes (A / C 介面)
class RevisionConflict(Exception):
    code = "REVISION_CONFLICT"


class FieldLocked(Exception):
    code = "FIELD_LOCKED"


class FakeStore:
    """K01-C 介面替身：revision 遞增、locked_fields 拒寫、history。"""

    def __init__(self) -> None:
        self.shots: dict[str, dict[str, Any]] = {
            "shot_a": {"shot_id": "shot_a", "project_id": 7, "director_mode": "music_video",
                       "revision": 1, "title": "t0", "locked_fields": ["fps"], "fps": 24},
        }
        self.hist: dict[str, list[dict[str, Any]]] = {"shot_a": []}
        self.apply_calls = 0

    def get(self, shot_id: str) -> Optional[dict[str, Any]]:
        s = self.shots.get(shot_id)
        return dict(s) if s else None

    def apply_change(self, object_id, expected_revision, changes, *, actor=None):
        self.apply_calls += 1
        s = self.shots[object_id]
        if expected_revision != s["revision"]:
            raise RevisionConflict(f"expected {expected_revision}, actual {s['revision']}")
        locked = set(s.get("locked_fields", [])) & set(changes)
        if locked:
            raise FieldLocked(f"locked: {sorted(locked)}")
        self.hist[object_id].append({"revision": s["revision"], "changes": dict(changes), "actor": actor})
        s.update(changes)
        s["revision"] += 1
        return dict(s)

    def history(self, object_id):
        return list(self.hist[object_id])


class _Contract(BaseModel):  # 與 K01-A 骨架同形（shot_id/project_id/director_mode/revision）
    model_config = {"extra": "allow"}
    contract_version: str = "1.0"
    shot_id: str
    project_id: int
    director_mode: str
    revision: int


class FakeValidator:
    def validate(self, data):
        try:
            return _Contract.model_validate(data).model_dump()
        except ValidationError as exc:
            raise ValidationFailed("invalid", details=exc.errors(include_url=False, include_context=False))


USER = type("U", (), {"id": 42})()


async def _test_project_access(user, db, project_id) -> None:
    """K01-P1-2-FIX-3：測試用 project_access 鉤子（僅 fixture 注入，不改正式碼）。

    正式碼 _authorize_shot 已改為鉤子缺失 fail-closed（503），故本檔測試環境
    以 fixture 注入此鉤子：只放行測試使用者 USER(id=42)，其餘一律 404。
    未弱化、未刪除任何既有斷言。"""
    from fastapi import HTTPException

    if int(getattr(user, "id", -1)) != 42:
        raise HTTPException(status_code=404, detail="Shot 專案不存在")


@pytest.fixture
def env():
    store, validator = FakeStore(), FakeValidator()
    backend = events.InMemoryEventBackend()
    old = events.set_backend(backend)
    disp = CommandDispatcher(store, validator, InMemoryIdempotencyStore(), emitter=events.emit)
    svc = api.CoreServices(store, validator, disp,
                           engine_getter=lambda: _FakeEngineReg())
    # K01-P1-2-FIX-3：注入測試用授權鉤子（正式路徑由 get_core_services 補上）。
    svc.project_access = _test_project_access
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: USER
    app.dependency_overrides[api.get_core_services] = lambda: svc
    yield TestClient(app), store, backend
    events.set_backend(old)


class _A:  # noqa: D401
    def __init__(self, v): self.adapter_id = self.kind = self.key = v


class _FakeEngineReg:
    def adapters(self): return [_A("ad1")]
    def runtimes(self): return [_A("rt1")]
    def manifests(self): return [_A("m1@1")]
    def issues(self): return []


def cmd(**kw):
    base = {"command_id": "c1", "target_object_id": "shot_a", "operation": "shot.update",
            "expected_revision": 1, "parameters": {"changes": {"title": "t1"}}}
    base.update(kw)
    return base


# ------------------------------------------------------------------ registry
def test_sixteen_engines_with_valid_status_and_unique_keys():
    assert len(MODULE_ENTRIES) == EXPECTED_MODULE_COUNT == 16
    assert len({e.key for e in MODULE_ENTRIES}) == 16
    for e in MODULE_ENTRIES:
        assert isinstance(e.status, ModuleStatus)
        assert e.modules and e.capabilities
        if e.status is ModuleStatus.REUSE:
            assert not e.missing
        if e.status is ModuleStatus.EXTEND:
            assert e.missing


def test_registry_module_paths_exist_in_repo():
    root = Path(app_pkg.__file__).parent
    missing = [(e.key, m) for e in MODULE_ENTRIES for m in e.modules if not (root / m).is_file()]
    assert missing == []


def test_engine_snapshot_reads_existing_registry_and_never_raises():
    snap = engine_snapshot(lambda: _FakeEngineReg())
    assert snap == {"available": True, "adapters": ["ad1"], "runtimes": ["rt1"],
                    "manifests": ["m1@1"], "issues": 0}

    def boom():
        raise RuntimeError("x")

    bad = engine_snapshot(boom)
    assert bad["available"] is False and "RuntimeError" in bad["error"]
    assert registry_view(lambda: _FakeEngineReg())["count"] == 16


# ------------------------------------------------------------------ events
def test_emit_subscribe_roundtrip_and_isolation():
    async def run():
        b = events.InMemoryEventBackend()
        q1, q2, qo = events.subscribe(1, backend=b), events.subscribe(1, backend=b), events.subscribe(2, backend=b)
        ev = await events.emit(1, "shot.updated", {"x": 1}, backend=b)
        assert (await q1.get()) == ev and (await q2.get()) == ev
        assert qo.empty()
        assert ev["kind"] == "director_core" and ev["type"] == "shot.updated" and "event" not in ev
        events.unsubscribe(1, q1, backend=b)
        await events.emit(1, "again", backend=b)
        assert q1.empty() and not q2.empty()

    asyncio.run(run())


def test_emit_swallows_backend_failure_and_rejects_empty_type():
    class Bad:
        async def publish(self, *a): raise RuntimeError("down")

    ev = asyncio.run(events.emit(1, "t", backend=Bad()))
    assert ev["type"] == "t"
    with pytest.raises(ValueError):
        asyncio.run(events.emit(1, "", backend=events.InMemoryEventBackend()))


def test_progress_backend_uses_reserved_negative_channel(monkeypatch):
    from app.services import progress

    seen = {}

    async def fake_pub(pid, payload): seen["pid"], seen["payload"] = pid, payload

    monkeypatch.setattr(progress, "publish_progress", fake_pub)
    asyncio.run(events.ProgressEventBackend().publish(5, {"a": 1}))
    assert seen["pid"] == -5 and seen["payload"] == {"a": 1}


# ------------------------------------------------------------------ context
def test_project_context_uses_builder_read_only():
    calls = {}

    async def builder(db, pid, **kw):
        calls.update(db=db, pid=pid, kw=kw)
        return {"bibles": []}

    out = asyncio.run(ctx.get_project_context(9, db="SESSION", builder=builder, up_to_episode_no=3))
    assert out == {"project_id": 9, "memory": {"bibles": []}}
    assert calls["db"] == "SESSION" and calls["pid"] == 9 and calls["kw"]["up_to_episode_no"] == 3


# ------------------------------------------------------------------ API: modules
def test_get_modules(env):
    client, *_ = env
    r = client.get("/api/director-core/modules")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 16 and len(body["modules"]) == 16
    assert body["engines"]["available"] is True


# ------------------------------------------------------------------ API: validate
def test_validate_ok_and_422(env):
    client, *_ = env
    ok = client.post("/api/director-core/shots/validate",
                     json={"shot": {"shot_id": "s", "project_id": 1, "director_mode": "x", "revision": 0}})
    assert ok.status_code == 200 and ok.json()["valid"] is True
    bad = client.post("/api/director-core/shots/validate", json={"shot": {"shot_id": "s"}})
    assert bad.status_code == 422
    assert bad.json()["detail"]["code"] == "VALIDATION_FAILED"
    assert client.post("/api/director-core/shots/validate", json={}).status_code == 422


# ------------------------------------------------------------------ API: commands
def test_command_read(env):
    client, *_ = env
    r = client.post("/api/director-core/commands",
                    json={"command_id": "r1", "target_object_id": "shot_a", "operation": "shot.read"})
    assert r.status_code == 200
    assert r.json()["result"]["shot"]["revision"] == 1 and r.json()["execution_status"] == "succeeded"


def test_command_update_increments_revision_and_records_actor_and_event(env):
    client, store, backend = env
    q = backend.subscribe(7)
    r = client.post("/api/director-core/commands", json=cmd())
    assert r.status_code == 200
    assert r.json()["result"]["revision"] == 2 and store.shots["shot_a"]["title"] == "t1"
    assert store.hist["shot_a"][0]["actor"] == "user:42"
    ev = q.get_nowait()
    assert ev["type"] == "command.shot.update" and ev["data"]["revision"] == 2
    h = client.get("/api/director-core/shots/shot_a/history")
    assert h.status_code == 200 and len(h.json()["history"]) == 1


def test_idempotent_same_command_id_executes_once(env):
    client, store, _ = env
    a = client.post("/api/director-core/commands", json=cmd())
    b = client.post("/api/director-core/commands", json=cmd())
    assert a.status_code == b.status_code == 200
    assert store.apply_calls == 1 and store.shots["shot_a"]["revision"] == 2
    assert a.json()["replayed"] is False and b.json()["replayed"] is True
    assert a.json()["result"] == b.json()["result"]


def test_command_id_reuse_with_different_content_is_409(env):
    client, store, _ = env
    client.post("/api/director-core/commands", json=cmd())
    r = client.post("/api/director-core/commands", json=cmd(parameters={"changes": {"title": "other"}}))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert store.apply_calls == 1


def test_stale_expected_revision_is_409_and_can_retry(env):
    client, store, _ = env
    client.post("/api/director-core/commands", json=cmd())
    r = client.post("/api/director-core/commands", json=cmd(command_id="c2"))  # still expects rev 1
    assert r.status_code == 409 and r.json()["detail"]["code"] == "REVISION_CONFLICT"
    assert store.shots["shot_a"]["revision"] == 2
    ok = client.post("/api/director-core/commands", json=cmd(command_id="c2", expected_revision=2))
    assert ok.status_code == 200  # 失敗不記錄 idempotency，可用同 id 重試


def test_locked_field_is_409(env):
    client, store, _ = env
    r = client.post("/api/director-core/commands", json=cmd(parameters={"changes": {"fps": 30}}))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "FIELD_LOCKED"
    assert store.shots["shot_a"]["fps"] == 24


@pytest.mark.parametrize("override,code", [
    ({"parameters": {}}, "INVALID_PARAMETERS"),
    ({"parameters": {"changes": {}}}, "INVALID_PARAMETERS"),
    ({"expected_revision": None}, "EXPECTED_REVISION_REQUIRED"),
    ({"operation": "shot.delete"}, "UNSUPPORTED_OPERATION"),
    ({"parameters": {"changes": {"revision": "not-an-int"}}}, "VALIDATION_FAILED"),
])
def test_command_422_cases(env, override, code):
    client, store, _ = env
    r = client.post("/api/director-core/commands", json=cmd(**override))
    assert r.status_code == 422 and r.json()["detail"]["code"] == code
    assert store.apply_calls == 0


def test_envelope_schema_errors_are_422(env):
    client, *_ = env
    assert client.post("/api/director-core/commands", json={"operation": "shot.read"}).status_code == 422
    assert client.post("/api/director-core/commands", json=cmd(command_id="")).status_code == 422
    assert client.post("/api/director-core/commands", json=cmd(extra_field=1)).status_code == 422


def test_unknown_shot_is_404_for_read_update_history(env):
    client, *_ = env
    for body in (cmd(target_object_id="nope"),
                 {"command_id": "r9", "target_object_id": "nope", "operation": "shot.read"}):
        assert client.post("/api/director-core/commands", json=body).status_code == 404
    assert client.get("/api/director-core/shots/nope/history").status_code == 404


def test_read_with_stale_expected_revision_is_409(env):
    client, *_ = env
    r = client.post("/api/director-core/commands", json={
        "command_id": "r2", "target_object_id": "shot_a", "operation": "shot.read", "expected_revision": 99})
    assert r.status_code == 409


def test_concurrent_same_command_id_executes_once():
    store = FakeStore()
    d = CommandDispatcher(store, FakeValidator())

    async def run():
        return await asyncio.gather(*[d.dispatch(cmd()) for _ in range(5)])

    out = asyncio.run(run())
    assert store.apply_calls == 1 and sum(1 for o in out if not o["replayed"]) == 1


# ------------------------------------------------------------------ default wiring (A/C 未接上)
def test_default_services_return_503_when_upstream_not_wired():
    api._default = None
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: USER
    c = TestClient(app)
    r = c.post("/api/director-core/commands",
               json={"command_id": "z", "target_object_id": "s", "operation": "shot.read"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "BACKEND_UNAVAILABLE"
    assert c.get("/api/director-core/shots/s/history").status_code == 503
    api._default = None


def test_requires_authentication():
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    # 不覆蓋 get_current_user：沒有 DB/憑證時必須被擋下（不得匿名放行）
    app.dependency_overrides[api.get_core_services] = lambda: None
    r = TestClient(app, raise_server_exceptions=False).get("/api/director-core/modules")
    assert r.status_code != 200


def test_router_exposes_exactly_the_four_documented_routes():
    got = sorted((m, r.path) for r in api.router.routes for m in r.methods)
    assert got == [
        ("GET", "/director-core/modules"),
        ("GET", "/director-core/shots/{shot_id}/history"),
        ("POST", "/director-core/commands"),
        ("POST", "/director-core/shots/validate"),
    ]
