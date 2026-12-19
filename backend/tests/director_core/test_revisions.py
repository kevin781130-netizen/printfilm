"""KNIFE 01-C：Revision Manager 測試（含對 K01-D ShotRevisionStore 介面的符合性）。"""
from __future__ import annotations

import json
import threading

import pytest

from app.director_core import revisions as rv
from app.director_core.revisions import (
    DependencyError, LockedFieldError, ObjectNotFound, RevisionConflict, RevisionManager, SnapshotNotFound,
)

SID = "shot_" + "a" * 32


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self):
        self.t += 1
        return self.t


@pytest.fixture
def m():
    mgr = RevisionManager(clock=Clock())
    mgr.create(SID, {"project_id": 7, "title": "t0", "fps": 24, "director_mode": "music_video"}, actor="u1")
    return mgr


# ------------------------------------------------------------ create / get
def test_create_sets_id_revision_and_history(m):
    s = m.get(SID)
    assert (s["shot_id"], s["revision"], s["locked_fields"], s["project_id"]) == (SID, 1, [], 7)
    h = m.history(SID)
    assert len(h) == 1 and h[0]["kind"] == "create" and h[0]["actor"] == "u1" and h[0]["revision"] == 1
    assert m.get("nope") is None
    with pytest.raises(RevisionConflict):
        m.create(SID, {})
    with pytest.raises(LockedFieldError):
        m.create("shot_" + "b" * 32, {"shot_id": SID})
    with pytest.raises(ValueError):
        m.create("", {})


def test_get_returns_copy(m):
    s = m.get(SID)
    s["title"] = "hacked"
    assert m.get(SID)["title"] == "t0"


# ------------------------------------------------------------ apply_change
def test_each_change_bumps_revision_and_writes_history(m):
    s2 = m.apply_change(SID, 1, {"title": "t1"}, actor="alice")
    s3 = m.apply_change(SID, 2, {"title": "t2", "emotion": "sad"}, actor="bob")
    assert (s2["revision"], s3["revision"]) == (2, 3)
    h = m.history(SID)
    assert [e["revision"] for e in h] == [1, 2, 3]
    e = h[2]
    assert e["kind"] == "change" and e["actor"] == "bob" and e["from_revision"] == 2 and isinstance(e["at"], float)
    assert e["changes"]["title"] == {"before": "t1", "after": "t2", "added": False, "removed": False}
    assert e["changes"]["emotion"] == {"before": None, "after": "sad", "added": True, "removed": False}


def test_object_id_never_changes(m):
    m.apply_change(SID, 1, {"title": "x"})
    m.apply_change(SID, 2, {"shot_id": SID, "title": "y"})  # 同值允許（忽略）
    assert m.get(SID)["shot_id"] == SID
    with pytest.raises(LockedFieldError) as ei:
        m.apply_change(SID, 3, {"shot_id": "shot_" + "c" * 32})
    assert ei.value.code == "FIELD_LOCKED"
    assert m.get(SID)["shot_id"] == SID and m.get(SID)["revision"] == 3


def test_stale_expected_revision_is_conflict_and_changes_nothing(m):
    m.apply_change(SID, 1, {"title": "t1"})
    before = m.get(SID)
    with pytest.raises(RevisionConflict) as ei:
        m.apply_change(SID, 1, {"title": "late"})
    assert ei.value.code == "REVISION_CONFLICT" and ei.value.details == {"expected": 1, "actual": 2}
    assert m.get(SID) == before and len(m.history(SID)) == 2
    with pytest.raises(RevisionConflict):
        m.apply_change(SID, 99, {"title": "future"})


def test_noop_change_does_not_bump(m):
    s = m.apply_change(SID, 1, {"title": "t0"})
    assert s["revision"] == 1 and len(m.history(SID)) == 1


def test_system_fields_cannot_be_written_via_changes(m):
    for bad in ({"revision": 50}, {"locked_fields": ["x"]}):
        with pytest.raises(LockedFieldError):
            m.apply_change(SID, 1, bad)
    assert m.get(SID)["revision"] == 1


@pytest.mark.parametrize("args", [(SID, -1, {"a": 1}), (SID, "1", {"a": 1}), (SID, True, {"a": 1}),
                                  (SID, 1, {}), (SID, 1, None), (SID, 1, ["a"])])
def test_bad_arguments_raise_valueerror(m, args):
    with pytest.raises(ValueError):
        m.apply_change(*args)  # type: ignore[arg-type]


def test_unknown_object(m):
    with pytest.raises(ObjectNotFound):
        m.apply_change("nope", 1, {"a": 1})
    with pytest.raises(ObjectNotFound):
        m.history("nope")


# ------------------------------------------------------------ locked fields
def test_locked_field_rejects_write_but_others_ok(m):
    s = m.lock_fields(SID, ["fps", "director_mode"], 1, actor="lead")
    assert s["revision"] == 2 and s["locked_fields"] == ["director_mode", "fps"]
    with pytest.raises(LockedFieldError) as ei:
        m.apply_change(SID, 2, {"fps": 30, "title": "ok?"})
    assert ei.value.code == "FIELD_LOCKED" and ei.value.details == {"fields": ["fps"]}
    st = m.get(SID)
    assert st["fps"] == 24 and st["title"] == "t0" and st["revision"] == 2  # 全有或全無
    assert m.apply_change(SID, 2, {"title": "fine"})["revision"] == 3
    m.unlock_fields(SID, ["fps"], 3)
    assert m.apply_change(SID, 4, {"fps": 30})["fps"] == 30
    assert [e["kind"] for e in m.history(SID)][-4:] == ["lock", "change", "unlock", "change"]


def test_lock_validation_and_idempotence(m):
    with pytest.raises(ValueError):
        m.lock_fields(SID, [], 1)
    for sysf in ("shot_id", "revision", "locked_fields"):
        with pytest.raises(ValueError):
            m.lock_fields(SID, [sysf], 1)
    with pytest.raises(RevisionConflict):
        m.lock_fields(SID, ["fps"], 9)
    m.lock_fields(SID, ["fps"], 1)
    assert m.lock_fields(SID, ["fps"], 2)["revision"] == 2  # 已鎖定：不遞增
    assert m.unlock_fields(SID, ["title"], 2)["revision"] == 2  # 本來就沒鎖


# ------------------------------------------------------------ snapshot / restore
def test_snapshot_restore_is_new_revision_and_history_is_append_only(m):
    m.apply_change(SID, 1, {"title": "A"})
    snap = m.snapshot(SID, label="good", actor="u")            # rev 2
    assert snap["revision"] == 2 and "state" not in snap and m.get(SID)["revision"] == 2  # snapshot 不遞增
    m.apply_change(SID, 2, {"title": "B", "emotion": "angry"})  # rev 3
    m.apply_change(SID, 3, {"fps": 30})                          # rev 4
    hist_before = m.history(SID)
    out = m.restore(SID, snap["snapshot_id"], 4, actor="u2")
    assert out["revision"] == 5                                   # 新的一版，不是退回 2
    assert (out["title"], out["fps"]) == ("A", 24) and "emotion" not in out and out["shot_id"] == SID
    hist = m.history(SID)
    assert hist[: len(hist_before)] == hist_before               # 舊歷史逐字不變
    last = hist[-1]
    assert last["kind"] == "restore" and last["restored_revision"] == 2 and last["snapshot_id"] == snap["snapshot_id"]
    assert last["changes"]["emotion"]["removed"] is True
    assert m.list_snapshots(SID)[0]["snapshot_id"] == snap["snapshot_id"]  # snapshot 仍在，可再次還原


def test_restore_errors(m):
    snap = m.snapshot(SID)
    m.apply_change(SID, 1, {"title": "x"})
    with pytest.raises(RevisionConflict):
        m.restore(SID, snap["snapshot_id"], 1)
    with pytest.raises(SnapshotNotFound):
        m.restore(SID, "snap_missing", 2)
    assert m.restore(SID, snap["snapshot_id"], 2)["revision"] == 3
    # 內容已一致 → 不再產生新版
    assert m.restore(SID, snap["snapshot_id"], 3)["revision"] == 3


def test_restore_never_touches_lock_config_and_respects_locks(m):
    snap = m.snapshot(SID)                                   # snapshot 時沒有鎖
    m.apply_change(SID, 1, {"fps": 30})
    m.lock_fields(SID, ["fps"], 2)
    with pytest.raises(LockedFieldError):                    # 還原會改到 fps（已鎖）→ 拒絕
        m.restore(SID, snap["snapshot_id"], 3)
    m.unlock_fields(SID, ["fps"], 3)
    out = m.restore(SID, snap["snapshot_id"], 4)
    assert out["fps"] == 24 and out["locked_fields"] == []   # 鎖定設定以目前為準


def test_snapshot_cap_is_50_and_drop_is_recorded(m):
    ids_ = [m.snapshot(SID, label=str(i))["snapshot_id"] for i in range(53)]
    snaps = m.list_snapshots(SID)
    assert len(snaps) == 50 and [s["snapshot_id"] for s in snaps] == ids_[3:]
    dropped = m.dropped_snapshots(SID)
    assert [d["snapshot_id"] for d in dropped] == ids_[:3] and dropped[0]["reason"] == "snapshot_limit"
    assert sum(1 for e in m.history(SID) if e["kind"] == "snapshot_dropped") == 3
    with pytest.raises(SnapshotNotFound):
        m.restore(SID, ids_[0], 1)
    assert len(RevisionManager(max_snapshots=2).document["director_core"]["objects"]) == 0
    with pytest.raises(ValueError):
        RevisionManager(max_snapshots=0)


# ------------------------------------------------------------ dependencies
def test_dependencies(m):
    a1, a2, s2 = "asset_" + "1" * 32, "asset_" + "2" * 32, "shot_" + "b" * 32
    m.add_dependency(SID, a1, actor="u")
    m.add_dependency(SID, a2)
    m.add_dependency(s2, a1)
    m.add_dependency(SID, a1)  # 重複：無效果
    assert m.get_dependencies(SID) == [a1, a2]
    assert m.get_dependents(a1) == sorted([SID, s2]) and m.get_dependents(a2) == [SID] and m.get_dependents("x") == []
    assert [e["kind"] for e in m.history(SID)].count("dependency_added") == 2
    assert m.get(SID)["revision"] == 1  # 依賴記錄不遞增 revision


def test_dependency_rejects_self_and_cycles():
    m = RevisionManager()
    m.add_dependency("a", "b")
    m.add_dependency("b", "c")
    for pair in (("a", "a"), ("c", "a"), ("b", "a")):
        with pytest.raises(DependencyError):
            m.add_dependency(*pair)
    with pytest.raises(ValueError):
        m.add_dependency("", "a")


# ------------------------------------------------------------ storage
def test_document_is_json_serialisable_and_rehydrates():
    doc: dict = {"nodes": []}
    m1 = RevisionManager(doc, clock=Clock())
    m1.create(SID, {"title": "t"})
    m1.apply_change(SID, 1, {"title": "u"})
    snap = m1.snapshot(SID)
    m1.add_dependency(SID, "asset_" + "1" * 32)
    doc2 = json.loads(json.dumps(doc))
    assert doc2["nodes"] == [] and set(doc2["director_core"]) == {"objects", "dependencies"}
    m2 = RevisionManager(doc2)
    assert m2.get(SID)["title"] == "u" and len(m2.history(SID)) == len(m1.history(SID))
    assert m2.apply_change(SID, 2, {"title": "v"})["revision"] == 3
    assert m2.restore(SID, snap["snapshot_id"], 3)["title"] == "u"


def test_concurrent_writers_serialize_with_exactly_one_winner_per_revision():
    m = RevisionManager()
    m.create(SID, {"n": 0})
    wins, conflicts = [], []

    def worker(i):
        try:
            m.apply_change(SID, 1, {"n": i})
            wins.append(i)
        except RevisionConflict:
            conflicts.append(i)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(1, 21)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(wins) == 1 and len(conflicts) == 19 and m.get(SID)["revision"] == 2


# ------------------------------------------------------------ K01-D 介面符合性
def test_exceptions_carry_codes_expected_by_dispatcher():
    assert RevisionConflict("x").code == "REVISION_CONFLICT"
    assert LockedFieldError("x").code == "FIELD_LOCKED"
    assert rv.ObjectNotFound("x").code == "NOT_FOUND"


def test_matches_shot_revision_store_protocol_shape(m):
    import inspect

    sig = inspect.signature(m.apply_change)
    assert list(sig.parameters) == ["object_id", "expected_revision", "changes", "actor"]
    assert sig.parameters["actor"].kind is inspect.Parameter.KEYWORD_ONLY
    assert m.get(SID)["revision"] == 1 and isinstance(m.history(SID), list)
