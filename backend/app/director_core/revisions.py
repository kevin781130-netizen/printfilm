"""KNIFE 01-C Revision Manager：revision／history／snapshot／restore／locked_fields／dependency。

- 儲存：純 dict 文件（可直接放進 production canvas document 的 ``director_core`` 區段；不碰 DB、不 ALTER）。
  ``RevisionManager(document)`` 會就地讀寫 ``document["director_core"]``，內容全為 JSON 可序列化型別。
- 實作 K01-D ``dispatcher.ShotRevisionStore``：``get`` / ``apply_change(object_id, expected_revision, changes, *, actor)`` /
  ``history``。例外帶 ``code`` 屬性（K01-D ``classify_store_error`` 以此轉 HTTP 409）：
  ``RevisionConflict.code == "REVISION_CONFLICT"``、``LockedFieldError.code == "FIELD_LOCKED"``。
- 規則：每次實際變更 revision +1 並寫入 history；物件 ID 永遠不變；restore 算一次新的 revision 且不改寫歷史；
  snapshot 上限 50（超過丟最舊並留紀錄）。
"""
from __future__ import annotations

import threading
import time
import uuid
from copy import deepcopy
from typing import Any, Callable, Optional

SECTION = "director_core"
MAX_SNAPSHOTS = 50
LOCKED_FIELDS_KEY = "locked_fields"
# 只能經 apply_change 以外的專用方法／內部遞增修改；project_id 為 shot 專案歸屬，
# K01-P1-2-FIX-3（P3-3）：不可變，防止跨專案注入。
IMMUTABLE_KEYS = ("revision", LOCKED_FIELDS_KEY, "project_id")


# ------------------------------------------------------------------ errors
class DirectorCoreError(Exception):
    code = "DIRECTOR_CORE_ERROR"
    details: Any = None


class RevisionConflict(DirectorCoreError):
    """expected_revision 與目前 revision 不符 → HTTP 409。"""

    code = "REVISION_CONFLICT"

    def __init__(self, message: str, *, expected: Optional[int] = None, actual: Optional[int] = None):
        super().__init__(message)
        self.details = {"expected": expected, "actual": actual}


class LockedFieldError(DirectorCoreError):
    """變更碰到 locked_fields、ID 或系統欄位 → HTTP 409。"""

    code = "FIELD_LOCKED"

    def __init__(self, message: str, *, fields: Optional[list[str]] = None):
        super().__init__(message)
        self.details = {"fields": sorted(fields or [])}


class ObjectNotFound(DirectorCoreError, LookupError):
    code = "NOT_FOUND"


class SnapshotNotFound(DirectorCoreError, LookupError):
    code = "SNAPSHOT_NOT_FOUND"


class DependencyError(DirectorCoreError, ValueError):
    code = "DEPENDENCY_ERROR"


_MISSING = object()


def _check_revision(value: Any, name: str = "expected_revision") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative int, got {value!r}")
    return value


def _diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for k in sorted(set(before) | set(after)):
        b, a = before.get(k, _MISSING), after.get(k, _MISSING)
        if b is _MISSING or a is _MISSING or b != a:
            out[k] = {
                "before": None if b is _MISSING else deepcopy(b),
                "after": None if a is _MISSING else deepcopy(a),
                "added": b is _MISSING,
                "removed": a is _MISSING,
            }
    return out


class RevisionManager:
    def __init__(
        self,
        document: Optional[dict[str, Any]] = None,
        *,
        id_field: str = "shot_id",
        max_snapshots: int = MAX_SNAPSHOTS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if max_snapshots < 1:
            raise ValueError("max_snapshots must be >= 1")
        self.document: dict[str, Any] = document if document is not None else {}
        sec = self.document.setdefault(SECTION, {})
        sec.setdefault("objects", {})
        sec.setdefault("dependencies", {})
        self._id_field = id_field
        self._max = max_snapshots
        self._clock = clock
        self._lock = threading.RLock()

    # ---------------------------------------------------------------- internals
    @property
    def _objects(self) -> dict[str, Any]:
        return self.document[SECTION]["objects"]

    def _rec(self, object_id: str) -> dict[str, Any]:
        rec = self._objects.get(object_id)
        if rec is None:
            raise ObjectNotFound(f"object not found: {object_id}")
        return rec

    def _log(self, rec: dict[str, Any], kind: str, actor: Optional[str], **extra: Any) -> dict[str, Any]:
        entry = {"kind": kind, "revision": rec["state"]["revision"], "actor": actor, "at": self._clock(), **extra}
        rec["history"].append(entry)
        return entry

    @staticmethod
    def _locked(rec: dict[str, Any]) -> set[str]:
        return set(rec["state"].get(LOCKED_FIELDS_KEY) or [])

    # ---------------------------------------------------------------- create / get / history
    def create(self, object_id: str, state: dict[str, Any], *, revision: int = 1,
               actor: Optional[str] = None) -> dict[str, Any]:
        if not isinstance(object_id, str) or not object_id:
            raise ValueError("object_id must be a non-empty string")
        _check_revision(revision, "revision")
        with self._lock:
            if object_id in self._objects:
                raise RevisionConflict(f"object already exists: {object_id}")
            st = deepcopy(state)
            existing = st.get(self._id_field, object_id)
            if existing != object_id:
                raise LockedFieldError(f"{self._id_field} must equal object_id", fields=[self._id_field])
            st[self._id_field] = object_id
            st["revision"] = revision
            st.setdefault(LOCKED_FIELDS_KEY, [])
            rec = {"state": st, "history": [], "snapshots": [], "dropped_snapshots": []}
            self._objects[object_id] = rec
            self._log(rec, "create", actor, changes=_diff({}, st))
            return deepcopy(st)

    def get(self, object_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            rec = self._objects.get(object_id)
            return deepcopy(rec["state"]) if rec else None

    def history(self, object_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._rec(object_id)["history"])

    # ---------------------------------------------------------------- apply_change
    def apply_change(self, object_id: str, expected_revision: int, changes: dict[str, Any], *,
                     actor: Optional[str] = None) -> dict[str, Any]:
        _check_revision(expected_revision)
        if not isinstance(changes, dict) or not changes:
            raise ValueError("changes must be a non-empty dict")
        with self._lock:
            rec = self._rec(object_id)
            state = rec["state"]
            if expected_revision != state["revision"]:
                raise RevisionConflict(
                    f"stale expected_revision {expected_revision}; actual {state['revision']}",
                    expected=expected_revision, actual=state["revision"],
                )
            id_touch = [self._id_field] if self._id_field in changes and changes[self._id_field] != object_id else []
            sys_touch = [k for k in IMMUTABLE_KEYS if k in changes]
            locked_touch = [k for k in changes if k in self._locked(rec)]
            blocked = id_touch + sys_touch + locked_touch
            if blocked:
                raise LockedFieldError(f"locked or immutable fields: {sorted(set(blocked))}", fields=blocked)
            effective = {k: v for k, v in changes.items() if k != self._id_field}
            new_state = {**state, **deepcopy(effective)}
            diff = _diff(state, new_state)
            if not diff:  # 實際沒有任何值改變 → 不算變更，不遞增、不寫 history
                return deepcopy(state)
            new_state["revision"] = state["revision"] + 1
            rec["state"] = new_state
            self._log(rec, "change", actor, from_revision=state["revision"], changes=diff)
            return deepcopy(new_state)

    # ---------------------------------------------------------------- locked fields
    def lock_fields(self, object_id: str, fields: list[str], expected_revision: int, *,
                    actor: Optional[str] = None) -> dict[str, Any]:
        return self._set_locks(object_id, fields, expected_revision, actor, add=True)

    def unlock_fields(self, object_id: str, fields: list[str], expected_revision: int, *,
                      actor: Optional[str] = None) -> dict[str, Any]:
        return self._set_locks(object_id, fields, expected_revision, actor, add=False)

    def _set_locks(self, object_id, fields, expected_revision, actor, *, add: bool) -> dict[str, Any]:
        _check_revision(expected_revision)
        if not fields or not all(isinstance(f, str) and f for f in fields):
            raise ValueError("fields must be a non-empty list of names")
        if self._id_field in fields or "revision" in fields or LOCKED_FIELDS_KEY in fields:
            raise ValueError("system fields are always immutable and cannot be (un)locked")
        with self._lock:
            rec = self._rec(object_id)
            state = rec["state"]
            if expected_revision != state["revision"]:
                raise RevisionConflict("stale expected_revision", expected=expected_revision, actual=state["revision"])
            cur = list(state.get(LOCKED_FIELDS_KEY) or [])
            new = sorted(set(cur) | set(fields)) if add else sorted(set(cur) - set(fields))
            if new == sorted(cur):
                return deepcopy(state)
            new_state = {**state, LOCKED_FIELDS_KEY: new, "revision": state["revision"] + 1}
            rec["state"] = new_state
            self._log(rec, "lock" if add else "unlock", actor, from_revision=state["revision"],
                      changes=_diff(state, new_state))
            return deepcopy(new_state)

    # ---------------------------------------------------------------- snapshot / restore
    def snapshot(self, object_id: str, *, label: Optional[str] = None, actor: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            rec = self._rec(object_id)
            snap = {
                "snapshot_id": f"snap_{uuid.uuid4().hex}", "revision": rec["state"]["revision"],
                "label": label, "at": self._clock(), "actor": actor, "state": deepcopy(rec["state"]),
            }
            rec["snapshots"].append(snap)
            while len(rec["snapshots"]) > self._max:
                old = rec["snapshots"].pop(0)
                dropped = {"snapshot_id": old["snapshot_id"], "revision": old["revision"],
                           "dropped_at": self._clock(), "reason": "snapshot_limit"}
                rec["dropped_snapshots"].append(dropped)
                self._log(rec, "snapshot_dropped", actor, **{k: dropped[k] for k in ("snapshot_id", "reason")},
                          snapshot_revision=old["revision"])
            return {k: v for k, v in deepcopy(snap).items() if k != "state"}

    def list_snapshots(self, object_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [{k: v for k, v in deepcopy(s).items() if k != "state"} for s in self._rec(object_id)["snapshots"]]

    def dropped_snapshots(self, object_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._rec(object_id)["dropped_snapshots"])

    def restore(self, object_id: str, snapshot_id: str, expected_revision: int, *,
                actor: Optional[str] = None) -> dict[str, Any]:
        """還原到 snapshot 的內容，但 revision 是「目前 +1」（新的一版）；歷史只追加不改寫。
        locked_fields 設定與物件 ID 不隨 snapshot 還原；若還原會改到目前鎖定的欄位 → LockedFieldError。"""
        _check_revision(expected_revision)
        with self._lock:
            rec = self._rec(object_id)
            state = rec["state"]
            if expected_revision != state["revision"]:
                raise RevisionConflict("stale expected_revision", expected=expected_revision, actual=state["revision"])
            snap = next((s for s in rec["snapshots"] if s["snapshot_id"] == snapshot_id), None)
            if snap is None:
                raise SnapshotNotFound(f"snapshot not found (or dropped): {snapshot_id}")
            target = deepcopy(snap["state"])
            target[self._id_field] = object_id
            target[LOCKED_FIELDS_KEY] = list(state.get(LOCKED_FIELDS_KEY) or [])
            if "project_id" in state:
                # K01-P1-2-FIX-3（P3-3）：專案歸屬不隨 snapshot 還原（restore 不得改 project_id）。
                target["project_id"] = state["project_id"]
            target["revision"] = state["revision"]  # 比較時忽略 revision
            diff = _diff(state, target)
            if not diff:
                return deepcopy(state)
            hit = [k for k in diff if k in self._locked(rec)]
            if hit:
                raise LockedFieldError(f"restore would change locked fields: {sorted(hit)}", fields=hit)
            target["revision"] = state["revision"] + 1
            rec["state"] = target
            self._log(rec, "restore", actor, from_revision=state["revision"], snapshot_id=snapshot_id,
                      restored_revision=snap["revision"], changes=diff)
            return deepcopy(target)

    # ---------------------------------------------------------------- dependencies
    def add_dependency(self, object_id: str, depends_on: str, *, actor: Optional[str] = None) -> None:
        """記錄 ``object_id`` 依賴 ``depends_on``（例如 shot 依賴 asset）。重複加入無效果；自我依賴與循環拒絕。"""
        for v in (object_id, depends_on):
            if not isinstance(v, str) or not v:
                raise ValueError("ids must be non-empty strings")
        if object_id == depends_on:
            raise DependencyError("object cannot depend on itself")
        with self._lock:
            deps = self.document[SECTION]["dependencies"]
            if self._reaches(depends_on, object_id):
                raise DependencyError(f"dependency cycle: {depends_on} already depends on {object_id}")
            lst = deps.setdefault(object_id, [])
            if depends_on in lst:
                return
            lst.append(depends_on)
            rec = self._objects.get(object_id)
            if rec is not None:
                self._log(rec, "dependency_added", actor, depends_on=depends_on)

    def _reaches(self, start: str, target: str) -> bool:
        deps = self.document[SECTION]["dependencies"]
        seen, stack = set(), [start]
        while stack:
            cur = stack.pop()
            if cur == target:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(deps.get(cur, []))
        return False

    def get_dependencies(self, object_id: str) -> list[str]:
        with self._lock:
            return list(self.document[SECTION]["dependencies"].get(object_id, []))

    def get_dependents(self, object_id: str) -> list[str]:
        """直接依賴 ``object_id`` 的物件（排序，穩定）。"""
        with self._lock:
            return sorted(o for o, ds in self.document[SECTION]["dependencies"].items() if object_id in ds)
