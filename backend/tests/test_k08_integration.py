"""K08-C 整合測試｜真實物件串接 K03 AssetRegistry＋K08-A 契約＋K08-B 規則＋ContinuityEngine。

覆蓋：場景＋故事＋外部(K05語彙)混合端到端掃描、去重保留最高嚴重度、白名單豁免保留原警告、
誤報紀錄＋JSON 往返、鎖定資產自動改寫 fail-closed 拒止且原 K03 registry 紀錄未變、
非法輸入 fail-closed、story 警告集級語彙適配（不弱化 shot_ids 硬規則）。
L5 真 GPU／視覺比對 GATED NOT RUN；纯 CPU、零第三方。
"""
from __future__ import annotations

import pytest

from app.services.asset_registry import AssetRegistry
from app.services.continuity_engine import (
    ContinuityError,
    ContinuityWarning,
    ContinuityEngine,
    LockedAssetMutationError,
    LockedAssetMutationGuard,
    OverrideStore,
    StoryContinuityEngine,
    WhitelistEntry,
)


BASE_STATE = {"location": "茶室", "time_of_day": "day", "weather": "clear",
              "lighting": "soft", "props_present": ["tea-set"], "spatial_relation": "A faces B"}


def _shot(shot_id, **state):
    s = {"shot_id": shot_id}
    if state:
        s["state"] = state
    return s


def _scene_with_mutation():
    mutated = dict(BASE_STATE)
    mutated["location"] = "碼頭"
    mutated["lighting"] = "harsh"
    return {"scene_id": "sc01", "episode_id": "ep01",
            "shots": [_shot("s001", **BASE_STATE), _shot("s002", **mutated)]}


def _story_engine():
    return StoryContinuityEngine(
        episodes={"ep01": {"knowledge": {"c1": {"secret-A": 1}, "c2": {"secret-A": 1}},
                           "ending": {"injury": "none"}, "opening": {"injury": "none"}},
                  "ep02": {"knowledge": {}, "ending": {"injury": "light"},
                           "opening": {"injury": "none"}}},
        story={"secrets": {"secret-A": 5}, "relationships": {}, "timeline": [],
               "foreshadowing": [{"foreshadow_id": "f1", "planted_episode": None, "paid_episode": 9}],
               "costume_history": {}, "prop_ownership": {}})


# ============================================================ 端到端混合掃描

def test_end_to_end_mixed_scan_stats_and_story_adaptation():
    engine = ContinuityEngine()
    engine.ingest_external_warnings([
        {"rule_id": "k05-axis-180-violation", "severity": "P1", "layer": "visual",
         "evidence": {"shots": ["s001", "s002"], "axis": "crossed"},
         "scene_id": "sc01", "shot_ids": ["s001", "s002"]},
    ])
    warnings, stats = engine.run(scene=_scene_with_mutation(), story_engine=_story_engine())
    # 源計數：scene 2（location＋lighting）＋story 3（knowledge×2＋foreshadowing）＋external 1
    assert stats["scene"] == 2 and stats["story"] == 3 and stats["external"] == 1
    # story 警告集級語彙適配（不弱化 shot_ids 硬規則）
    story_ws = [w for w in warnings if w.layer == "story"]
    assert story_ws
    for w in story_ws:
        assert w.scene_id.startswith("episode:") and w.shot_ids and w.shot_ids[0] == w.scene_id
        assert w.episode_id and not any(not s.strip() for s in w.shot_ids)
    # 外部 K05 語彙警告完整保留
    ext = [w for w in warnings if w.rule_id == "k05-axis-180-violation"]
    assert len(ext) == 1 and ext[0].layer == "visual"
    assert stats["total"] == len(warnings)


def test_dedup_alice_bob_not_swallowed_and_same_evidence_merges():
    # K08-C CLAUDE-FIX 必修 1：无 cause 时 dedup_key 用 canonicalized 整份 evidence——
    # 同集同 rule 之 c1/c2 knowledge-early（不同角色）**不互吞**。
    engine = ContinuityEngine()
    warnings, stats = engine.run(story_engine=_story_engine())
    knowledge = [w for w in warnings if w.rule_id == "story_character_knowledge_early"]
    assert stats["story"] == 3
    assert len(knowledge) == 2                 # alice/bob 不互吞
    assert {w.evidence["char_id"] for w in knowledge} == {"c1", "c2"}
    # 相同证据（同键）不同严重度→合并保留最高
    def _w(wid, sev):
        return ContinuityWarning(warning_id=wid, rule_id="rule-x", layer="story", severity=sev,
                                 confidence=0.9, evidence={"cause": "same"},
                                 shot_ids=("episode:ep01",), scene_id="episode:ep01", episode_id="ep01")
    merged = OverrideStore.deduplicate_warnings([_w("m1", "P2"), _w("m2", "P0")])
    assert len(merged) == 1 and merged[0].severity == "P0"


def test_ingest_strict_validation_atomic_no_pollution():
    # K08-C CLAUDE-FIX 必修 2：ingest 当下严格验证＋原子批次——任一失败整批不写入。
    engine = ContinuityEngine()
    good = {"rule_id": "k05-ok", "severity": "P1", "evidence": {"a": 1}}
    for bad in (
        {"rule_id": "k05-bad", "severity": "P1", "evidence": {"a": 1}, "confidence": True},   # bool confidence
        {"rule_id": "k05-bad", "severity": "P1", "evidence": {"a": 1}, "shot_ids": "s12"},   # 裸字串
        {"rule_id": "k05-bad", "severity": "P1", "evidence": {"a": 1}, "layer": "bogus"},    # 非法 layer
    ):
        with pytest.raises(ContinuityError):
            engine.ingest_external_warnings([good, bad])
        assert engine.run()[1]["external"] == 0        # run() 未被污染
    assert engine.ingest_external_warnings([good, dict(good, rule_id="k05-ok2")]) == 2
    assert engine.run()[1]["external"] == 2


def test_story_prop_sword_ring_and_non_adjacent_overlap():
    # K08-C CLAUDE-FIX 必修 3：不相邻道具归属重叠必报；sword/ring 不互吞。
    eng = StoryContinuityEngine(
        episodes={"ep01": {"ending": {}, "opening": {}}},
        story={"secrets": {}, "relationships": {}, "timeline": [], "foreshadowing": [],
               "costume_history": {},
               "prop_ownership": {
                   "sword": [{"char_id": "c1", "episode_from": 1, "episode_to": 5},
                             {"char_id": "c2", "episode_from": 2, "episode_to": 3},
                             {"char_id": "c3", "episode_from": 6, "episode_to": 7}],
                   "ring": [{"char_id": "c4", "episode_from": 2, "episode_to": 5}]}})
    conflicts = eng.check_prop_ownership()
    pairs = {(w["evidence"]["prop_id"], w["evidence"]["owner_a"]["char_id"],
              w["evidence"]["owner_b"]["char_id"]) for w in conflicts}
    assert ("sword", "c1", "c2") in pairs            # 不相邻重叠（旧版相邻比对漏报）
    assert len(conflicts) == 1                        # ring 单区间→无冲突；c1/c3 不重叠


def test_story_cross_episode_timeline_inversion_caught():
    # K08-C CLAUDE-FIX 必修 3：跨集时间倒序（后宣告事件属更早集）必报。
    eng = StoryContinuityEngine(
        episodes={"ep01": {"ending": {}, "opening": {}}, "ep02": {"ending": {}, "opening": {}}},
        story={"secrets": {}, "relationships": {},
               "timeline": [{"event_id": "e2", "episode_id": "ep02", "order": 1},
                            {"event_id": "e1", "episode_id": "ep01", "order": 5}],
               "foreshadowing": [], "costume_history": {}, "prop_ownership": {}})
    ws = eng.check_timeline_order()
    assert len(ws) == 1 and ws[0]["rule_id"] == "story_timeline_order"
    assert ws[0]["evidence"]["type"] == "episode_order_inversion"


def test_story_declared_change_non_bool_fail_closed():
    # K08-C CLAUDE-FIX 必修 3："false"/1 非 bool→fail-closed（绝不 bool("false")==True 当已声明）。
    for bad in ("false", 1):
        eng = StoryContinuityEngine(
            episodes={"ep01": {"ending": {}, "opening": {}}},
            story={"secrets": {}, "relationships": {}, "timeline": [], "foreshadowing": [],
                   "costume_history": {"c1": [{"episode": 1, "costume": "blue"},
                                              {"episode": 2, "costume": "red", "declared_change": bad}]},
                   "prop_ownership": {}})
        with pytest.raises(ValueError):
            eng.check_costume_history()


def test_guard_version_string_and_registry_exception_fail_closed():
    # K08-C CLAUDE-FIX 必修 4：version="v2" 绕过企図＋registry 意外故障→fail-closed。
    registry = AssetRegistry()
    registry.register({"type": "character_ref", "asset_id": "chr-ref-01", "project_id": "proj-1",
                       "version": 1, "digest": "sha256:aaa111", "media_ref": "ref/chr01.png"})
    with pytest.raises(LockedAssetMutationError):     # version="v2"→int() ValueError→fail-closed
        LockedAssetMutationGuard(registry=registry).guard_registry_asset(
            "chr-ref-01", version="v2", proposed_digest="sha256:aaa111")

    class BrokenRegistry:
        def resolve(self, asset_id, version):
            raise RuntimeError("registry internal failure")

    with pytest.raises(LockedAssetMutationError):     # 非预期例外→fail-closed
        LockedAssetMutationGuard(registry=BrokenRegistry()).guard_registry_asset("any", version=1)
    # 明确未注册（REFERENCE_ASSET_INVALID）→放行
    LockedAssetMutationGuard(registry=registry).guard_registry_asset("never-registered", version=1)
    # 任一版本 pinned（project_id 全版本扫描）→要求版本未注册亦 fail-closed
    registry.pin("chr-ref-01", 1, holder="shot-001")
    with pytest.raises(LockedAssetMutationError):
        LockedAssetMutationGuard(registry=registry, project_id="proj-1").guard_registry_asset(
            "chr-ref-01", version=2, proposed_digest="sha256:aaa111")


def test_guard_project_id_scan_passes_when_no_version_pinned():
    # 正向对照：全版本扫描——无任何版本 pinned→放行（扫描本身不产生误拒）。
    registry = AssetRegistry()
    registry.register({"type": "character_ref", "asset_id": "chr-ref-02", "project_id": "proj-9",
                       "version": 1, "digest": "sha256:ccc111", "media_ref": "ref/chr02.png"})
    registry.register({"type": "character_ref", "asset_id": "chr-ref-02", "project_id": "proj-9",
                       "version": 2, "digest": "sha256:ccc222", "media_ref": "ref/chr02-v2.png"})
    guard = LockedAssetMutationGuard(registry=registry, project_id="proj-9")
    guard.guard_registry_asset("chr-ref-02", version=1, proposed_digest="sha256:ccc111")  # 同 digest→放行
    guard.guard_registry_asset("not-listed-asset", version=1)                              # 未注册→放行


def test_story_timeline_same_episode_inversion_type():
    eng = StoryContinuityEngine(
        episodes={"ep01": {"ending": {}, "opening": {}}},
        story={"secrets": {}, "relationships": {},
               "timeline": [{"event_id": "e1", "episode_id": "ep01", "order": 5},
                            {"event_id": "e2", "episode_id": "ep01", "order": 3}],
               "foreshadowing": [], "costume_history": {}, "prop_ownership": {}})
    ws = eng.check_timeline_order()
    assert len(ws) == 1 and ws[0]["evidence"]["type"] == "order_inversion"


def test_from_json_rejects_empty_false_positive_fields():
    # K08-C 順修 1：from_json 还原误报纪录同样验证 reason/reviewer 非空。
    data = {"schema": "filmptr.continuity_overrides.v1", "whitelist": [],
            "false_positives": {"w1": {"reason": "", "reviewer": "x"}}}
    with pytest.raises(ContinuityError):
        OverrideStore.from_json(data)
    data["false_positives"]["w1"] = {"reason": "r", "reviewer": ""}
    with pytest.raises(ContinuityError):
        OverrideStore.from_json(data)


# ============================================================ K08-FINAL-3FIX（必修 1–3＋順修 F-1）

def _scene_location_change(new_location):
    mutated = dict(BASE_STATE)
    mutated["location"] = new_location
    return {"scene_id": "sc01", "episode_id": "ep01",
            "shots": [_shot("s001", **BASE_STATE), _shot("s002", **mutated)]}


def test_scene_false_positive_not_carried_to_new_problem():
    # 必修 1：a→b 標誤報後，新問題 a→moon 产生不同 warning_id／dedup_key，不沿用旧标记。
    engine = ContinuityEngine()
    w1, _ = engine.run(scene=_scene_location_change("b"))
    target = next(w for w in w1 if w.rule_id == "scene_location_mutation")
    engine.mark_false_positive(target, "intentional location jump", "solar-qa")
    w2, _ = engine.run(scene=_scene_location_change("moon"))
    t2 = next(w for w in w2 if w.rule_id == "scene_location_mutation")
    assert t2.approval_state == "pending"                    # 不沿用旧误报
    assert t2.warning_id != target.warning_id
    assert t2.dedup_key != target.dedup_key


def test_dedup_key_false_positive_match_no_keyerror():
    # 必修 2：同 dedup_key 不同 warning_id→run() 不炸 KeyError 且正確帶出理由。
    engine = ContinuityEngine()
    warnings, _ = engine.run(story_engine=_story_engine())
    target = next(w for w in warnings if w.rule_id == "story_foreshadowing_unplanted")
    engine.store.mark_false_positive("some-other-id", "same issue, different id",
                                     "solar-qa", dedup_key=target.dedup_key)
    warnings2, _ = engine.run(story_engine=_story_engine())   # 重跑——旧版会 KeyError
    t2 = next(w for w in warnings2 if w.rule_id == "story_foreshadowing_unplanted")
    assert t2.approval_state == "false_positive"
    assert t2.false_positive_reason == "same issue, different id"


def test_list_evidence_second_item_distinct_not_swallowed():
    # 必修 3：list 型 evidence 首項相同、第二項不同→保留 2 條不互吞。
    def _w(wid, detail):
        return ContinuityWarning(warning_id=wid, rule_id="rule-l", layer="visual", severity="P1",
                                 confidence=0.9, evidence=[{"source": "a"}, {"detail": detail}],
                                 shot_ids=("s1",), scene_id="sc1")
    merged = OverrideStore.deduplicate_warnings([_w("l1", "x"), _w("l2", "y")])
    assert len(merged) == 2


def test_ingest_bad_shot_element_and_missing_evidence_unified_error():
    # 順修 F-1：shot_ids=[123] 與缺 evidence 皆拋 ContinuityError（非 TypeError/KeyError）且整批 0 寫入。
    engine = ContinuityEngine()
    with pytest.raises(ContinuityError):
        engine.ingest_external_warnings([{"rule_id": "x", "severity": "P1",
                                          "evidence": {"a": 1}, "shot_ids": [123]}])
    assert engine.run()[1]["external"] == 0
    with pytest.raises(ContinuityError):
        engine.ingest_external_warnings([{"rule_id": "x", "severity": "P1"}])
    assert engine.run()[1]["external"] == 0


def test_rerun_preserves_false_positive_state():
    # K08-C 順修 2：run() 重跑保留既已标记之 false_positive（warning_id 对映）。
    engine = ContinuityEngine()
    scene = _scene_with_mutation()
    w1, _ = engine.run(scene=scene)
    target = next(w for w in w1 if w.rule_id == "scene_lighting_mutation")
    engine.mark_false_positive(target, "graded intentionally", "solar-qa")
    w2, _ = engine.run(scene=scene)
    t2 = next(w for w in w2 if w.rule_id == "scene_lighting_mutation")
    assert t2.approval_state == "false_positive"
    assert t2.false_positive_reason == "graded intentionally"


# ============================================================ 白名單豁免保留原警告

def test_whitelist_keeps_warning_approved_through_engine():
    engine = ContinuityEngine()
    engine.store.add_whitelist(WhitelistEntry(
        whitelist_id="wl-loc", rule_id="scene_location_mutation", scope_scene_id="sc01",
        approved_by="director", reason="location jump is intentional montage"))
    warnings, stats = engine.run(scene=_scene_with_mutation())
    loc = [w for w in warnings if w.rule_id == "scene_location_mutation"]
    assert len(loc) == 1                       # 警告保留（絕不靜默吞掉）
    assert loc[0].approval_state == "approved" and loc[0].whitelist_id == "wl-loc"
    assert stats["whitelisted"] == 1
    # 未命中白名单之警告维持 pending
    assert any(w.rule_id == "scene_lighting_mutation" and w.approval_state == "pending" for w in warnings)


# ============================================================ 误报纪录＋JSON 往返

def test_false_positive_and_json_roundtrip():
    engine = ContinuityEngine()
    warnings, _ = engine.run(scene=_scene_with_mutation())
    target = next(w for w in warnings if w.rule_id == "scene_lighting_mutation")
    marked = engine.mark_false_positive(target, "lighting graded intentionally per scene", "solar-qa")
    assert marked.approval_state == "false_positive"
    assert marked.false_positive_reason == "lighting graded intentionally per scene"
    fps = engine.store.list_false_positives()
    assert len(fps) == 1 and fps[0][1]["reviewer"] == "solar-qa"
    restored = OverrideStore.from_json(engine.store.to_json())
    assert restored.list_false_positives()[0][0] == fps[0][0]


# ============================================================ 锁定资产 fail-closed（真实 K03 registry）

def test_locked_asset_mutation_fail_closed_and_registry_untouched():
    registry = AssetRegistry()
    registry.register({"type": "character_ref", "asset_id": "chr-ref-01", "project_id": "proj-1",
                       "version": 1, "digest": "sha256:aaa111", "media_ref": "ref/chr01.png"})
    engine = ContinuityEngine(registry=registry)
    before = registry.resolve("chr-ref-01", 1)
    with pytest.raises(LockedAssetMutationError) as exc:
        engine.propose_asset_mutation("chr-ref-01", version=1, proposed_digest="sha256:bbb222")
    assert exc.value.code == "LOCKED_ASSET_MUTATION_FORBIDDEN"
    after = registry.resolve("chr-ref-01", 1)
    assert after["digest"] == before["digest"] == "sha256:aaa111"   # 原 K03 纪录 100% 未变
    # 同 digest 提议→守卫通过但不自动套用
    result = engine.propose_asset_mutation("chr-ref-01", version=1, proposed_digest="sha256:aaa111")
    assert result["applied"] is False
    # locked=True / LOCKED 状态 → 拒止
    with pytest.raises(LockedAssetMutationError):
        engine.propose_asset_mutation("any", locked=True)
    with pytest.raises(LockedAssetMutationError):
        engine.propose_asset_mutation("any", status="APPROVED_LOCKED")


# ============================================================ 非法输入 fail-closed

def test_invalid_inputs_fail_closed():
    engine = ContinuityEngine()
    with pytest.raises(ContinuityError):       # 外部警告缺 evidence
        engine.ingest_external_warnings([{"rule_id": "x", "severity": "P1", "evidence": {}}])
    with pytest.raises(ContinuityError):       # 外部警告非法 severity
        engine.ingest_external_warnings([{"rule_id": "x", "severity": "P9", "evidence": {"a": 1}}])
    with pytest.raises(ContinuityError):       # 外部警告缺 rule_id
        engine.ingest_external_warnings([{"severity": "P1", "evidence": {"a": 1}}])
    with pytest.raises(ValueError):            # scene shots 非法型別
        engine.run(scene={"scene_id": "sc1", "shots": "not-a-list"})
    # K08-C F1：time_skip 非 bool → fail-closed
    with pytest.raises(ValueError):
        engine.run(scene={"scene_id": "sc1", "shots": [
            _shot("s001", **BASE_STATE), {"shot_id": "s002", "time_skip": "false", "state": BASE_STATE}]})