"""K01-P1-3：SQLite 持久化、重啟還原、專案範圍 idempotency、TTL、fail-closed。"""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from app.director_core.dispatcher import CommandDispatcher, ConflictError, InMemoryIdempotencyStore
from app.director_core.persistence import (
    PersistenceError,
    SqliteIdempotencyStore,
    SqliteRevisionManager,
)
from app.director_core.revisions import LockedFieldError, RevisionConflict, RevisionManager


@pytest.fixture()
def db(tmp_path):
    return tmp_path / "core.sqlite"


def run(coro):
    return asyncio.run(coro)


def cmd(command_id, target, rev, **changes):
    return {"command_id": command_id, "target_object_id": target, "expected_revision": rev,
            "operation": "shot.update", "parameters": {"changes": changes}}


def seed(store, shot_id="s1", project_id=1):
    return store.create(shot_id, {"shot_id": shot_id, "project_id": project_id, "title": "t0"})


# ------------------------------------------------------------------ RevisionManager 持久化


def test_state_history_snapshots_locks_and_deps_survive_restart(db):
    m = SqliteRevisionManager(db)
    seed(m, "s1"); seed(m, "s2")
    m.apply_change("s1", 1, {"title": "t1"}, actor="a")
    snap = m.snapshot("s1", label="v2", actor="a")
    m.apply_change("s1", 2, {"title": "t2"}, actor="a")
    m.lock_fields("s1", ["title"], 3, actor="a")
    m.add_dependency("s1", "s2")
    before = (m.get("s1"), m.history("s1"), m.list_snapshots("s1"), m.get_dependencies("s1"))
    m.close()

    m2 = SqliteRevisionManager(db)  # 模擬重啟
    assert (m2.get("s1"), m2.history("s1"), m2.list_snapshots("s1"), m2.get_dependencies("s1")) == before
    assert m2.get("s1")["revision"] == 4 and m2.get("s1")["project_id"] == 1
    assert m2.get_dependents("s2") == ["s1"]
    with pytest.raises(LockedFieldError):  # 鎖定在重啟後仍有效
        m2.apply_change("s1", 4, {"title": "x"})
    with pytest.raises(RevisionConflict):  # revision 檢查在重啟後仍有效
        m2.apply_change("s2", 99, {"title": "x"})
    m2.unlock_fields("s1", ["title"], 4)
    restored = m2.restore("s1", snap["snapshot_id"], 5)
    assert restored["title"] == "t1" and restored["revision"] == 6
    m2.close()
    m3 = SqliteRevisionManager(db)
    assert m3.get("s1")["revision"] == 6 and m3.get("s1")["title"] == "t1"
    m3.close()


def test_project_id_remains_immutable_across_persistence(db):
    m = SqliteRevisionManager(db)
    seed(m, "s1", project_id=7)
    with pytest.raises(LockedFieldError):
        m.apply_change("s1", 1, {"project_id": 8})
    snap = m.snapshot("s1")
    m.apply_change("s1", 1, {"title": "t1"})
    m.close()
    m2 = SqliteRevisionManager(db)
    m2.restore("s1", snap["snapshot_id"], 2)
    assert m2.get("s1")["project_id"] == 7
    m2.close()
    # 資料庫內的 project_id 欄位也沒被改
    row = sqlite3.connect(db).execute("SELECT project_id FROM director_core_objects WHERE object_id='s1'").fetchone()
    assert row == ("7",)


def test_no_change_does_not_bump_revision_after_restart(db):
    m = SqliteRevisionManager(db)
    seed(m)
    m.close()
    m2 = SqliteRevisionManager(db)
    assert m2.apply_change("s1", 1, {"title": "t0"})["revision"] == 1  # 值未變 → 不遞增
    m2.close()


def test_write_failure_rolls_back_memory_and_raises(db):
    m = SqliteRevisionManager(db)
    seed(m)
    aux = sqlite3.connect(db, isolation_level=None)
    aux.execute("CREATE TRIGGER deny BEFORE INSERT ON director_core_objects BEGIN SELECT RAISE(ABORT,'denied'); END")
    aux.close()
    with pytest.raises(PersistenceError):
        m.apply_change("s1", 1, {"title": "lost"})
    assert m.get("s1")["title"] == "t0" and m.get("s1")["revision"] == 1  # 記憶體已回滾，沒有「只存在記憶體」的變更
    assert len(m.history("s1")) == 1
    with pytest.raises(PersistenceError):
        seed(m, "s2")
    assert m.get("s2") is None
    m.close()


def test_corrupt_row_fails_closed_on_load(db):
    m = SqliteRevisionManager(db)
    seed(m)
    m.close()
    c = sqlite3.connect(db, isolation_level=None)
    c.execute("UPDATE director_core_objects SET record_json='{not json'")
    c.close()
    with pytest.raises(PersistenceError):
        SqliteRevisionManager(db)
    c = sqlite3.connect(db, isolation_level=None)
    c.execute("UPDATE director_core_objects SET record_json='{\"state\": 5}'")
    c.close()
    with pytest.raises(PersistenceError):
        SqliteRevisionManager(db)


def test_schema_is_additive_only(db):
    SqliteRevisionManager(db).close()
    names = {r[0] for r in sqlite3.connect(db).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"director_core_objects", "director_core_dependencies", "director_core_idempotency"} <= names
    assert all(n.startswith("director_core_") for n in names)


def test_unopenable_database_path_fails_closed(tmp_path):
    with pytest.raises(PersistenceError):
        SqliteRevisionManager(tmp_path / "missing_dir" / "x.sqlite")
    with pytest.raises(PersistenceError):
        SqliteIdempotencyStore(tmp_path / "missing_dir" / "x.sqlite")


# ------------------------------------------------------------------ Idempotency：專案範圍、重啟、TTL


def make_dispatcher(db, *, ttl=3600.0, clock=None):
    store = SqliteRevisionManager(db)
    kw = {"clock": clock} if clock else {}
    idem = SqliteIdempotencyStore(db, ttl_seconds=ttl, **kw)
    return store, idem, CommandDispatcher(store, None, idem)


def test_same_project_same_key_different_content_is_409_and_same_content_replays(db):
    store, idem, d = make_dispatcher(db)
    seed(store, "s1", 1)
    first = run(d.dispatch(cmd("k1", "s1", 1, title="A")))
    assert first["replayed"] is False and store.get("s1")["revision"] == 2
    again = run(d.dispatch(cmd("k1", "s1", 1, title="A")))
    assert again["replayed"] is True and store.get("s1")["revision"] == 2  # 沒有重複執行
    with pytest.raises(ConflictError) as exc:
        run(d.dispatch(cmd("k1", "s1", 2, title="B")))
    assert exc.value.code == "IDEMPOTENCY_KEY_REUSED" and store.get("s1")["title"] == "A"


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_same_key_in_different_projects_is_isolated(db, backend):
    if backend == "memory":
        store, d = RevisionManager(), None
        d = CommandDispatcher(store, None, InMemoryIdempotencyStore())
    else:
        store, _idem, d = make_dispatcher(db)
    seed(store, "s1", 1); seed(store, "s2", 2)
    a = run(d.dispatch(cmd("shared", "s1", 1, title="A")))
    b = run(d.dispatch(cmd("shared", "s2", 1, title="B")))  # 他專案已用過相同 key：不得 409、不得回放他專案結果
    assert a["replayed"] is False and b["replayed"] is False
    assert store.get("s1")["title"] == "A" and store.get("s2")["title"] == "B"
    assert b["result"]["shot"]["project_id"] == 2


def test_idempotency_and_state_survive_restart_without_reexecuting(db):
    store, idem, d = make_dispatcher(db)
    seed(store, "s1", 1)
    run(d.dispatch(cmd("k1", "s1", 1, title="A")))
    store.close(); idem.close()

    store2, idem2, d2 = make_dispatcher(db)
    assert store2.get("s1")["revision"] == 2
    replay = run(d2.dispatch(cmd("k1", "s1", 1, title="A")))
    assert replay["replayed"] is True and store2.get("s1")["revision"] == 2
    with pytest.raises(ConflictError) as exc:
        run(d2.dispatch(cmd("k1", "s1", 2, title="other")))
    assert exc.value.code == "IDEMPOTENCY_KEY_REUSED"


def test_failed_command_is_not_recorded_and_can_retry(db):
    store, idem, d = make_dispatcher(db)
    seed(store, "s1", 1)
    with pytest.raises(ConflictError):
        run(d.dispatch(cmd("kf", "s1", 99, title="A")))  # revision 衝突
    ok = run(d.dispatch(cmd("kf", "s1", 1, title="A")))
    assert ok["replayed"] is False and store.get("s1")["revision"] == 2


def test_project_id_change_still_rejected_through_dispatcher(db):
    from app.director_core.dispatcher import ValidationFailed

    store, idem, d = make_dispatcher(db)
    seed(store, "s1", 1)
    with pytest.raises(ValidationFailed) as exc:
        run(d.dispatch(cmd("kp", "s1", 1, project_id=2)))
    assert exc.value.code == "IMMUTABLE_FIELD" and store.get("s1")["project_id"] == 1


def test_ttl_expiry_and_purge(db):
    now = [1000.0]
    idem = SqliteIdempotencyStore(db, ttl_seconds=60, clock=lambda: now[0])
    idem.put("1:a", {"fingerprint": "f", "response": {"x": 1}})
    idem.put("2:a", {"fingerprint": "g", "response": {"x": 2}})
    assert idem.get("1:a")["response"] == {"x": 1} and idem.get("2:a")["fingerprint"] == "g"
    now[0] += 59
    assert idem.get("1:a") is not None
    now[0] += 2
    assert idem.get("1:a") is None  # 過期即視為不存在，且被清掉
    assert idem.purge_expired() == 1  # 2:a 仍待清
    assert idem.get("2:a") is None and idem.purge_expired() == 0
    rows = sqlite3.connect(db).execute("SELECT COUNT(*) FROM director_core_idempotency").fetchone()
    assert rows == (0,)


def test_expired_key_allows_reexecution_after_ttl(db):
    now = [0.0]
    store, idem, d = make_dispatcher(db, ttl=10, clock=lambda: now[0])
    seed(store, "s1", 1)
    run(d.dispatch(cmd("k", "s1", 1, title="A")))
    now[0] = 11.0
    # 過期後同 key 視為新指令（舊 revision 已過時 → 以 revision 衝突擋下，而不是回放舊結果）
    with pytest.raises(ConflictError) as exc:
        run(d.dispatch(cmd("k", "s1", 1, title="A")))
    assert exc.value.code == "REVISION_CONFLICT"
    fresh = run(d.dispatch(cmd("k", "s1", 2, title="B")))
    assert fresh["replayed"] is False and store.get("s1")["title"] == "B"


def test_idempotency_write_failure_is_fail_closed(db):
    store, idem, d = make_dispatcher(db)
    seed(store, "s1", 1)
    aux = sqlite3.connect(db, isolation_level=None)
    aux.execute("CREATE TRIGGER denyi BEFORE INSERT ON director_core_idempotency BEGIN SELECT RAISE(ABORT,'denied'); END")
    aux.close()
    with pytest.raises(PersistenceError):
        run(d.dispatch(cmd("k", "s1", 1, title="A")))


def test_in_memory_store_default_ttl_none_and_optional_ttl():
    s = InMemoryIdempotencyStore()
    s.put("1:a", {"fingerprint": "f", "response": {}})
    assert s.get("1:a") is not None and s.purge_expired() == 0
    now = [0.0]
    t = InMemoryIdempotencyStore(ttl_seconds=5, clock=lambda: now[0])
    t.put("1:a", {"fingerprint": "f", "response": {}})
    now[0] = 6.0
    assert t.get("1:a") is None


# ------------------------------------------------------------------ wiring 環境切換


def test_wiring_default_is_memory_and_sqlite_requires_path(monkeypatch, db):
    from app.director_core import wiring

    monkeypatch.delenv("DIRECTOR_CORE_STORE", raising=False)
    svc = wiring.build_core_services()
    assert type(svc.store) is RevisionManager  # 預設行為不變
    monkeypatch.setenv("DIRECTOR_CORE_STORE", "sqlite")
    monkeypatch.delenv("DIRECTOR_CORE_DB_PATH", raising=False)
    with pytest.raises(RuntimeError):  # 缺路徑 → 不退回記憶體
        wiring.build_core_services()
    monkeypatch.setenv("DIRECTOR_CORE_STORE", "bogus")
    with pytest.raises(RuntimeError):
        wiring.build_core_services()
    monkeypatch.setenv("DIRECTOR_CORE_STORE", "sqlite")
    monkeypatch.setenv("DIRECTOR_CORE_DB_PATH", str(db))
    monkeypatch.setenv("DIRECTOR_CORE_IDEMPOTENCY_TTL_SECONDS", "nope")
    with pytest.raises(RuntimeError):
        wiring.build_core_services()
    monkeypatch.setenv("DIRECTOR_CORE_IDEMPOTENCY_TTL_SECONDS", "120")
    svc = wiring.build_core_services()
    assert isinstance(svc.store, SqliteRevisionManager)
    seed(svc.store, "w1", 3)
    svc.store.close()
    svc2 = wiring.build_core_services()  # 重啟
    assert svc2.store.get("w1")["project_id"] == 3
    svc2.store.close()
