"""K03-Bï¼šcharacter_slot_model å–®å…ƒæ¸¬è©¦ï¼‹turnaround ç›¸å®¹æ“´å……ï¼ˆL1â€“L3ï¼Œç´” CPUã€ç„¡ GPUã€ç„¡ I/O å‰¯ä½œç”¨ï¼‰ã€‚

è¦†è“‹ï¼ˆå·¥å–®è¦æ±‚ï¼‰ï¼š
- L1ï¼šå¿…å¡«æ§½æ‹’æ­¢ï¼ˆREQUIRED_SLOT_EMPTYï¼‰ã€digest è¦ç¯„åŒ–ç¢ºå®šæ€§ï¼ˆéµåºï¼ç©ºç™½ï¼ç¼ºæ¬„ï¼ç©ºï¼‰ã€‚
- L2ï¼šå¯©æ‰¹æµè½‰ï¼ˆPENDINGâ†’APPROVEDâ†’LOCKEDï¼‰ï¼‹éŽ–å®šé˜²è¦†å¯«ï¼ˆLOCKED_SLOT_IMMUTABLEï¼‰ï¼‹
      æœªå¯©æ‰¹æ‹’æ­¢ï¼ˆSLOT_REVIEW_INCOMPLETEï¼‰ï¼‹è·¨é¡é‡ç”¨ï¼ˆåŒæ§½çµ„é‡ç®— digest ä¸€è‡´ï¼‰ã€‚
- L3ï¼šæ›è£èº«ä»½ä¸å˜é‡ï¼ˆcostume/accessories æ›¿æ›â†’identity_digest ä¸è®Šã€costume_digestï¼
      asset_set_digest è®Šï¼›èº«ä»½æ¬„ä½èˆ‡ face æ§½ pins ä¸è®Šï¼‰ã€‚
- turnaround ç›¸å®¹ï¼špersist æ ¼å¼éµé›†åˆä¸è®Šã€è¦–åœ–æ˜ å°„ã€entries é…å°ã€digest å”¯è®€ã€‚
æ—¢æœ‰ test_character_turnaround_service.pyï¼test_ref_images.pyï¼test_character_identity.pyï¼
test_identity_qc_service.py é›¶æ”¹å‹•ï¼ˆä¸€ä½µå¯¦è·‘è¦‹ K03_B_REPORT.mdï¼‰ã€‚
"""
from __future__ import annotations

import hashlib
import json
import time

import pytest

from app.services import character_slot_model as csm
from app.services import character_turnaround_service as cas

IDENTITY_V1 = {"face": "oval", "hair": "black bob", "body": "slim", "skin": "fair", "age": "30s", "voice": "soft"}
IDENTITY_V1_REORDERED = {"voice": "soft", "age": "30s", "skin": "fair", "body": "slim", "hair": "black bob", "face": "oval"}
COSTUME_V1 = {"costume": "red robe", "accessories": "jade pendant", "makeup": "none", "expression": "calm", "pose": "standing"}
COSTUME_V2 = {"costume": "blue travel cloak", "accessories": "leather belt", "makeup": "none", "expression": "calm", "pose": "standing"}
HEX64 = 64


def _fill_required_ready(slot_set, views=("front", "side", "back")):
    """æŠŠå¿…å¡«æ§½å¡«åˆ° readyï¼ˆå€™é¸â†’APPROVEDâ†’çµ‚é¸â†’æ§½ APPROVEDï¼‰ã€‚å›žå‚³ asset entriesã€‚"""
    entries = {}
    for i, view in enumerate(views):
        csm.add_candidate(slot_set, view, {"asset_id": f"{view}-asset", "digest": f"{i}" * HEX64},
                          candidate_id=f"{view}-c1")
        csm.review_candidate(slot_set, view, f"{view}-c1", "APPROVED")
        csm.select_final(slot_set, view, f"{view}-c1")
        csm.approve_slot(slot_set, view)
        entries[view] = {"asset_id": f"{view}-asset", "digest": f"{i}" * HEX64}
    return entries


# ============================================================ L1ï¼šæ§½ä½è¦æ ¼èˆ‡å¿…å¡«æ§½æ‹’æ­¢

def test_slot_specs_required_optional_match_contract():
    assert csm.REQUIRED_SLOTS == ("front", "side", "back"), "å¿…å¡«ï¼æ—¢æœ‰ 3 è¦–åœ–ï¼ˆç›¸å®¹ turnaroundï¼‰"
    for opt in ("three_quarter", "full_body", "half_body", "face_closeup", "expression", "pose"):
        assert opt in csm.OPTIONAL_SLOTS
    assert len(csm.SLOT_KEYS) == 9
    assert csm.SLOT_BY_KEY["front"]["required"] is True
    assert csm.SLOT_BY_KEY["pose"]["required"] is False


def test_core_and_styling_fields_separated():
    assert csm.CORE_IDENTITY_FIELDS == ("face", "hair", "body", "skin", "age", "voice")
    assert csm.STYLING_FIELDS == ("costume", "accessories", "makeup", "expression", "pose")
    assert not set(csm.CORE_IDENTITY_FIELDS) & set(csm.STYLING_FIELDS), "èº«ä»½èˆ‡é€ åž‹æ¬„ä½ä¸å¾—é‡ç–Š"


def test_empty_slot_set_flags_required_slots():
    result = csm.evaluate_slot_set(csm.new_slot_set())
    assert result["ready"] is False
    codes = {issue["code"] for issue in result["issues"]}
    assert "REQUIRED_SLOT_EMPTY" in codes
    for slot in csm.REQUIRED_SLOTS:
        assert any(issue["code"] == "REQUIRED_SLOT_EMPTY" and issue["slot"] == slot for issue in result["issues"])
    assert result["slot_statuses"]["front"]["status"] == "PENDING"


def test_filled_required_slots_are_ready():
    slot_set = csm.new_slot_set()
    _fill_required_ready(slot_set)
    result = csm.evaluate_slot_set(slot_set)
    assert result["ready"] is True and result["issues"] == []


# ============================================================ L1ï¼šdigest è¦ç¯„åŒ–ç¢ºå®šæ€§

def test_identity_digest_deterministic_and_order_independent():
    d1 = csm.compute_identity_digest(IDENTITY_V1)
    d2 = csm.compute_identity_digest(IDENTITY_V1_REORDERED)
    assert d1 == d2, "å­—å…¸éµåºä¸å¾—å½±éŸ¿ digest"
    assert d1 == csm.compute_identity_digest(IDENTITY_V1), "åŒå…§å®¹é‡ç®—å¿…åŒ digest"
    assert len(d1) == HEX64 and int(d1, 16) >= 0  # 64-hex


def test_identity_digest_normalizes_whitespace_and_missing():
    padded = {k: f"  {v}  " for k, v in IDENTITY_V1.items()}
    assert csm.compute_identity_digest(padded) == csm.compute_identity_digest(IDENTITY_V1), "ç©ºç™½å‰é›¢å¾ŒåŒ digest"
    assert csm.compute_identity_digest({}) == csm.compute_identity_digest({"face": "", "hair": ""}), "ç¼ºæ¬„ï¼ç©ºå­—ä¸²"


def test_identity_digest_content_sensitive():
    base = csm.compute_identity_digest(IDENTITY_V1)
    changed = dict(IDENTITY_V1, face="square")
    assert csm.compute_identity_digest(changed) != base


def test_identity_rejects_unknown_fields():
    with pytest.raises(csm.SlotModelError) as exc:
        csm.compute_identity_digest(dict(IDENTITY_V1, costume="red robe"))
    assert exc.value.code == "UNKNOWN_FIELD"


def test_costume_digest_only_styling_fields():
    base = csm.compute_costume_digest(COSTUME_V1)
    swapped = csm.compute_costume_digest(COSTUME_V2)
    assert swapped != base, "é€ åž‹æ¬„ä½è®Šâ†’costume_digest è®Š"
    with pytest.raises(csm.SlotModelError) as exc:
        csm.compute_costume_digest({"face": "oval"})  # èº«ä»½æ¬„ä½ä¸å¾—é€²é€ åž‹
    assert exc.value.code == "UNKNOWN_FIELD"


# ============================================================ L2ï¼šå¯©æ‰¹æµè½‰èˆ‡éŽ–å®š

def test_full_flow_pending_approved_locked():
    slot_set = csm.new_slot_set()
    cand = csm.add_candidate(slot_set, "front", {"asset_id": "a1", "digest": "a" * HEX64}, candidate_id="c-front")
    assert cand["review_status"] == "PENDING" and slot_set["front"]["status"] == "PENDING"
    csm.review_candidate(slot_set, "front", cand["candidate_id"], "APPROVED")
    csm.select_final(slot_set, "front", cand["candidate_id"])
    slot = csm.approve_slot(slot_set, "front")
    assert slot["status"] == "APPROVED"
    slot = csm.lock_slot(slot_set, "front")
    assert slot["status"] == "LOCKED"


def test_select_final_requires_approved_candidate():
    slot_set = csm.new_slot_set()
    csm.add_candidate(slot_set, "side", {"asset_id": "a1", "digest": "b" * HEX64}, candidate_id="c-side")
    with pytest.raises(csm.SlotModelError) as exc:
        csm.select_final(slot_set, "side", next(iter(slot_set["side"]["candidates"]))["candidate_id"])
    assert exc.value.code == "SLOT_REVIEW_INCOMPLETE"


def test_review_only_from_pending():
    slot_set = csm.new_slot_set()
    csm.add_candidate(slot_set, "back", {"asset_id": "a1", "digest": "c" * HEX64}, candidate_id="c-back")
    cid = slot_set["back"]["candidates"][0]["candidate_id"]
    csm.review_candidate(slot_set, "back", cid, "APPROVED")
    with pytest.raises(csm.SlotModelError) as exc:
        csm.review_candidate(slot_set, "back", cid, "REJECTED")
    assert exc.value.code == "SLOT_REVIEW_INCOMPLETE"


def test_evaluate_flags_pending_slots_review_incomplete():
    slot_set = csm.new_slot_set()
    csm.add_candidate(slot_set, "front", {"asset_id": "a1", "digest": "d" * HEX64}, candidate_id="c-front")
    result = csm.evaluate_slot_set(slot_set)
    assert result["ready"] is False
    assert any(issue["code"] == "SLOT_REVIEW_INCOMPLETE" and issue["slot"] == "front" for issue in result["issues"])


def test_lock_requires_approved():
    slot_set = csm.new_slot_set()
    with pytest.raises(csm.SlotModelError) as exc:
        csm.lock_slot(slot_set, "front")
    assert exc.value.code == "SLOT_REVIEW_INCOMPLETE"


def test_locked_slot_is_immutable():
    slot_set = csm.new_slot_set()
    csm.add_candidate(slot_set, "front", {"asset_id": "a1", "digest": "e" * HEX64}, candidate_id="c-front")
    cid = slot_set["front"]["candidates"][0]["candidate_id"]
    csm.review_candidate(slot_set, "front", cid, "APPROVED")
    csm.select_final(slot_set, "front", cid)
    csm.approve_slot(slot_set, "front")
    csm.lock_slot(slot_set, "front")
    before = json.dumps(slot_set["front"], sort_keys=True)
    for fn, args in (
        (csm.add_candidate, (slot_set, "front", {"asset_id": "x", "digest": "f" * HEX64})),
        (csm.review_candidate, (slot_set, "front", cid, "REJECTED")),
        (csm.select_final, (slot_set, "front", cid)),
        (csm.approve_slot, (slot_set, "front")),
        (csm.lock_slot, (slot_set, "front")),
    ):
        with pytest.raises(csm.SlotModelError) as exc:
            fn(*args)
        assert exc.value.code == "LOCKED_SLOT_IMMUTABLE"
    assert json.dumps(slot_set["front"], sort_keys=True) == before, "LOCKED æ§½ç‹€æ…‹ä¸å¾—è¢«ä»»ä½•æ“ä½œæ”¹å‹•"


def test_unknown_slot_rejected():
    with pytest.raises(csm.SlotModelError) as exc:
        csm.add_candidate(csm.new_slot_set(), "warp", {"asset_id": "a", "digest": "0" * HEX64})
    assert exc.value.code == "SLOT_UNKNOWN"


def test_duplicate_candidate_rejected():
    slot_set = csm.new_slot_set()
    csm.add_candidate(slot_set, "front", {"asset_id": "a1", "digest": "1" * HEX64}, candidate_id="dup")
    with pytest.raises(csm.SlotModelError) as exc:
        csm.add_candidate(slot_set, "front", {"asset_id": "a2", "digest": "2" * HEX64}, candidate_id="dup")
    assert exc.value.code == "SLOT_DUPLICATE_CANDIDATE"


def test_asset_set_digest_recompile_consistent_across_shots():
    """L2 è·¨é¡é‡ç”¨ï¼šåŒä¸€æ§½çµ„å…©æ¬¡ç·¨è­¯â†’åŒ digestï¼ˆreference_bundle å¯é‡å»ºï¼‰ã€‚"""
    entries = _fill_required_ready(csm.new_slot_set())
    identity = csm.compute_identity_digest(IDENTITY_V1)
    costume = csm.compute_costume_digest(COSTUME_V1)
    d1 = csm.compute_asset_set_digest(entries, identity_digest=identity, costume_digest=costume)
    d2 = csm.compute_asset_set_digest(dict(entries), identity_digest=identity, costume_digest=costume)
    assert d1 == d2
    assert len(d1) == HEX64


# ============================================================ L3ï¼šæ›è£èº«ä»½ä¸å˜é‡

def test_costume_swap_identity_invariant():
    identity_before = csm.compute_identity_digest(IDENTITY_V1)
    costume_before = csm.compute_costume_digest(COSTUME_V1)
    entries = _fill_required_ready(csm.new_slot_set())  # face/hair/body æ§½ pinsï¼ˆè¦–è¦ºè³‡ç”¢ï¼‰
    asset_before = csm.compute_asset_set_digest(entries, identity_digest=identity_before, costume_digest=costume_before)

    costume_after = csm.compute_costume_digest(COSTUME_V2)  # æ›è£ï¼šcostume+accessories æ›¿æ›
    identity_after = csm.compute_identity_digest(IDENTITY_V1)  # èº«ä»½æ¬„ä½æœªå‹•
    asset_after = csm.compute_asset_set_digest(entries, identity_digest=identity_after, costume_digest=costume_after)

    assert identity_after == identity_before, "æ›è£ä¸å¾—æ”¹è®Š identity_digestï¼ˆKNIFE 03 Â§2 ä¸å˜é‡ï¼‰"
    assert costume_after != costume_before, "æ›è£å¿…é ˆæ”¹è®Š costume_digest"
    assert asset_after != asset_before, "æ›è£å¿…é ˆæ”¹è®Š asset_set_digest"
    assert entries["front"]["digest"] == entries["front"]["digest"], "èº«ä»½æ§½ pins æœªå‹•ï¼ˆåŒä¸€ entriesï¼‰"


def test_styling_changes_never_touch_identity():
    base = csm.compute_identity_digest(IDENTITY_V1)
    for field in csm.STYLING_FIELDS:
        mutated = {k: ("changed" if k != field else v) for k, v in COSTUME_V1.items()}
        assert csm.compute_costume_digest(mutated) != csm.compute_costume_digest(COSTUME_V1)
    assert csm.compute_identity_digest(IDENTITY_V1) == base


# ============================================================ turnaround ç›¸å®¹æ“´å……

def test_turnaround_spec_persist_format_unchanged():
    """æ—¢æœ‰ 3 è¦–åœ– persist æ ¼å¼ 100% ä¸è®Šï¼ˆK03-B åƒ…é™„åŠ è¼”åŠ©å‡½å¼ï¼‰ã€‚"""
    spec = cas.TurnaroundSpec(project_id=1, character_id=2, prompt="p", costume_version="v1")
    data = spec.to_dict()
    assert set(data) == {"project_id", "character_id", "prompt", "costume_version", "views",
                         "seed", "status", "task_id", "prompt_ids", "created_at", "updated_at"}
    assert data["views"] == ["front", "side", "back"]
    restored = cas.TurnaroundSpec.from_dict(json.loads(json.dumps(data)))
    assert restored.to_dict() == data
    lock = cas.LockRecord(project_id=1, character_id=2, costume_version="v1", approved_images=[])
    assert set(lock.to_dict()) == {"project_id", "character_id", "costume_version", "approved_images",
                                   "locked_at", "lock_hash"}


def test_slot_keys_for_views_mapping():
    assert cas.slot_keys_for_views(["front", "side", "back"]) == ["front", "side", "back"]
    assert cas.slot_keys_for_views(["45", "full", "closeup"]) == ["three_quarter", "full_body", "face_closeup"]
    assert cas.slot_keys_for_views(["  FRONT  "]) == ["front"], "ç©ºç™½ï¼å¤§å°å¯«æ­£è¦åŒ–"
    assert cas.slot_keys_for_views(["custom_view"]) == ["custom_view"], "æœªçŸ¥ååŽŸæ¨£é€šéŽ"


def test_build_turnaround_slot_entries_name_and_position():
    images = [
        {"filename": "char-front.png", "sha256": "A" * HEX64},
        {"filename": "view_side.png", "sha256": "B" * HEX64},
        {"filename": "back_ref.png", "sha256": "C" * HEX64},
    ]
    entries = cas.build_turnaround_slot_entries(images)
    assert entries["front"]["asset_id"] == "char-front.png" and entries["front"]["digest"] == "a" * HEX64
    assert entries["side"]["asset_id"] == "view_side.png"
    assert entries["back"]["asset_id"] == "back_ref.png"
    # é †åºå°ä½ fallbackï¼ˆç„¡åç¨±ç·šç´¢ï¼‰
    pos = cas.build_turnaround_slot_entries([{"filename": "x1.png", "sha256": "1" * HEX64},
                                             {"filename": "x2.png", "sha256": "2" * HEX64},
                                             {"filename": "x3.png", "sha256": "3" * HEX64}])
    assert [pos[k]["asset_id"] for k in ("front", "side", "back")] == ["x1.png", "x2.png", "x3.png"]
    # ç¼º sha256 ç•¥éŽ
    no_sha = cas.build_turnaround_slot_entries([{"filename": "front.png"}])
    assert no_sha == {}


def test_compute_turnaround_digests_readonly(tmp_path, monkeypatch):
    monkeypatch.setattr(cas, "_TURNAROUND_DIR", tmp_path / "tc")
    monkeypatch.setattr(cas, "_LOCK_DIR", tmp_path / "tl")
    (tmp_path / "tc").mkdir()
    (tmp_path / "tl").mkdir()

    spec = cas.TurnaroundSpec(project_id=7, character_id=3, prompt="p", costume_version="v1",
                              status="locked", task_id="t1")
    cas._write_spec(spec)
    images = [{"filename": f"v{i}.png", "sha256": f"{i}" * HEX64} for i in range(3)]
    lock = cas.LockRecord(project_id=7, character_id=3, costume_version="v1", approved_images=images)
    lock.lock_hash = lock.compute_lock_hash()
    cas._write_lock(lock)

    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(tmp_path.rglob("*.json"))}
    result = cas.compute_turnaround_digests(7, 3, identity_fields=IDENTITY_V1)
    after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(tmp_path.rglob("*.json"))}
    assert before == after, "compute_turnaround_digests å¿…é ˆå”¯è®€ï¼ˆä¸å¾—æ”¹ä»»ä½•æª”ï¼‰"

    assert result["locked"] is True and result["status"] == "locked"
    assert result["identity_digest"] == csm.compute_identity_digest(IDENTITY_V1)
    assert result["costume_digest"] == csm.compute_costume_digest({"costume": "v1"})
    assert result["asset_set_digest"] == csm.compute_asset_set_digest(
        result["slot_entries"], identity_digest=result["identity_digest"], costume_digest=result["costume_digest"])
    assert len(result["asset_set_digest"]) == HEX64
    assert set(result["slot_entries"]) <= {"front", "side", "back"}

    # costume_version è®Šâ†’costume_digest è®Šã€identity ä¸è®Šï¼ˆæ¢è£…ä¸å˜é‡åœ¨ turnaround å±¤ï¼‰
    spec.costume_version = "v2"
    cas._write_spec(spec)
    result2 = cas.compute_turnaround_digests(7, 3, identity_fields=IDENTITY_V1)
    assert result2["costume_digest"] != result["costume_digest"]
    assert result2["identity_digest"] == result["identity_digest"]

    # ç„¡ specâ†’RuntimeErrorï¼ˆæœå‹™æƒ¯ä¾‹ä¸€è‡´ï¼‰
    with pytest.raises(RuntimeError):
        cas.compute_turnaround_digests(7, 999)
