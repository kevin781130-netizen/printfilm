"""FP180-A12 CPU 合約測試：角色定稿包／重生影響／H3 槽位分配／relay 驗證模型。

沿用既有真實物件：character_slot_model.SLOT_SPECS（face_closeup 可選槽）、
character_turnaround_service.TurnaroundSpec、reference_bundle.compute_asset_set_digest。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.character_contract import (
    CharacterContractError,
    allocate_h3_ref_slots,
    build_character_finalization_package,
    build_finalization_packages,
    mark_regeneration_impact,
    package_from_reference_bundle_character,
    package_from_turnaround,
    validate_relay_settings,
)
from app.services.character_slot_model import OPTIONAL_SLOTS, REQUIRED_SLOTS, SLOT_BY_KEY
from app.services.character_turnaround_service import TurnaroundSpec
from app.services.reference_bundle import compute_asset_set_digest


def _char(**overrides):
    base = {
        "character_id": "c1", "name": "主角",
        "slots": {
            "front": {"version": "v1", "asset_id": "a-front"},
            "side": {"version": "v1", "asset_id": "a-side"},
            "back": {"version": "v1", "asset_id": "a-back"},
            "face_closeup": {"version": "v1", "asset_id": "a-closeup"},
        },
        "voice_version": "voice-7", "costume_version": "v2", "prop_versions": [{"name": "劍", "version": "v1"}],
    }
    base.update(overrides)
    return base


# ---------- K03 槽位語意相容（真實規格物件） ----------

def test_k03_slots_alignment_with_real_specs():
    assert set(REQUIRED_SLOTS) == {"front", "side", "back"}
    assert "face_closeup" in OPTIONAL_SLOTS
    assert SLOT_BY_KEY["face_closeup"]["required"] is False
    assert SLOT_BY_KEY["face_closeup"]["role"] == "identity"


def test_turnaround_spec_shape_compat():
    spec = TurnaroundSpec(project_id=1, character_id="c1", prompt="p",
                          costume_version="v2")
    assert spec.views == ["front", "side", "back"]  # 定稿包三視圖語意與既有 spec 一致


# ---------- 定稿包 ----------

def test_package_ok_and_closeup_optional_semantics():
    pkg = build_character_finalization_package(_char())
    assert pkg["face_closeup_available"] is True
    no_closeup = build_character_finalization_package(
        _char(slots={k: v for k, v in _char()["slots"].items() if k != "face_closeup"}))
    assert no_closeup["face_closeup_available"] is False  # 可選槽缺＝明確標記不拒
    assert no_closeup["slots"]["face_closeup"] is None


def test_package_missing_items_report_character_and_item():
    bad = _char(slots={"front": {"version": "v1"}, "side": {"version": ""},
                       "back": {"version": "v1"}},
                voice_version=None)
    with pytest.raises(CharacterContractError) as ctx:
        build_character_finalization_package(bad)
    assert ctx.value.code == "CHARACTER_INCOMPLETE"
    assert "主角" in str(ctx.value.details["character"])
    joined = " ".join(ctx.value.details["missing"])
    assert "side" in joined and "voice_version" in joined  # side 空版本＋聲線缺；front 僅缺 asset_id 不算缺件


def test_package_duplicates_caps_and_bad_values():
    with pytest.raises(CharacterContractError) as ctx:
        build_finalization_packages([_char(), _char(character_id="c1", name="主角")])
    assert ctx.value.code == "DUPLICATE_CHARACTER"
    with pytest.raises(CharacterContractError):
        build_character_finalization_package(
            _char(slots={**_char()["slots"], "front": {"version": "v" * 300}}))
    with pytest.raises(CharacterContractError):
        build_character_finalization_package(
            _char(slots={**_char()["slots"], "front": {"version": "v1\u200bx"}}))
    with pytest.raises(CharacterContractError):
        build_character_finalization_package(
            _char(slots={**_char()["slots"], "front": {"version": True}}))
    many_props = [{"name": f"p{i}", "version": "v1"} for i in range(33)]
    with pytest.raises(CharacterContractError) as ctx:
        build_character_finalization_package(_char(prop_versions=many_props))
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_package_digest_compat_with_reference_bundle():
    """定稿包 slots 與 reference_bundle 的 canonical digest 慣例相容（真實函式）。"""
    pkg = build_character_finalization_package(_char())
    slots = {k: {"asset_id": v["asset_id"], "status": "LOCKED"}
             for k, v in pkg["slots"].items() if isinstance(v, dict)}
    digest_a = compute_asset_set_digest(slots)
    digest_b = compute_asset_set_digest(slots)
    assert digest_a == digest_b
    assert digest_a.startswith("sha256:") and len(digest_a) == 64 + len("sha256:")


# ---------- 重生影響範圍 ----------

def test_regen_marks_only_old_version_refs_and_flags_none_when_no_refs():
    pkg = build_character_finalization_package(_char())
    refs = [
        {"ref_key": "shot-01", "character_id": "c1", "view": "front", "version": "v1"},
        {"ref_key": "bundle-digest-x", "character_id": "c1", "view": "side", "version": "v1"},
        {"ref_key": "shot-09", "character_id": "c2", "view": "front", "version": "v1"},
    ]
    out = mark_regeneration_impact(pkg, character_id="c1", view="front",
                                   new_version="v2", downstream_refs=refs)
    assert [a["ref_key"] for a in out["affected"]] == ["shot-01"]
    assert out["affected"][0]["needs_recheck"] is True
    empty = mark_regeneration_impact(pkg, character_id="c1", view="front",
                                     new_version="v2", downstream_refs=[])
    assert empty["affected"] == []


def test_regen_ambiguous_version_and_guards():
    pkg = build_character_finalization_package(_char())
    refs = [
        {"ref_key": "shot-01", "character_id": "c1", "view": "front", "version": "v1"},
        {"ref_key": "shot-01", "character_id": "c1", "view": "front", "version": "v2"},
    ]
    with pytest.raises(CharacterContractError) as ctx:
        mark_regeneration_impact(pkg, character_id="c1", view="front",
                                 new_version="v2", downstream_refs=refs)
    assert ctx.value.code == "AMBIGUOUS_VERSION"
    with pytest.raises(CharacterContractError) as ctx2:
        mark_regeneration_impact(pkg, character_id="c1", view="front",
                                 new_version="v1", downstream_refs=[])
    assert ctx2.value.code == "INVALID_FIELD"
    with pytest.raises(CharacterContractError) as ctx3:
        mark_regeneration_impact(pkg, character_id="c1", view="three_quarter",
                                 new_version="v9", downstream_refs=[])
    assert ctx3.value.code == "INVALID_FIELD"
    other = build_character_finalization_package(_char(character_id="c9"))
    with pytest.raises(CharacterContractError) as ctx4:
        mark_regeneration_impact(other, character_id="c1", view="front",
                                 new_version="v9", downstream_refs=[])
    assert ctx4.value.code == "CHARACTER_MISMATCH"


# ---------- H3 槽位分配（v3 §6.2） ----------

def _pkgs(n):
    return [build_character_finalization_package(
        _char(character_id=f"c{i}", name=f"角色{i}")) for i in range(n)]


def test_slots_1_2_3_person_default_and_upgrade():
    one = allocate_h3_ref_slots(_pkgs(1), tail_frame=True, drive_audio=True)
    assert one["total_media"] == 3  # 每人 front 1：1+tail+drive
    one_up = allocate_h3_ref_slots(_pkgs(1), upgrade_characters=["c0"],
                                   tail_frame=True, drive_audio=True)
    assert one_up["total_media"] == 5  # 升級 +2：3 圖＋tail＋drive（v3 §6.2）
    three = allocate_h3_ref_slots(_pkgs(3))
    assert three["images"] == 3 and three["total_media"] == 3
    upgraded = allocate_h3_ref_slots(_pkgs(3), upgrade_characters=["c0", "c1", "c2"],
                                     tail_frame=True, drive_audio=True)
    assert upgraded["images"] == 9 and upgraded["total_media"] == 11  # 9+tail+drive=11≤12


def test_slots_budget_exceeded_and_upgrade_requires_views():
    with pytest.raises(CharacterContractError) as ctx:
        allocate_h3_ref_slots(_pkgs(3), upgrade_characters=["c0", "c1", "c2"],
                              tail_frame=True, drive_audio=True, ref_videos=3)
    assert ctx.value.code == "SLOT_BUDGET_EXCEEDED"
    assert ctx.value.details["over"]["total"]["used"] == 14  # 9+tail+drive+3視頻=14>12
    with pytest.raises(CharacterContractError) as ctx2:
        allocate_h3_ref_slots(_pkgs(4))
    assert ctx2.value.code == "SLOT_BUDGET_EXCEEDED"
    partial = [{"character_id": "c0", "slots": {"front": {"version": "v1", "asset_id": None}}}]  # 僅 front（呼叫端直給的未完成包）
    with pytest.raises(CharacterContractError) as ctx3:
        allocate_h3_ref_slots(partial, upgrade_characters=["c0"])
    assert ctx3.value.code == "CHARACTER_INCOMPLETE"


def test_slots_rejects_bad_counts_and_mode():
    with pytest.raises(CharacterContractError) as ctx:
        allocate_h3_ref_slots(_pkgs(1), ref_videos=True)
    assert ctx.value.code == "INVALID_FIELD"
    with pytest.raises(CharacterContractError):
        allocate_h3_ref_slots(_pkgs(1), mode="fl2va")


# ---------- relay 設定驗證模型（G4） ----------

def test_relay_settings_validate_and_reject():
    ok = validate_relay_settings({"enabled": True, "segment_sec": 8, "tail_first": True})
    assert ok == {"enabled": True, "segment_sec": 8.0, "tail_first": True}
    for bad in ({"enabled": 1, "segment_sec": 8, "tail_first": True},
                {"enabled": True, "segment_sec": "8", "tail_first": True},
                {"enabled": True, "segment_sec": float("nan"), "tail_first": True},
                {"enabled": True, "segment_sec": 3.9, "tail_first": True},
                {"enabled": True, "segment_sec": 15.1, "tail_first": True},
                {"enabled": True, "segment_sec": 10**400, "tail_first": True},
                None):
        with pytest.raises(CharacterContractError):
            validate_relay_settings(bad)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


# ---------------------------------------------------------------------------
# FP180-A12-FIX1（只追加）：F1 真實物件轉接、F2 邊界、F3 C0/C1、F4/F5、F6 語意
# ---------------------------------------------------------------------------

import hashlib  # noqa: E402

from app.services.character_turnaround_service import LockRecord  # noqa: E402


def _spec(cid=1, costume="v2"):
    # FIX3 fixture：上游僅在 lock 後 status="locked"（character_turnaround_service :439-451）
    return TurnaroundSpec(project_id=1, character_id=cid, prompt="p", costume_version=costume,
                          status="locked")


def _lock(images, costume="v2"):
    import time as _t
    rec = LockRecord(project_id=1, character_id=1, costume_version=costume,
                     approved_images=[{"filename": f"{v}.png",
                                       "sha256": hashlib.sha256(v.encode()).hexdigest(),
                                       "received_at": _t.time()} for v in images])
    rec.lock_hash = rec.compute_lock_hash()  # FIX3 fixture：上游鎖定時必寫入 lock_hash（:449）
    return rec


def test_f1_turnaround_full_package_via_real_objects():
    pkg = build_character_finalization_package(
        package_from_turnaround(_spec(), _lock(["front", "side", "back"]),
                                name="主角", voice_version="voice-7"))
    assert pkg["character_id"] == "1" and pkg["costume_version"] == "v2"
    assert all(pkg["slots"][v]["asset_id"] for v in ("front", "side", "back"))
    assert pkg["face_closeup_available"] is False  # turnaround 無特寫＝可選槽缺


def test_f1_turnaround_missing_side_fails_closed():
    raw = package_from_turnaround(_spec(), _lock(["front"]), name="主角", voice_version="voice-7")
    with pytest.raises(CharacterContractError) as ctx:
        build_character_finalization_package(raw)
    assert ctx.value.code == "CHARACTER_INCOMPLETE"
    assert any("side" in m and "back" in joined for m, joined in [(m, " ".join(ctx.value.details["missing"])) for m in ctx.value.details["missing"]])


def test_f1_closeup_optional_and_version_regen_from_real_objects():
    raw = package_from_turnaround(_spec(), _lock(["front", "side", "back"]),
                                  name="主角", voice_version="voice-7", closeup_version="cu1")
    pkg = build_character_finalization_package(raw)
    assert pkg["face_closeup_available"] is True and pkg["slots"]["face_closeup"]["version"] == "cu1"
    out = mark_regeneration_impact(pkg, character_id="1", view="front",
                                   new_version="v3", downstream_refs=[])
    assert out["old_version"] == "v2" and out["new_version"] == "v3"


def test_f1_reference_bundle_record_adapter():
    digest = hashlib.sha256(b"x").hexdigest()
    record = {"id": "c9", "version": "v5",
              "slots": {"front": {"asset_id": digest, "digest": digest, "approval_status": "LOCKED"},
                        "side": {"asset_id": digest, "digest": digest, "approval_status": "APPROVED"},
                        "back": {"asset_id": digest, "digest": digest, "approval_status": "APPROVED"}}}
    # FIX3 fixture：上游記錄必含 pack 層欄位（reference_bundle._normalize_character）
    record.update(approval_status="APPROVED_LOCKED", pack_asset_id="pack-c9",
                  asset_set_digest=compute_asset_set_digest(
                      {k: {**v, "media_ref": ""} for k, v in record["slots"].items()}))
    pkg = build_character_finalization_package(
        package_from_reference_bundle_character(record, name="配角", voice_version="v1"))
    assert pkg["slots"]["front"]["asset_id"] == digest
    bad = {**record, "slots": {**record["slots"],
                               "back": {**record["slots"]["back"], "approval_status": "REJECTED"}}}
    with pytest.raises(CharacterContractError) as ctx:
        build_character_finalization_package(
            package_from_reference_bundle_character(bad, name="配角", voice_version="v1"))
    assert ctx.value.code == "CHARACTER_INVALID"


def test_f2_total_12_ok_13_rejected():
    ok = allocate_h3_ref_slots(_pkgs(3), upgrade_characters=["c0", "c1", "c2"],
                               tail_frame=True, drive_audio=True, ref_videos=1)
    assert ok["total_media"] == 12  # 恰好滿載
    with pytest.raises(CharacterContractError) as ctx:
        allocate_h3_ref_slots(_pkgs(3), upgrade_characters=["c0", "c1", "c2"],
                              tail_frame=True, drive_audio=True, ref_videos=2)
    assert ctx.value.details["over"]["total"]["used"] == 13


@pytest.mark.parametrize("sec,ok", [(3.999, False), (4, True), (15, True), (15.001, False)])
def test_f2_relay_segment_boundaries(sec, ok):
    if ok:
        assert validate_relay_settings({"enabled": True, "segment_sec": sec, "tail_first": False})["segment_sec"] == float(sec)
    else:
        with pytest.raises(CharacterContractError):
            validate_relay_settings({"enabled": True, "segment_sec": sec, "tail_first": False})


def test_f2_upgrade_missing_only_side_or_only_back():
    raw_side = {"character_id": "c0", "slots": {"front": {"version": "v1"}, "back": {"version": "v1"}}}
    with pytest.raises(CharacterContractError) as c1:
        allocate_h3_ref_slots([raw_side], upgrade_characters=["c0"])
    assert c1.value.code == "CHARACTER_INCOMPLETE" and "side" in str(c1.value.details)
    raw_back = {"character_id": "c0", "slots": {"front": {"version": "v1"}, "side": {"version": "v1"}}}
    with pytest.raises(CharacterContractError) as c2:
        allocate_h3_ref_slots([raw_back], upgrade_characters=["c0"])
    assert "back" in str(c2.value.details)


@pytest.mark.parametrize("bad", ["a\x00b", "a\nb", "a\u0085b", "主\u200b角"])
def test_f3_c0_c1_zero_width_rejected(bad):
    with pytest.raises(CharacterContractError):
        build_character_finalization_package(_char(name=bad))
    with pytest.raises(CharacterContractError):
        build_character_finalization_package(
            _char(slots={**_char()["slots"], "front": {"version": f"v1{bad}"}}))


def test_f2_character_and_version_caps_64_65():
    chars = [_char(character_id=f"c{i}", name=f"角色{i}") for i in range(64)]
    assert len(build_finalization_packages(chars)) == 64
    with pytest.raises(CharacterContractError):
        build_finalization_packages(chars + [_char(character_id="c64", name="多餘")])
    v64 = "v" * 64
    ok = build_character_finalization_package(
        _char(slots={**_char()["slots"], "front": {"version": v64}}))
    assert ok["slots"]["front"]["version"] == v64
    with pytest.raises(CharacterContractError):
        build_character_finalization_package(
            _char(slots={**_char()["slots"], "front": {"version": "v" * 65}}))


def test_f2_closeup_invalid_version_is_invalid_field():
    with pytest.raises(CharacterContractError) as ctx:
        build_character_finalization_package(
            _char(slots={**_char()["slots"], "face_closeup": {"version": "v 1!"}}))
    assert ctx.value.code == "INVALID_FIELD"


def test_f4_non_dict_package_rejected():
    with pytest.raises(CharacterContractError) as ctx:
        allocate_h3_ref_slots(["x"], upgrade_characters=[])
    assert ctx.value.code == "CHARACTER_INVALID"
    with pytest.raises(CharacterContractError) as ctx2:
        allocate_h3_ref_slots([{"character_id": "c0"}], upgrade_characters=[])
    assert ctx2.value.code == "CHARACTER_INVALID"


def test_f5_upgrade_unknown_and_string_rejected():
    with pytest.raises(CharacterContractError) as ctx:
        allocate_h3_ref_slots(_pkgs(2), upgrade_characters=["c9"])
    assert ctx.value.code == "UNKNOWN_CHARACTER"
    with pytest.raises(CharacterContractError):
        allocate_h3_ref_slots(_pkgs(2), upgrade_characters="c0")


def test_f6_malformed_version_not_reported_as_missing():
    raw = package_from_turnaround(_spec(), _lock(["front", "side", "back"]),
                                  name="主角", voice_version="voice-7")
    raw["slots"]["front"]["version"] = "v 1!"
    with pytest.raises(CharacterContractError) as ctx:
        build_character_finalization_package(raw)
    assert ctx.value.code == "INVALID_FIELD" and "front" in str(ctx.value.details)


# ---------------------------------------------------------------------------
# FP180-A12-FIX2（只追加）：M7 digest 變體、F4 屬性物件 character_id 缺失
# ---------------------------------------------------------------------------

def _bundle_record(digest_value, status="LOCKED"):
    return {"id": "c9", "version": "v5",
            "slots": {"front": {"asset_id": digest_value if isinstance(digest_value, str) and not isinstance(digest_value, bool) else digest_value,
                                "digest": digest_value, "approval_status": status}}}


@pytest.mark.parametrize("digest_value", [
    "abc123",                                  # 長度不對
    hashlib.sha256(b"x").hexdigest().replace("a", "g", 1),  # 非 hex
    hashlib.sha256(b"x").hexdigest().upper(),  # 大寫
    "",                                        # 空字串
    None,                                      # None
])
def test_m7_bad_digest_rejected(digest_value):
    record = {"id": "c9", "version": "v5",
              "slots": {"front": {"asset_id": "a", "digest": digest_value, "approval_status": "LOCKED"}}}
    with pytest.raises(CharacterContractError) as ctx:
        build_character_finalization_package(
            package_from_reference_bundle_character(record, name="配角", voice_version="v1"))
    assert ctx.value.code == "CHARACTER_INVALID" and "digest" in str(ctx.value)


def _attr_object(**kwargs):
    return SimpleNamespace(**kwargs)


def test_fix2_attribute_object_with_id_works_and_without_id_rejected():
    good = _attr_object(character_id="c0", slots={"front": {"version": "v1", "asset_id": None}})
    out = allocate_h3_ref_slots([good], upgrade_characters=[])
    assert out["per_character"][0]["character_id"] == "c0"
    bad = _attr_object(slots={"front": {"version": "v1", "asset_id": None}})  # 有 slots 無 character_id
    with pytest.raises(CharacterContractError) as ctx:
        allocate_h3_ref_slots([bad], upgrade_characters=[])
    assert ctx.value.code == "CHARACTER_INVALID" and "character_id" in str(ctx.value)


# ---------------------------------------------------------------------------
# FP180-A12-FIX3（只追加）：真函式輸出相容、核准／完整性驗證、REQA3 存活突變補測
# ---------------------------------------------------------------------------
import copy  # noqa: E402
import time as _time  # noqa: E402

from app.services.reference_bundle import compile_reference_bundle  # noqa: E402

_HEX = hashlib.sha256(b"img").hexdigest()


def _real_bundle_record(version=None, prefix="", status="APPROVED_LOCKED", extra_slots=()):
    """以真實 compile_reference_bundle 產出角色記錄（非手建替身）。"""
    slots = {k: {"asset_id": f"asset-{k}", "digest": prefix + hashlib.sha256(k.encode()).hexdigest(),
                 "approval_status": "APPROVED", "media_ref": f"m/{k}.png"}
             for k in ("front", "side", "back", *extra_slots)}
    char = {"id": "c1", "pack_asset_id": "pack-1", "approval_status": status, "slots": slots}
    if version is not None:
        char["version"] = version
    out = compile_reference_bundle(project_id=1, shot_id="s1", characters=[char])
    return copy.deepcopy(out["characters"][0])


def _adapt(rec, **kw):
    return package_from_reference_bundle_character(rec, name="配角", voice_version="v1", **kw)


def _reject(fn, code="CHARACTER_INVALID", needle=None):
    with pytest.raises(CharacterContractError) as ctx:
        fn()
    assert ctx.value.code == code
    if needle:
        assert needle in str(ctx.value)


def test_fix3_real_compile_reference_bundle_output_int_version():
    rec = _real_bundle_record(version=3)
    assert isinstance(rec["version"], int)  # 真函式輸出為 int
    pkg = build_character_finalization_package(_adapt(rec))
    assert pkg["costume_version"] == "3" and pkg["slots"]["front"]["version"] == "3"
    assert pkg["slots"]["front"]["asset_id"] == "asset-front"  # 真實 asset_id 保留
    default = _real_bundle_record()  # 省略 version → 上游預設 1
    assert build_character_finalization_package(_adapt(default))["costume_version"] == "1"


def test_fix3_real_output_with_sha256_prefixed_digest_and_optional_slot():
    rec = _real_bundle_record(version=2, prefix="sha256:", extra_slots=("face_closeup",))
    pkg = build_character_finalization_package(_adapt(rec))
    assert pkg["face_closeup_available"] is True
    assert pkg["slots"]["face_closeup"]["asset_id"] == "asset-face_closeup"


def test_fix3_bundle_version_values():
    rec = _real_bundle_record(version=5)
    for bad in (True, 0, -1, 10 ** 12, 10 ** 400, 1.5, None, "", "../x", [1]):
        _reject(lambda bad=bad: _adapt({**rec, "version": bad}), code="INVALID_FIELD")
    assert _adapt({**rec, "version": "v7"})["costume_version"] == "v7"  # N15：字串版本原值
    assert _adapt({**rec, "version": 7})["slots"]["side"]["version"] == "7"


def test_fix3_pack_level_tampering_rejected():
    rec = _real_bundle_record(version=1)
    for status in ("REJECTED", "", None, "APPROVED", "approved_locked "):
        if status == "approved_locked ":
            assert _adapt({**rec, "approval_status": status})  # 大小寫與空白容忍
            continue
        _reject(lambda status=status: _adapt({**rec, "approval_status": status}), needle="pack approval_status")
    no_status = {k: v for k, v in rec.items() if k != "approval_status"}
    _reject(lambda: _adapt(no_status), needle="pack approval_status")
    for bad in (None, "", "  ", 5):
        _reject(lambda bad=bad: _adapt({**rec, "pack_asset_id": bad}), code="INVALID_FIELD")
    no_pack = {k: v for k, v in rec.items() if k != "pack_asset_id"}
    _reject(lambda: _adapt(no_pack), code="INVALID_FIELD")
    for bad in ("sha256:" + "0" * 64, "", None, 7):
        _reject(lambda bad=bad: _adapt({**rec, "asset_set_digest": bad}), needle="asset_set_digest")
    no_set = {k: v for k, v in rec.items() if k != "asset_set_digest"}
    _reject(lambda: _adapt(no_set), needle="asset_set_digest")


def test_fix3_slot_content_tamper_breaks_asset_set_digest():
    rec = _real_bundle_record(version=1)
    changed_digest = copy.deepcopy(rec)
    changed_digest["slots"]["front"]["digest"] = hashlib.sha256(b"evil").hexdigest()
    _reject(lambda: _adapt(changed_digest), needle="asset_set_digest")
    changed_asset = copy.deepcopy(rec)
    changed_asset["slots"]["back"]["asset_id"] = "asset-evil"
    _reject(lambda: _adapt(changed_asset), needle="asset_set_digest")
    changed_ref = copy.deepcopy(rec)
    changed_ref["slots"]["side"]["media_ref"] = "m/evil.png"
    _reject(lambda: _adapt(changed_ref), needle="asset_set_digest")


def test_fix3_bundle_structure_guards():
    rec = _real_bundle_record(version=1)
    for bad in (None, [], "x", 5, SimpleNamespace(**rec)):  # N12：非 dict record
        _reject(lambda bad=bad: _adapt(bad))
    for bad in (None, [], "x"):  # slots 非 dict
        _reject(lambda bad=bad: _adapt({**rec, "slots": bad}), needle="slots")
    for bad in ("x", None, [1], 5):  # N14：entry 非 dict
        _reject(lambda bad=bad: _adapt({**rec, "slots": {**rec["slots"], "front": bad}}), needle="須為 dict")
    extra = {**rec, "slots": {**rec["slots"], "evil": rec["slots"]["front"]}}  # N11：非 K03 槽鍵
    _reject(lambda: _adapt(extra), code="INVALID_FIELD", needle="K03")
    ok_optional = {**rec, "slots": {**rec["slots"], "pose": {**rec["slots"]["front"]}}}
    _reject(lambda: _adapt(ok_optional), needle="asset_set_digest")  # 合法 K03 槽但集合摘要不含 → 竄改被拒
    for status in (None, "", "REJECTED", "PENDING"):
        bad = copy.deepcopy(rec)
        bad["slots"]["front"]["approval_status"] = status
        _reject(lambda bad=bad: _adapt(bad), needle="approval_status")
    for bad in (None, "", " "):
        broken = copy.deepcopy(rec)
        broken["slots"]["front"]["asset_id"] = bad
        _reject(lambda broken=broken: _adapt(broken), code="INVALID_FIELD", needle="asset_id")


def test_fix3_digest_length_and_format_boundaries():
    rec = _real_bundle_record(version=1)
    good = rec["slots"]["front"]["digest"]
    for bad in (good[:63], good + "a", good.upper(), "sha256:" + good[:63], "sha256:" + good + "a",
                "SHA256:" + good, "sha512:" + good, "sha256:sha256:" + good, " " + good):
        broken = copy.deepcopy(rec)
        broken["slots"]["front"]["digest"] = bad
        _reject(lambda broken=broken: _adapt(broken), needle=".digest 須為")  # 格式拒絕（非集合摘要不符）


def _turn_lock(spec, imgs=("front", "side", "back"), **override):
    lock = LockRecord(project_id=override.get("project_id", spec.project_id),
                      character_id=override.get("character_id", spec.character_id),
                      costume_version=override.get("costume_version", spec.costume_version),
                      approved_images=override.get("approved_images", [
                          {"filename": f"{v}.png", "sha256": hashlib.sha256(v.encode()).hexdigest(),
                           "received_at": _time.time()} for v in imgs]))
    lock.lock_hash = override.get("lock_hash", lock.compute_lock_hash())
    return lock


def _turn(spec, lock, **kw):
    return package_from_turnaround(spec, lock, name="主角", voice_version="v1", **kw)


def test_fix3_turnaround_status_must_be_locked():
    ok = _spec()
    assert build_character_finalization_package(_turn(ok, _turn_lock(ok)))["character_id"] == "1"
    for status in ("pending", "queued", "approved", "failed", "LOCKED", "", None, "garbage"):
        spec = _spec()
        spec.status = status
        _reject(lambda spec=spec: _turn(spec, _turn_lock(spec)), needle="status")


def test_fix3_turnaround_lock_hash_recomputed():
    spec = _spec()
    for bad in ("", "deadbeef", hashlib.sha256(b"other").hexdigest(), None):
        _reject(lambda bad=bad: _turn(spec, _turn_lock(spec, lock_hash=bad)), needle="lock_hash")
    lock = _turn_lock(spec)  # 竄改 approved_images 但沿用舊 hash
    lock.approved_images[0]["sha256"] = hashlib.sha256(b"evil").hexdigest()
    _reject(lambda: _turn(spec, lock), needle="lock_hash")
    lock2 = _turn_lock(spec)
    lock2.approved_images = "not-a-list"
    _reject(lambda: _turn(spec, lock2), needle="approved_images")
    lock3 = _turn_lock(spec)
    lock3.approved_images = [object(), object(), object()]  # 不可序列化 → compute 失敗
    _reject(lambda: _turn(spec, lock3), needle="lock_hash")


def test_fix3_turnaround_lock_spec_consistency():
    spec = _spec()
    for field, value in (("project_id", 99), ("character_id", 2), ("costume_version", "v9")):
        _reject(lambda f=field, v=value: _turn(spec, _turn_lock(spec, **{f: v})), needle=f"lock.{field}")


def test_fix3_turnaround_sha_format_and_counts():
    spec = _spec()
    good = hashlib.sha256(b"front").hexdigest()
    for bad in ("x", "AB", good.upper(), good[:63], good + "a", None, 5, ""):
        entries = [{"filename": "f.png", "sha256": bad}] + [
            {"filename": f"{v}.png", "sha256": hashlib.sha256(v.encode()).hexdigest()} for v in ("side", "back")]
        _reject(lambda entries=entries: _turn(spec, _turn_lock(spec, approved_images=entries)), needle="sha256")
    _reject(lambda: _turn(spec, _turn_lock(spec, imgs=("front", "side", "back", "x"))), needle="多於 views")  # 恰多 1
    _reject(lambda: _turn(spec, _turn_lock(spec, imgs=("front", "side", "back", "x", "y"))), needle="多於 views")
    # 少於 views → 仍為缺件（CHARACTER_INVALID 之外的既有語意）
    raw = _turn(spec, _turn_lock(spec, imgs=("front",)))
    _reject(lambda: build_character_finalization_package(raw), code="CHARACTER_INCOMPLETE")
    # 無 lock（status 已 locked）→ 缺件
    _reject(lambda: build_character_finalization_package(_turn(spec, None)), code="CHARACTER_INCOMPLETE")


def test_fix3_turnaround_views_and_object_types():
    for views in (["front", "front", "back"], ["front", "evil", "back"], "front", ("front", "side", "back"), [1, 2, 3]):
        spec = _spec()
        spec.views = views
        _reject(lambda spec=spec: _turn(spec, None), needle="views")
    spec = _spec()
    duck_spec = SimpleNamespace(**{**spec.__dict__})  # N01：鴨子型別 spec 不得通過
    _reject(lambda: _turn(duck_spec, None), needle="TurnaroundSpec")
    _reject(lambda: _turn({"character_id": 1}, None), needle="TurnaroundSpec")
    duck_lock = SimpleNamespace(**{**_turn_lock(spec).__dict__}, compute_lock_hash=lambda: "x")  # N02
    _reject(lambda: _turn(spec, duck_lock), needle="LockRecord")
    _reject(lambda: _turn(spec, {"approved_images": []}), needle="LockRecord")


def test_fix3_ref_videos_over_cap_code_pinned():
    for videos in (4, 99, -1, True, 1.5):  # 輸入層先拒（INVALID_FIELD），不依賴後段備援檢查
        _reject(lambda videos=videos: allocate_h3_ref_slots(_pkgs(1), ref_videos=videos), code="INVALID_FIELD")


def test_fix3_c1_control_boundary_and_c0_c1_ranges():
    base = _real_bundle_record(version=1)
    for code in (0x00, 0x1f, 0x7f, 0x80, 0x9e, 0x9f):  # M40：C1 上界 0x9f 必拒
        _reject(lambda code=code: build_character_finalization_package(
            {**_adapt(base), "name": "a" + chr(code) + "b"}), code="INVALID_FIELD")
    ok = build_character_finalization_package({**_adapt(base), "name": "a b"})  # 0xa0 非控制字元
    assert ok["name"] == "a b"
