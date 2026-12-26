"""K08-A 測試｜Continuity Engine 契約層（純 CPU、零第三方）。

正向＋反向成對覆蓋：非法 severity／layer／confidence／空 evidence 拒止、去重與嚴重度提升、
白名單豁免保留原警告、誤報缺 reason 拒止、鎖定資產自動改寫拒止且原物件未變、JSON 往返。
L5 真 GPU／視覺比對 GATED NOT RUN；模型分數 ≠ 真實品質（confidence 僅供排序）。
"""
from __future__ import annotations

import pytest

from app.services.asset_registry import AssetRegistry
from app.services.continuity_engine import (
    ContinuityError,
    ContinuityWarning,
    LockedAssetMutationError,
    LockedAssetMutationGuard,
    OverrideStore,
    WhitelistEntry,
)


def _warning(**kw):
    base = dict(warning_id="w1", rule_id="rule-eye-color", layer="character", severity="P1",
                confidence=0.82, evidence={"source": "shot-004", "digest": "abc123", "cause": "eye"},
                shot_ids=("s001", "s002"), scene_id="sc01")
    base.update(kw)
    return ContinuityWarning(**base)


# ============================================================ 嚴格驗證（反向成對）

def test_valid_warning_accepted():
    w = _warning()
    assert w.severity == "P1" and w.approval_state == "pending"
    assert w.dedup_key and len(w.dedup_key) == 64


def test_invalid_severity_rejected():
    with pytest.raises(ContinuityError) as e1:
        _warning(severity="P9")
    assert e1.value.code == "INVALID_SEVERITY"
    with pytest.raises(ContinuityError) as e2:
        _warning(severity="p0")            # 大小寫不寬容（精確枚舉）
    assert e2.value.code == "INVALID_SEVERITY"


def test_invalid_layer_rejected():
    with pytest.raises(ContinuityError) as e:
        _warning(layer="visuals")
    assert e.value.code == "INVALID_LAYER"


def test_confidence_range_rejected():
    with pytest.raises(ContinuityError) as e1:
        _warning(confidence=1.5)
    assert e1.value.code == "CONFIDENCE_OUT_OF_RANGE"
    with pytest.raises(ContinuityError) as e2:
        _warning(confidence=-0.1)
    assert e2.value.code == "CONFIDENCE_OUT_OF_RANGE"
    with pytest.raises(ContinuityError) as e3:
        _warning(confidence="high")
    assert e3.value.code == "CONFIDENCE_INVALID"
    assert _warning(confidence=0.0).confidence == 0.0   # 边界合法


def test_empty_evidence_rejected():
    with pytest.raises(ContinuityError) as e1:
        _warning(evidence={})
    assert e1.value.code == "EMPTY_EVIDENCE"
    with pytest.raises(ContinuityError) as e2:
        _warning(evidence=[])
    assert e2.value.code == "EMPTY_EVIDENCE"
    assert _warning(evidence=[{"source": "x"}]).evidence  # 非空 list 合法


def test_empty_shot_ids_rejected():
    with pytest.raises(ContinuityError) as e:
        _warning(shot_ids=())
    assert e.value.code == "EMPTY_SHOT_IDS"
    with pytest.raises(ContinuityError) as e2:
        _warning(shot_ids=("s1", "  "))
    assert e2.value.code == "EMPTY_SHOT_IDS"


def test_approval_state_guards():
    with pytest.raises(ContinuityError) as e1:      # approved 缺 whitelist_id
        _warning(approval_state="approved")
    assert e1.value.code == "APPROVAL_WHITELIST_REQUIRED"
    with pytest.raises(ContinuityError) as e2:      # false_positive 缺 reason
        _warning(approval_state="false_positive")
    assert e2.value.code == "FALSE_POSITIVE_REASON_REQUIRED"
    w = _warning(approval_state="approved", whitelist_id="wl-1")   # 合法 pair
    assert w.whitelist_id == "wl-1"


def test_dedup_key_stable_and_order_independent():
    a = _warning(shot_ids=("s002", "s001"))
    b = _warning(shot_ids=("s001", "s002"))
    assert a.dedup_key == b.dedup_key               # shot 順序不影響
    c = _warning(rule_id="other-rule")
    assert c.dedup_key != a.dedup_key               # 成因鍵不同→鍵不同


# ============================================================ 去重（嚴重度提升＋證據合併）

def test_deduplicate_merges_and_keeps_highest_severity():
    w_low = _warning(warning_id="wA", severity="P2",
                     evidence={"source": "shot-004", "cause": "eye", "extra": 1})
    w_high = _warning(warning_id="wB", severity="P0",
                      evidence={"source": "shot-005", "cause": "eye"})
    w_other = _warning(warning_id="wC", severity="P1", rule_id="rule-hair",
                       evidence={"source": "shot-006", "cause": "hair"})
    merged = OverrideStore.deduplicate_warnings([w_low, w_high, w_other])
    assert len(merged) == 2
    by_id = {w.warning_id: w for w in merged}
    assert by_id["wB"].severity == "P0"             # 保留最高嚴重度
    assert set(by_id["wB"].evidence.keys()) == {"source", "cause", "extra"}  # 證據合併（先見值優先）
    assert by_id["wB"].shot_ids == ("s001", "s002")
    assert by_id["wC"].severity == "P1"             # 不同鍵不合并


# ============================================================ 白名單豁免（保留原警告）

def test_whitelist_hit_marks_approved_but_keeps_warning():
    store = OverrideStore()
    store.add_whitelist(WhitelistEntry(whitelist_id="wl-01", rule_id="rule-eye-color",
                                       scope_scene_id="sc01", scope_shot_ids=("s002",),
                                       approved_by="director", reason="stylistic choice"))
    original = _warning(warning_id="w1")
    out = store.apply_whitelists([original])
    assert len(out) == 1                            # 警告保留（絕不靜默吞掉）
    assert out[0].approval_state == "approved" and out[0].whitelist_id == "wl-01"
    assert out[0].rule_id == "rule-eye-color" and out[0].severity == "P1"
    assert original.approval_state == "pending"     # 原物件未被改寫
    with pytest.raises(ContinuityError):            # 重複 whitelist_id 拒止
        store.add_whitelist(WhitelistEntry(whitelist_id="wl-01", rule_id="x",
                                           approved_by="d", reason="r"))


def test_whitelist_miss_and_scope_rules():
    store = OverrideStore()
    store.add_whitelist(WhitelistEntry(whitelist_id="wl-02", rule_id="rule-eye-color",
                                       scope_scene_id="sc99", approved_by="director", reason="r"))
    w = _warning(warning_id="w1")
    out = store.apply_whitelists([w])
    assert out[0].approval_state == "pending"       # scene 不符→不豁免
    store2 = OverrideStore()
    store2.add_whitelist(WhitelistEntry(whitelist_id="wl-03", rule_id="rule-eye-color",
                                        scope_shot_ids=("s999",), approved_by="director", reason="r"))
    assert store2.apply_whitelists([w])[0].approval_state == "pending"  # shot 交集為空→不豁免


# ============================================================ 誤報（缺 reason fail-closed）

def test_false_positive_requires_reason_and_reviewer():
    store = OverrideStore()
    with pytest.raises(ContinuityError) as e:
        store.mark_false_positive("w1", "", "reviewer")
    assert e.value.code == "FALSE_POSITIVE_REASON_REQUIRED"
    with pytest.raises(ContinuityError) as e2:
        store.mark_false_positive("w1", "real reason", "")
    assert e2.value.code == "FALSE_POSITIVE_REVIEWER_REQUIRED"
    rec = store.mark_false_positive("w1", "lighting artifact, not an error", "solar-qa")
    assert rec["reason"] == "lighting artifact, not an error"
    assert store.list_false_positives()[0][0] == "w1"


# ============================================================ 鎖定資產守衛（原物件未變）

def test_locked_state_mutation_forbidden_and_original_untouched():
    guard = LockedAssetMutationGuard()
    original = {"asset_id": "chr-01", "version": 3, "digest": "aaa111", "locked": True}
    snapshot = dict(original)
    with pytest.raises(LockedAssetMutationError) as e:
        guard.guard_state(locked=original["locked"], current_digest=original["digest"],
                          proposed_digest="bbb222")
    assert e.value.code == "LOCKED_ASSET_MUTATION_FORBIDDEN"
    assert original == snapshot                     # 原物件 100% 未變
    with pytest.raises(LockedAssetMutationError):   # K03 LOCKED 狀態語彙
        guard.guard_state(status="LOCKED", proposed_digest="bbb222")
    with pytest.raises(LockedAssetMutationError):   # K03 APPROVED_LOCKED 語彙
        guard.guard_state(status="APPROVED_LOCKED")


def test_protected_digest_mismatch_rejected_same_passes():
    guard = LockedAssetMutationGuard()
    guard.guard_state(current_digest="ccc333", proposed_digest="ccc333")   # 同 digest→放行
    with pytest.raises(LockedAssetMutationError) as e:
        guard.guard_state(current_digest="ccc333", proposed_digest="ddd444")
    assert e.value.code == "LOCKED_ASSET_MUTATION_FORBIDDEN"


def test_registry_consumption_pinned_override_vocabulary():
    # 消費 K03 asset_registry：已註冊資產（引用中）提議不同 digest→拒止（ASSET_PINNED_OVERRIDE 語彙）
    registry = AssetRegistry()
    registry.register({"type": "character_ref", "asset_id": "chr-ref-01", "project_id": "proj-1",
                       "version": 1, "digest": "sha256:eee555", "media_ref": "ref/chr01.png"})
    guard = LockedAssetMutationGuard(registry=registry)
    guard.guard_registry_asset("chr-ref-01", version=1, proposed_digest="sha256:eee555")  # 同 digest→放行
    with pytest.raises(LockedAssetMutationError) as e:
        guard.guard_registry_asset("chr-ref-01", version=1, proposed_digest="sha256:fff666")
    assert e.value.code == "LOCKED_ASSET_MUTATION_FORBIDDEN"
    assert e.value.asset_id == "chr-ref-01" and e.value.version == 1
    guard.guard_registry_asset("never-registered", version=1)   # 未注册→放行（非锁定）


# ============================================================ JSON 往返

# ============================================================ K08-C QA 修補（F1／F2 負向）

def test_bool_confidence_rejected():
    # K08-C F1：bool 是 int 子类——True 会被 float() 吞成 1.0；明拒。
    with pytest.raises(ContinuityError) as e1:
        _warning(confidence=True)
    assert e1.value.code == "CONFIDENCE_INVALID"
    with pytest.raises(ContinuityError) as e2:
        _warning(confidence=False)
    assert e2.value.code == "CONFIDENCE_INVALID"


def test_shot_ids_bare_string_and_nonstr_elements_rejected():
    # K08-C F2：裸字串 "s1" 会被逐字元迭代而误放行——型別严格化拒止。
    with pytest.raises(ContinuityError) as e1:
        _warning(shot_ids="s1")
    assert e1.value.code == "EMPTY_SHOT_IDS"
    with pytest.raises(ContinuityError) as e2:
        _warning(shot_ids=(123,))
    assert e2.value.code == "EMPTY_SHOT_IDS"


def test_shot_ids_valid_forms_accepted():
    w = _warning(shot_ids=["s001", "s002"])    # list 合法（规范化为 tuple）
    assert w.shot_ids == ("s001", "s002")
    assert _warning(shot_ids=("s1",)).shot_ids == ("s1",)


def test_warning_and_store_json_roundtrip():
    w = _warning(warning_id="wR", episode_id="ep01")
    w2 = ContinuityWarning.from_dict(w.to_dict())
    assert w2 == w and w2.dedup_key == w.dedup_key   # 往返等価（含穩定鍵）
    store = OverrideStore()
    store.add_whitelist(WhitelistEntry(whitelist_id="wl-09", rule_id="rule-eye-color",
                                       scope_shot_ids=("s001",), approved_by="director", reason="r"))
    store.mark_false_positive("wX", "duplicate of w1", "solar-qa")
    restored = OverrideStore.from_json(store.to_json())
    assert restored.list_whitelist()[0].whitelist_id == "wl-09"
    assert restored.list_false_positives()[0][0] == "wX"
    assert restored.apply_whitelists([_warning(warning_id="wR")])[0].approval_state == "approved"