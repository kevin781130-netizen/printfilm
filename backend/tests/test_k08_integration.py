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
    ContinuityEngine,
    LockedAssetMutationError,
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


def test_dedup_keeps_highest_severity_and_merges_same_key():
    engine = ContinuityEngine()
    # 同集同 rule 之两条 knowledge-early（不同角色）→ 同 dedup_key → 合并为一
    warnings, stats = engine.run(story_engine=_story_engine())
    knowledge = [w for w in warnings if w.rule_id == "story_character_knowledge_early"]
    assert stats["story"] == 3                 # 原始 3 条
    assert len(knowledge) == 1                 # 同键合并（c1/c2 同集同 rule）
    assert knowledge[0].severity == "P0"
    # 去重不丢其他规则
    assert any(w.rule_id == "story_foreshadowing_unplanted" for w in warnings)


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