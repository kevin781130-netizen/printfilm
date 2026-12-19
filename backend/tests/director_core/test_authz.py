"""K01-P1-2-FIX：/api/director-core IDOR 授權測試（RED→GREEN）。

沿用既有專案權限模型：DramaProject 擁有者（user_id）或 admin（User.role），
否則一律 404（與 require_drama_project_access 一致，不洩漏存在性）。
不觸真實 DB：get_db 以替身覆蓋。
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import director_core as api
from app.database import get_db
from app.deps import get_current_user
from app.director_core.dispatcher import CommandDispatcher, InMemoryIdempotencyStore


# ------------------------------------------------------------------ fakes
class FakeStore:
    def __init__(self, shots: dict[str, dict[str, Any]]) -> None:
        self.shots = shots
        self.apply_calls = 0

    def get(self, shot_id: str) -> Optional[dict[str, Any]]:
        s = self.shots.get(shot_id)
        return dict(s) if s else None

    def apply_change(self, object_id, expected_revision, changes, *, actor=None):
        s = self.shots[object_id]
        if expected_revision != s["revision"]:
            raise RuntimeError(f"conflict: expected {expected_revision}")
        self.apply_calls += 1
        s.update(changes)
        s["revision"] += 1
        return dict(s)

    def history(self, object_id):
        return [{"revision": 1, "changes": {"title": "t0"}}]


class FakeDB:
    """替身 AsyncSession：只支援 db.get(DramaProject, pid)。"""

    def __init__(self, projects: dict[int, Any]) -> None:
        self.projects = projects
        self.get_calls: list[int] = []

    async def get(self, model, pid):
        self.get_calls.append(int(pid))
        return self.projects.get(int(pid))


def _shots() -> dict[str, dict[str, Any]]:
    return {
        "shot_x": {"shot_id": "shot_x", "project_id": 7, "revision": 1,
                   "title": "t0", "locked_fields": []},
        "shot_nopid": {"shot_id": "shot_nopid", "revision": 1, "title": "t0",
                       "locked_fields": []},
    }


OWNER = SimpleNamespace(id=1, role="user")     # project 7 拥有者
OTHER = SimpleNamespace(id=2, role="user")     # 非拥有者
ADMIN = SimpleNamespace(id=3, role="admin")    # admin 规则
PROJECTS = {7: SimpleNamespace(user_id=1)}     # project 7 属于 user 1


def _client(user, *, shots=None, projects=None):
    store = FakeStore(shots if shots is not None else _shots())
    disp = CommandDispatcher(store, None, InMemoryIdempotencyStore())
    svc = api.CoreServices(store, None, disp,
                           project_access=api._require_drama_project_access)
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[api.get_core_services] = lambda: svc
    app.dependency_overrides[get_db] = lambda: FakeDB(
        projects if projects is not None else PROJECTS)
    return TestClient(app), store


def _read(shot_id: str, cid: str = "c-read"):
    return {"command_id": cid, "target_object_id": shot_id, "operation": "shot.read"}


def _update(shot_id: str, cid: str = "c-upd"):
    return {"command_id": cid, "target_object_id": shot_id, "operation": "shot.update",
            "expected_revision": 1, "parameters": {"changes": {"title": "hacked"}}}


# ------------------------------------------------------------------ 非拥有者读写全拒
def test_non_owner_read_denied_404():
    client, _ = _client(OTHER)
    r = client.post("/api/director-core/commands", json=_read("shot_x"))
    assert r.status_code == 404, f"non-owner read must be 404, got {r.status_code}"


def test_non_owner_update_denied_404_and_no_write():
    client, store = _client(OTHER)
    r = client.post("/api/director-core/commands", json=_update("shot_x"))
    assert r.status_code == 404, f"non-owner update must be 404, got {r.status_code}"
    assert store.apply_calls == 0, "denied update must not touch the store"
    assert store.shots["shot_x"]["title"] == "t0"


def test_non_owner_history_denied_404():
    client, _ = _client(OTHER)
    r = client.get("/api/director-core/shots/shot_x/history")
    assert r.status_code == 404, f"non-owner history must be 404, got {r.status_code}"


# ------------------------------------------------------------------ 拥有者与 admin 可存取
def test_owner_read_update_history_allowed():
    client, store = _client(OWNER)
    assert client.post("/api/director-core/commands", json=_read("shot_x")).status_code == 200
    r = client.post("/api/director-core/commands", json=_update("shot_x"))
    assert r.status_code == 200 and store.shots["shot_x"]["title"] == "hacked"
    assert client.get("/api/director-core/shots/shot_x/history").status_code == 200


def test_admin_read_update_history_allowed():
    client, store = _client(ADMIN)
    assert client.post("/api/director-core/commands", json=_read("shot_x", cid="c-a1")).status_code == 200
    assert client.post("/api/director-core/commands",
                       json=_update("shot_x", cid="c-a2")).status_code == 200
    assert client.get("/api/director-core/shots/shot_x/history").status_code == 200


# ------------------------------------------------------------------ 不洩漏存在性
def test_missing_shot_404_same_as_denied():
    """K01-P1-2-FIX-3（P2-1）：不存在／被拒／專案查無／無歸屬 的 404 必須回
    「完全相同的 status 與完整 body」，且 body 不得含 shot_id、專案 id 或任何可推測資訊。"""
    c_other, _ = _client(OTHER)
    r_missing_cmd = c_other.post("/api/director-core/commands", json=_read("no_such_shot"))
    r_denied_cmd = c_other.post("/api/director-core/commands", json=_read("shot_x", cid="c-d1"))
    r_missing_hist = c_other.get("/api/director-core/shots/no_such_shot/history")
    r_denied_hist = c_other.get("/api/director-core/shots/shot_x/history")
    for r in (r_missing_cmd, r_denied_cmd, r_missing_hist, r_denied_hist):
        assert r.status_code == 404
    bodies = {
        "missing_cmd": r_missing_cmd.json(),
        "denied_cmd": r_denied_cmd.json(),
        "missing_hist": r_missing_hist.json(),
        "denied_hist": r_denied_hist.json(),
    }
    # owner 視角：shot 指向不存在的專案
    c_owner, _ = _client(OWNER,
                         shots={"shot_y": {"shot_id": "shot_y", "project_id": 999,
                                           "revision": 1, "title": "t", "locked_fields": []}},
                         projects={})
    r_missing_proj = c_owner.post("/api/director-core/commands", json=_read("shot_y"))
    bodies["missing_proj_cmd"] = r_missing_proj.json()
    # owner 視角：shot 無 project_id 歸屬
    c_owner2, _ = _client(OWNER)
    r_no_pid = c_owner2.post("/api/director-core/commands", json=_read("shot_nopid"))
    bodies["no_pid_cmd"] = r_no_pid.json()

    ref = bodies["missing_cmd"]
    for name, b in bodies.items():
        assert b == ref, f"{name} body differs from missing-shot body: {b!r} != {ref!r}"
    joined = json.dumps(ref, ensure_ascii=False)
    for leak in ("shot_x", "shot_nopid", "shot_y", "no_such_shot", "shot 專案", "專案不存在",
                 "漫剧", "7", "999"):
        assert leak not in joined, f"404 body leaks inferable info: {leak!r} in {joined}"


def test_missing_project_404():
    """shot 指向不存在的 project：404（不得放行）。"""
    client, _ = _client(OWNER, shots={"shot_y": {"shot_id": "shot_y", "project_id": 999,
                                                 "revision": 1, "title": "t", "locked_fields": []}},
                        projects={})
    assert client.post("/api/director-core/commands", json=_read("shot_y")).status_code == 404
    assert client.get("/api/director-core/shots/shot_y/history").status_code == 404


def test_shot_without_project_id_denied():
    """无 project_id 归属的 shot：fail-closed，404。"""
    client, _ = _client(OWNER)
    assert client.post("/api/director-core/commands", json=_read("shot_nopid")).status_code == 404
    assert client.get("/api/director-core/shots/shot_nopid/history").status_code == 404


class ExplodingDB(FakeDB):
    """任何 db.get 都拋例外（模拟 DB 不可用／查詢錯誤）。"""

    async def get(self, model, pid):
        raise RuntimeError("db down")


def _client_with_db(user, db):
    store = FakeStore(_shots())
    disp = CommandDispatcher(store, None, InMemoryIdempotencyStore())
    svc = api.CoreServices(store, None, disp,
                           project_access=api._require_drama_project_access)
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[api.get_core_services] = lambda: svc
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app), store


def test_db_exception_fail_closed_commands_and_history():
    """K01-P1-2-FIX-2：DB 查詢拋例外時必須 fail-closed——
    POST /commands（read 與 update）與 GET /history 全部被拒（404/503），
    且絕對未寫入 store；不得因 DB 出錯而放行（否則攻擊者可制造 DB 錯誤繞過 IDOR）。"""
    client, store = _client_with_db(OTHER, ExplodingDB({}))
    r_read = client.post("/api/director-core/commands", json=_read("shot_x"))
    r_upd = client.post("/api/director-core/commands", json=_update("shot_x"))
    r_hist = client.get("/api/director-core/shots/shot_x/history")
    for r in (r_read, r_upd, r_hist):
        assert r.status_code in (404, 503), (
            f"DB exception must fail closed (404/503), got {r.status_code}"
        )
    assert store.apply_calls == 0, "no write may happen when DB check fails"
    assert store.shots["shot_x"]["title"] == "t0"
    assert store.shots["shot_x"]["revision"] == 1


def test_db_exception_fail_closed_even_for_owner_and_admin():
    """擁有者／admin 也一樣：DB 例外時無法驗證所屬 → 拒絕（fail-closed）。"""
    for user in (OWNER, ADMIN):
        client, store = _client_with_db(user, ExplodingDB({}))
        assert client.post("/api/director-core/commands",
                           json=_read("shot_x", cid="c-fc")).status_code in (404, 503)
        assert store.apply_calls == 0


# ------------------------------------------------------------------ P3-3：project_id 不可變
def test_owner_cannot_move_shot_to_other_project():
    """K01-P1-2-FIX-3（P3-3）：已授權 owner 也不得把 shot 改掛到他人專案；
    changes 含 project_id → 拒絕且完全未寫入。"""
    client, store = _client(OWNER)
    r = client.post("/api/director-core/commands", json={
        "command_id": "c-move", "target_object_id": "shot_x", "operation": "shot.update",
        "expected_revision": 1, "parameters": {"changes": {"project_id": 999}}})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "IMMUTABLE_FIELD"
    assert store.apply_calls == 0, "rejected project_id change must not write"
    assert store.shots["shot_x"]["project_id"] == 7
    assert store.shots["shot_x"]["revision"] == 1


def test_revision_manager_project_id_immutable_and_restore_keeps():
    """revisions 層：apply_change 含 project_id → LockedFieldError；
    restore 不得還原出不同 project_id（保留目前歸屬）。"""
    from app.director_core.revisions import LockedFieldError, RevisionManager

    rm = RevisionManager()
    rm.create("s1", {"shot_id": "s1", "project_id": 7, "title": "t0"}, actor="u")
    snap = rm.snapshot("s1", label="base")

    with pytest.raises(LockedFieldError):
        rm.apply_change("s1", 1, {"project_id": 999})

    # 模拟现况归属已被（其他合法途径）移到 8，再 restore 回 base snapshot：
    rm._objects["s1"]["state"]["project_id"] = 8
    rm.snapshot("s1", label="moved")
    out = rm.restore("s1", snap["snapshot_id"], rm.get("s1")["revision"], actor="u")
    assert out["project_id"] == 8, "restore must not bring back a different project_id"

    with pytest.raises(LockedFieldError):
        rm.apply_change("s1", rm.get("s1")["revision"], {"project_id": 7})


# ------------------------------------------------------------------ P3-2：鉤子缺失 fail-closed
def test_missing_hook_fails_closed():
    """K01-P1-2-FIX-3（P3-2）：project_access 鉤子為 None 時 fail-closed（503）且未寫入。"""
    store = FakeStore(_shots())
    disp = CommandDispatcher(store, None, InMemoryIdempotencyStore())
    svc = api.CoreServices(store, None, disp)  # 未注入 project_access
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: OWNER
    app.dependency_overrides[api.get_core_services] = lambda: svc
    app.dependency_overrides[get_db] = lambda: FakeDB(PROJECTS)
    client = TestClient(app)
    assert client.post("/api/director-core/commands", json=_read("shot_x")).status_code == 503
    assert client.get("/api/director-core/shots/shot_x/history").status_code == 503
    assert store.apply_calls == 0
    assert store.shots["shot_x"]["project_id"] == 7


# ------------------------------------------------------------------ 非 admin 规则不变
def test_user_without_role_attr_treated_as_non_admin():
    """没有 role 属性的 user（既有测试 USER 形态）走拥有者规则：非拥有者仍被拒。"""
    plain = SimpleNamespace(id=2)  # no role
    client, _ = _client(plain)
    assert client.post("/api/director-core/commands", json=_read("shot_x")).status_code == 404
