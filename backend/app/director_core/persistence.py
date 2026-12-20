"""KNIFE 01 P1-3：Director Core 的 SQLite 持久化（RevisionManager／IdempotencyStore）。

- 純標準庫 ``sqlite3``，不新增套件；只建立新表（``CREATE TABLE IF NOT EXISTS``，additive），不改任何既有表。
- 預設行為不變：``DIRECTOR_CORE_STORE`` 未設或為 ``memory`` 時仍用記憶體實作（見 ``wiring.py``）。
- fail-closed：寫入失敗 → 記憶體變更回滾並擲 :class:`PersistenceError`（不靜默退回記憶體）；
  資料列損毀 → 擲 :class:`PersistenceError`（不略過、不當作不存在）。
- ``project_id`` 不可變規則沿用 ``RevisionManager``（IMMUTABLE_KEYS；restore 保留歸屬），本模組不繞過。
- 限制：單一程序持有資料庫（啟動時載入、之後以記憶體為準並逐筆寫回）；多程序同時寫入未驗。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Optional

from app.director_core.revisions import SECTION, DirectorCoreError, RevisionManager

DEFAULT_IDEMPOTENCY_TTL_SECONDS = 24 * 3600

_SCHEMA = """
CREATE TABLE IF NOT EXISTS director_core_objects (
    object_id   TEXT PRIMARY KEY,
    project_id  TEXT,
    record_json TEXT NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS director_core_dependencies (
    object_id TEXT PRIMARY KEY,
    deps_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS director_core_idempotency (
    scope        TEXT NOT NULL,
    command_id   TEXT NOT NULL,
    fingerprint  TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at   REAL NOT NULL,
    expires_at   REAL,
    PRIMARY KEY (scope, command_id)
);
CREATE INDEX IF NOT EXISTS ix_director_core_idem_expires ON director_core_idempotency (expires_at);
"""


class PersistenceError(DirectorCoreError):
    code = "PERSISTENCE_ERROR"


def _connect(path: str | Path) -> sqlite3.Connection:
    p = str(path)
    if not p:
        raise PersistenceError("sqlite path is empty")
    try:
        conn = sqlite3.connect(p, timeout=10.0, check_same_thread=False, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=10000")
        if p != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        return conn
    except sqlite3.Error as exc:
        raise PersistenceError(f"cannot open director core database: {type(exc).__name__}") from exc


def split_key(key: str) -> tuple[str, str]:
    """``'<scope>:<command_id>'`` → (scope, command_id)；scope 不含冒號（專案 id 或 ``_``）。"""
    scope, sep, command_id = key.partition(":")
    if not sep or not scope or not command_id:
        raise PersistenceError("malformed idempotency key")
    return scope, command_id


class SqliteIdempotencyStore:
    """(scope, command_id) 為主鍵；scope 由 dispatcher 以 ``project_id`` 組成，不同專案互不可見。"""

    def __init__(self, path: str | Path, *, ttl_seconds: Optional[float] = DEFAULT_IDEMPOTENCY_TTL_SECONDS,
                 clock: Callable[[], float] = time.time) -> None:
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive or None")
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.RLock()
        self._conn = _connect(path)

    def get(self, key: str) -> Optional[dict[str, Any]]:
        scope, cid = split_key(key)
        with self._lock:
            try:
                row = self._conn.execute(
                    "SELECT fingerprint, response_json, expires_at FROM director_core_idempotency "
                    "WHERE scope=? AND command_id=?", (scope, cid)).fetchone()
                if row is None:
                    return None
                if row[2] is not None and row[2] <= self._clock():
                    self._conn.execute("DELETE FROM director_core_idempotency WHERE scope=? AND command_id=?", (scope, cid))
                    return None
                return {"fingerprint": row[0], "response": json.loads(row[1])}
            except (sqlite3.Error, ValueError) as exc:
                raise PersistenceError(f"idempotency read failed: {type(exc).__name__}") from exc

    def put(self, key: str, record: dict[str, Any]) -> None:
        scope, cid = split_key(key)
        now = self._clock()
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT OR REPLACE INTO director_core_idempotency VALUES (?,?,?,?,?,?)",
                    (scope, cid, record["fingerprint"], json.dumps(record["response"], default=str), now,
                     None if self._ttl is None else now + self._ttl))
            except (sqlite3.Error, KeyError, TypeError, ValueError) as exc:
                raise PersistenceError(f"idempotency write failed: {type(exc).__name__}") from exc

    def purge_expired(self) -> int:
        with self._lock:
            try:
                cur = self._conn.execute(
                    "DELETE FROM director_core_idempotency WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (self._clock(),))
                return cur.rowcount
            except sqlite3.Error as exc:
                raise PersistenceError(f"idempotency purge failed: {type(exc).__name__}") from exc

    def close(self) -> None:
        self._conn.close()


class SqliteRevisionManager(RevisionManager):
    """與 :class:`RevisionManager` 同一套規則；每次成功變更後把受影響物件寫入 SQLite，啟動時還原。"""

    def __init__(self, path: str | Path, *, id_field: str = "shot_id", **kw: Any) -> None:
        super().__init__(None, id_field=id_field, **kw)
        self._conn = _connect(path)
        self._load()

    # -- load / save --------------------------------------------------------
    def _load(self) -> None:
        try:
            for oid, rec_json in self._conn.execute("SELECT object_id, record_json FROM director_core_objects"):
                rec = json.loads(rec_json)
                if not isinstance(rec, dict) or not isinstance(rec.get("state"), dict) or "history" not in rec:
                    raise ValueError("malformed record")
                self._objects[oid] = rec
            for oid, deps_json in self._conn.execute("SELECT object_id, deps_json FROM director_core_dependencies"):
                deps = json.loads(deps_json)
                if not isinstance(deps, list):
                    raise ValueError("malformed dependencies")
                self.document[SECTION]["dependencies"][oid] = deps
        except (sqlite3.Error, ValueError) as exc:
            raise PersistenceError(f"cannot restore director core state: {type(exc).__name__}") from exc

    def _save_object(self, object_id: str) -> None:
        rec = self._objects[object_id]
        pid = rec["state"].get("project_id")
        self._conn.execute(
            "INSERT OR REPLACE INTO director_core_objects VALUES (?,?,?,?)",
            (object_id, None if pid is None else str(pid), json.dumps(rec, default=str), self._clock()))

    def _save_deps(self, object_id: str) -> None:
        self._conn.execute("INSERT OR REPLACE INTO director_core_dependencies VALUES (?,?)",
                           (object_id, json.dumps(self.document[SECTION]["dependencies"].get(object_id, []))))

    def _persisted(self, object_id: str, fn: Callable[[], Any], *, deps: bool = False) -> Any:
        """執行變更；寫入失敗時回滾記憶體並擲 PersistenceError（fail-closed）。"""
        with self._lock:
            before_rec = deepcopy(self._objects.get(object_id))
            before_deps = deepcopy(self.document[SECTION]["dependencies"].get(object_id))
            result = fn()
            try:
                if object_id in self._objects:
                    self._save_object(object_id)
                if deps:
                    self._save_deps(object_id)
            except (sqlite3.Error, TypeError, ValueError) as exc:
                if before_rec is None:
                    self._objects.pop(object_id, None)
                else:
                    self._objects[object_id] = before_rec
                d = self.document[SECTION]["dependencies"]
                if before_deps is None:
                    d.pop(object_id, None)
                else:
                    d[object_id] = before_deps
                raise PersistenceError(f"persist failed, change rolled back: {type(exc).__name__}") from exc
            return result

    # -- mutators -----------------------------------------------------------
    def create(self, object_id, state, *, revision=1, actor=None):
        return self._persisted(object_id, lambda: super(SqliteRevisionManager, self).create(
            object_id, state, revision=revision, actor=actor))

    def apply_change(self, object_id, expected_revision, changes, *, actor=None):
        return self._persisted(object_id, lambda: super(SqliteRevisionManager, self).apply_change(
            object_id, expected_revision, changes, actor=actor))

    def _set_locks(self, object_id, fields, expected_revision, actor, *, add):
        return self._persisted(object_id, lambda: super(SqliteRevisionManager, self)._set_locks(
            object_id, fields, expected_revision, actor, add=add))

    def snapshot(self, object_id, *, label=None, actor=None):
        return self._persisted(object_id, lambda: super(SqliteRevisionManager, self).snapshot(
            object_id, label=label, actor=actor))

    def restore(self, object_id, snapshot_id, expected_revision, *, actor=None):
        return self._persisted(object_id, lambda: super(SqliteRevisionManager, self).restore(
            object_id, snapshot_id, expected_revision, actor=actor))

    def add_dependency(self, object_id, depends_on, *, actor=None):
        return self._persisted(object_id, lambda: super(SqliteRevisionManager, self).add_dependency(
            object_id, depends_on, actor=actor), deps=True)

    def close(self) -> None:
        self._conn.close()
