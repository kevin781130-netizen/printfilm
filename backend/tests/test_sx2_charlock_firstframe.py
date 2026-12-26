"""S-x2（W2925）：角色鎖證據閘＋首幀必填閘測試（TDD）。假 DB／假 enqueue，不碰 GPU、不連 DB。

W2：派發必綁角色鎖臉證據（LockRecord 存在、屬該角色、含帶 sha256 的核准影像）——缺證據拒發。
W3：無綁定首幀一律不許派發（FIRST_FRAME_REQUIRED 409，不再可選）；UI／狀態機同步見 frontend。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.printfilm_studio import production_dispatch as pd
from app.printfilm_studio.production_dispatch import (
    ProductionDispatchError,
    resolve_character_lock_gate,
    resolve_first_frame_gate,
)
from tests.test_first_frame_dispatch import FF1, PREVIS, SID, Env, sha


def lock_record(character_id=1, images=None, **over):
    data = {
        "project_id": 7,
        "character_id": character_id,
        "costume_version": "v1",
        "approved_images": images if images is not None
        else [{"filename": "f1.png", "sha256": "a" * 64, "received_at": 1.0}],
        "locked_at": 1.0,
        "lock_hash": "h",
    }
    data.update(over)
    return SimpleNamespace(**data)


# ── 純函式：resolve_character_lock_gate（注入樁，零真鎖檔） ──────────────────

def test_gate_passes_without_characters():
    assert resolve_character_lock_gate({"prompt": "x"}, SID, 7, lock_reader=lambda p, c: None) == []


def test_gate_missing_lock_is_rejected():
    with pytest.raises(ProductionDispatchError) as e:
        resolve_character_lock_gate({"characters": ["1"]}, SID, 7, lock_reader=lambda p, c: None)
    assert e.value.code == "CHARACTER_LOCK_MISSING" and e.value.status == 422


def test_gate_lock_of_other_character_is_mismatch():
    with pytest.raises(ProductionDispatchError) as e:
        resolve_character_lock_gate({"characters": ["1"]}, SID, 7,
                                    lock_reader=lambda p, c: lock_record(character_id=2))
    assert e.value.code == "CHARACTER_LOCK_MISMATCH" and e.value.status == 409


def test_gate_empty_approved_images_is_missing():
    with pytest.raises(ProductionDispatchError) as e:
        resolve_character_lock_gate({"characters": ["1"]}, SID, 7,
                                    lock_reader=lambda p, c: lock_record(images=[]))
    assert e.value.code == "CHARACTER_LOCK_MISSING" and e.value.status == 422


def test_gate_image_without_sha_is_invalid():
    with pytest.raises(ProductionDispatchError) as e:
        resolve_character_lock_gate({"characters": ["1"]}, SID, 7,
                                    lock_reader=lambda p, c: lock_record(images=[{"filename": "f.png"}]))
    assert e.value.code == "CHARACTER_LOCK_EVIDENCE_INVALID" and e.value.status == 422


def test_gate_valid_lock_returns_refs():
    refs = resolve_character_lock_gate({"characters": ["1", 2]}, SID, 7,
                                       lock_reader=lambda p, c: lock_record(character_id=int(c)))
    assert len(refs) == 2
    assert refs[0]["character_id"] == "1" and refs[1]["character_id"] == "2"


def test_gate_dict_character_entry_normalized():
    refs = resolve_character_lock_gate({"character_ids": [{"character_id": 3}]}, SID, 7,
                                       lock_reader=lambda p, c: lock_record(character_id=3))
    assert len(refs) == 1 and refs[0]["character_id"] == "3"


def test_gate_unknown_character_entry_is_invalid():
    with pytest.raises(ProductionDispatchError) as e:
        resolve_character_lock_gate({"characters": [{"name": "x"}]}, SID, 7,
                                    lock_reader=lambda p, c: lock_record())
    assert e.value.code == "CHARACTER_LOCK_EVIDENCE_INVALID"


def test_gate_non_list_characters_is_invalid():
    with pytest.raises(ProductionDispatchError) as e:
        resolve_character_lock_gate({"characters": "1"}, SID, 7, lock_reader=lambda p, c: None)
    assert e.value.code == "CHARACTER_LOCK_EVIDENCE_INVALID"


def test_gate_union_of_characters_and_character_ids():
    # S-x2 P2：characters=[] 不得跳過 character_ids——兩欄位聯集去重（保序）、逐一驗證。
    calls: list = []

    def reader(p, c):
        calls.append(c)
        return lock_record(character_id=int(c))

    refs = resolve_character_lock_gate({"characters": [], "character_ids": ["8", "8", 9]},
                                       SID, 7, lock_reader=reader)
    assert calls == ["8", "9"]  # 去重、保序
    assert len(refs) == 2


def test_gate_non_numeric_character_id_is_invalid():
    # S-x2 P3：非法參照（路徑注入／負數／非整數／bool）在拼鎖檔路徑前即拒（fail-closed）。
    for bad in ("../../etc", "-1", "1.5", " 1", "1a", "１", 1.5, True, -1):
        with pytest.raises(ProductionDispatchError) as e:
            resolve_character_lock_gate({"characters": [bad]}, SID, 7,
                                        lock_reader=lambda p, c: pytest.fail("reader must not run for invalid id"))
        assert e.value.code == "CHARACTER_LOCK_EVIDENCE_INVALID", bad


# ── 純函式：首幀必填（W3：不再可選） ─────────────────────────────────────────

def test_pure_first_frame_gate_rejects_without_first_frame():
    with pytest.raises(ProductionDispatchError) as e:
        resolve_first_frame_gate({"prompt": "x"}, SID, 1, None)
    assert e.value.code == "FIRST_FRAME_REQUIRED" and e.value.status == 409


# ── 派發漏斗：缺鎖證據／無首幀一律 enqueue 前拒發 ───────────────────────────

@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


async def rejected_dispatch(env, code, status, **over):
    with pytest.raises(ProductionDispatchError) as e:
        await env.dispatch(**over)
    assert (e.value.code, e.value.status) == (code, status)
    assert env.calls["enqueue"] == []  # 所有拒絕都發生在 enqueue 之前


@pytest.mark.asyncio
async def test_dispatch_without_lock_evidence_is_rejected(env, monkeypatch):
    env.document["production"]["shots"][SID]["characters"] = ["1"]
    monkeypatch.setattr(pd, "_read_turnaround_lock", lambda p, c: None)
    await rejected_dispatch(env, "CHARACTER_LOCK_MISSING", 422)


@pytest.mark.asyncio
async def test_dispatch_with_other_character_lock_is_rejected(env, monkeypatch):
    env.document["production"]["shots"][SID]["characters"] = ["1"]
    monkeypatch.setattr(pd, "_read_turnaround_lock", lambda p, c: lock_record(character_id=99))
    await rejected_dispatch(env, "CHARACTER_LOCK_MISMATCH", 409)


@pytest.mark.asyncio
async def test_dispatch_with_valid_lock_passes(env, monkeypatch):
    env.document["production"]["shots"][SID]["characters"] = ["1"]
    monkeypatch.setattr(pd, "_read_turnaround_lock", lambda p, c: lock_record(character_id=1))
    out = await env.dispatch()
    assert env.calls["enqueue"] and out["first_frame_used"] is True


@pytest.mark.asyncio
async def test_dispatch_without_first_frame_is_rejected_sx2(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, first_frame=False)
    await rejected_dispatch(env, "FIRST_FRAME_REQUIRED", 409, expected_first_frame_sha256=None)


@pytest.mark.asyncio
async def test_legacy_shot_without_characters_unchanged(env, monkeypatch):
    # 舊鏡頭（無 characters 宣告）：鎖閘通過、行為不變（首幀閘仍必填）。
    monkeypatch.setattr(pd, "_read_turnaround_lock",
                        lambda p, c: pytest.fail("lock reader must not run without characters"))
    out = await env.dispatch()
    assert out["first_frame_used"] is True