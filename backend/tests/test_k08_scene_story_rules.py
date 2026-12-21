"""K08-B 測試｜Scene 連戲規則＋Story 跨集連續性引擎（純 CPU、零第三方）。

每條規則「合格不誤報」＋「不合格必抓到（驗 rule_id／evidence／shot_ids／severity）」成對覆蓋。
L5 真 GPU 視覺比對 GATED NOT RUN；confidence=1.0＝事實確定性（非模型分數，≠生成品質）。
"""
from __future__ import annotations

import pytest

from app.services.continuity_engine.scene_rules import check_scene_continuity
from app.services.continuity_engine.story_state import StoryContinuityEngine


def _scene(shots, scene_id="sc01"):
    return {"scene_id": scene_id, "episode_id": "ep01", "shots": shots}


def _shot(shot_id, **state):
    s = {"shot_id": shot_id}
    if state:
        s["state"] = state
    return s


BASE_STATE = {"location": "茶室", "time_of_day": "day", "weather": "clear",
              "lighting": "soft", "props_present": ["tea-set"], "spatial_relation": "A faces B"}


# ============================================================ Scene：合格不誤報

def test_scene_clean_consecutive_shots_no_warning():
    scene = _scene([_shot("s001", **BASE_STATE), _shot("s002", **BASE_STATE), _shot("s003", **BASE_STATE)])
    assert check_scene_continuity(scene) == []


def test_scene_props_order_insensitive_no_warning():
    a = dict(BASE_STATE); a["props_present"] = ["tea-set", "fan"]
    b = dict(BASE_STATE); b["props_present"] = ["fan", "tea-set"]
    scene = _scene([_shot("s001", **a), _shot("s002", **b)])
    assert check_scene_continuity(scene) == []   # list 順序不影響（frozenset 正規化）


def test_scene_time_skip_no_false_positive():
    mutated = dict(BASE_STATE); mutated["location"] = "碼頭"
    scene = _scene([_shot("s001", **BASE_STATE),
                    {"shot_id": "s002", "time_skip": True, "state": mutated}])
    assert check_scene_continuity(scene) == []   # 显式 time_skip→合法跳轉


def test_scene_transition_no_false_positive():
    mutated = dict(BASE_STATE); mutated["time_of_day"] = "night"
    scene = _scene([_shot("s001", **BASE_STATE),
                    {"shot_id": "s002", "scene_transition": True, "state": mutated}])
    assert check_scene_continuity(scene) == []


# ============================================================ Scene：不合格必抓到（六欄位成對）

def test_scene_location_mutation_caught():
    mutated = dict(BASE_STATE); mutated["location"] = "碼頭"
    scene = _scene([_shot("s001", **BASE_STATE), _shot("s002", **mutated)])
    ws = check_scene_continuity(scene)
    assert len(ws) == 1
    w = ws[0]
    assert w["rule_id"] == "scene_location_mutation" and w["severity"] == "P0"
    assert w["shot_ids"] == ("s001", "s002") and w["scene_id"] == "sc01"
    assert w["evidence"]["previous_value"] == "茶室" and w["evidence"]["current_value"] == "碼頭"
    assert w["evidence"]["previous_shot_id"] == "s001" and w["evidence"]["current_shot_id"] == "s002"


def test_scene_time_of_day_and_weather_mutations_caught():
    m1 = dict(BASE_STATE); m1["time_of_day"] = "night"
    m2 = dict(BASE_STATE); m2["time_of_day"] = "day"; m2["weather"] = "rain"
    scene = _scene([_shot("s001", **BASE_STATE), _shot("s002", **m1), _shot("s003", **m2)])
    ws = check_scene_continuity(scene)
    rules = [w["rule_id"] for w in ws]
    assert "scene_time_of_day_mutation" in rules and "scene_weather_mutation" in rules
    weather = next(w for w in ws if w["rule_id"] == "scene_weather_mutation")
    assert weather["severity"] == "P1" and weather["shot_ids"] == ("s002", "s003")


def test_scene_lighting_mutation_caught():
    mutated = dict(BASE_STATE); mutated["lighting"] = "harsh"
    scene = _scene([_shot("s001", **BASE_STATE), _shot("s002", **mutated)])
    ws = check_scene_continuity(scene)
    assert len(ws) == 1 and ws[0]["rule_id"] == "scene_lighting_mutation" and ws[0]["severity"] == "P2"


def test_scene_props_present_diff_caught():
    mutated = dict(BASE_STATE); mutated["props_present"] = ["tea-set", "letter"]
    scene = _scene([_shot("s001", **BASE_STATE), _shot("s002", **mutated)])
    ws = check_scene_continuity(scene)
    assert len(ws) == 1
    w = ws[0]
    assert w["rule_id"] == "scene_props_present_mutation"
    assert w["evidence"]["change"]["added"] == ["letter"] and w["evidence"]["change"]["removed"] == []


def test_scene_spatial_relation_mutation_caught():
    mutated = dict(BASE_STATE); mutated["spatial_relation"] = "A behind B"
    scene = _scene([_shot("s001", **BASE_STATE), _shot("s002", **mutated)])
    ws = check_scene_continuity(scene)
    assert len(ws) == 1 and ws[0]["rule_id"] == "scene_spatial_relation_mutation"


def test_scene_undeclared_field_disappearance_caught():
    scene = _scene([_shot("s001", **BASE_STATE), {"shot_id": "s002", "state": {"location": "茶室"}}])
    ws = check_scene_continuity(scene)
    rules = {w["rule_id"] for w in ws}
    assert "scene_time_of_day_mutation" in rules   # 後鏡未聲明欄位＝突變（fail-closed）
    assert all(w["evidence"]["current_value"] is None for w in ws)


def test_scene_invalid_input_fail_closed():
    with pytest.raises(ValueError):
        check_scene_continuity({"scene_id": "", "shots": []})
    with pytest.raises(ValueError):
        check_scene_continuity({"scene_id": "sc1", "shots": "not-a-list"})
    with pytest.raises(ValueError):
        check_scene_continuity({"scene_id": "sc1", "shots": [{"shot_id": ""}]})


# ============================================================ Story helpers

def _engine(**story):
    # 集间衔接一致：ep01.ending＝ep02.opening；ep02.ending＝ep03.opening（injury/mood 变化发生在集内）
    episodes = {
        "ep01": {"knowledge": {"c1": {"secret-A": 1}}, "ending": {"injury": "none", "mood": "calm"},
                 "opening": {"injury": "none", "mood": "calm"}},
        "ep02": {"knowledge": {}, "ending": {"injury": "light", "mood": "calm"},
                 "opening": {"injury": "none", "mood": "calm"}},
        "ep03": {"knowledge": {}, "ending": {"injury": "light", "mood": "tense"},
                 "opening": {"injury": "light", "mood": "calm"}},
    }
    base_story = {"secrets": {"secret-A": 3},
                  "relationships": {}, "timeline": [], "foreshadowing": [],
                  "costume_history": {}, "prop_ownership": {}}
    base_story.update(story)
    return StoryContinuityEngine(episodes=episodes, story=base_story)


# ============================================================ Story：七類成對

def test_story_clean_state_no_warning():
    # 全干净引擎（_engine() 基础态故意含 knowledge-early 供反向测——此处独立建全合格态）
    eng = StoryContinuityEngine(
        episodes={"ep01": {"knowledge": {}, "ending": {"injury": "none"}, "opening": {"injury": "none"}},
                  "ep02": {"knowledge": {}, "ending": {"injury": "none"}, "opening": {"injury": "none"}}},
        story={"secrets": {}, "relationships": {}, "timeline": [], "foreshadowing": [],
               "costume_history": {}, "prop_ownership": {}})
    assert eng.check_all() == []


def test_story_knowledge_early_caught_and_late_passes():
    eng = _engine()
    ws = eng.check_character_knowledge()
    assert len(ws) == 1
    w = ws[0]
    assert w["rule_id"] == "story_character_knowledge_early" and w["severity"] == "P0"
    assert w["evidence"]["char_id"] == "c1" and w["evidence"]["secret_id"] == "secret-A"
    assert w["evidence"]["learned_episode"] == 1 and w["evidence"]["revealed_episode"] == 3
    # 合格对：秘密揭示后（episode 3）才知道→不报
    eng2 = StoryContinuityEngine(
        episodes={"ep01": {"knowledge": {"c1": {"secret-A": 3}}}},
        story={"secrets": {"secret-A": 3}})
    assert eng2.check_character_knowledge() == []


def test_story_relationship_contradiction_caught_and_clean_passes():
    bad = _engine(relationships={("c1", "c2"): [{"status": "ally", "episode": 2},
                                                {"status": "enemy", "episode": 2}]})
    ws = bad.check_relationships()
    assert len(ws) == 1 and ws[0]["rule_id"] == "story_relationship_contradiction"
    assert set(ws[0]["evidence"]["conflicting_statuses"]) == {"ally", "enemy"}
    good = _engine(relationships={("c1", "c2"): [{"status": "ally", "episode": 1},
                                                 {"status": "enemy", "episode": 3}]})
    assert good.check_relationships() == []   # 不同集無矛盾


def test_story_timeline_order_caught_and_ordered_passes():
    bad = _engine(timeline=[{"event_id": "e1", "episode_id": "ep01", "order": 5},
                            {"event_id": "e2", "episode_id": "ep01", "order": 3}])
    ws = bad.check_timeline_order()
    assert len(ws) == 1 and ws[0]["rule_id"] == "story_timeline_order"
    assert ws[0]["evidence"]["earlier_event"]["order"] == 5
    good = _engine(timeline=[{"event_id": "e1", "episode_id": "ep01", "order": 1},
                             {"event_id": "e2", "episode_id": "ep02", "order": 2}])
    assert good.check_timeline_order() == []


def test_story_prev_episode_state_mismatch_caught_and_match_passes():
    bad = _engine()
    bad._episodes["ep03"]["opening"]["injury"] = "heavy"  # ep02 ending injury=light→不符（仅改 injury 制造单一矛盾）
    ws = bad.check_prev_episode_state()
    assert len(ws) == 1 and ws[0]["rule_id"] == "story_prev_episode_state_mismatch"
    assert ws[0]["evidence"]["key"] == "injury"
    assert ws[0]["evidence"]["prev_ending_value"] == "light" and ws[0]["evidence"]["next_opening_value"] == "heavy"
    assert _engine().check_prev_episode_state() == []


def test_story_foreshadowing_unplanted_and_repeat_caught():
    bad = _engine(foreshadowing=[
        {"foreshadow_id": "f1", "planted_episode": None, "paid_episode": 5},          # 未埋设直接回收
        {"foreshadow_id": "f2", "planted_episode": 1, "paid_episodes": [4, 6]},       # 重复回收
    ])
    ws = bad.check_foreshadowing()
    rules = [w["rule_id"] for w in ws]
    assert "story_foreshadowing_unplanted" in rules and "story_foreshadowing_repeat" in rules
    unplanted = next(w for w in ws if w["rule_id"] == "story_foreshadowing_unplanted")
    assert unplanted["evidence"]["foreshadow_id"] == "f1"
    good = _engine(foreshadowing=[{"foreshadow_id": "f3", "planted_episode": 1, "paid_episode": 4}])
    assert good.check_foreshadowing() == []


def test_story_costume_undeclared_change_caught_and_declared_passes():
    bad = _engine(costume_history={"c1": [{"episode": 1, "costume": "blue"},
                                          {"episode": 2, "costume": "red", "declared_change": False}]})
    ws = bad.check_costume_history()
    assert len(ws) == 1 and ws[0]["rule_id"] == "story_costume_undeclared_change"
    assert ws[0]["evidence"]["char_id"] == "c1"
    good = _engine(costume_history={"c1": [{"episode": 1, "costume": "blue"},
                                           {"episode": 2, "costume": "red", "declared_change": True}]})
    assert good.check_costume_history() == []


def test_story_prop_ownership_conflict_caught_and_sequential_passes():
    bad = _engine(prop_ownership={"sword": [{"char_id": "c1", "episode_from": 1, "episode_to": 3},
                                            {"char_id": "c2", "episode_from": 3, "episode_to": 5}]})
    ws = bad.check_prop_ownership()
    assert len(ws) == 1 and ws[0]["rule_id"] == "story_prop_ownership_conflict"
    assert ws[0]["severity"] == "P0"
    assert {ws[0]["evidence"]["owner_a"]["char_id"], ws[0]["evidence"]["owner_b"]["char_id"]} == {"c1", "c2"}
    good = _engine(prop_ownership={"sword": [{"char_id": "c1", "episode_from": 1, "episode_to": 2},
                                             {"char_id": "c2", "episode_from": 3, "episode_to": 5}]})
    assert good.check_prop_ownership() == []   # 顺序交接不重叠→合格


# ============================================================ K08-C QA 修補（F1 負向：旗標型別嚴格化）

def test_time_skip_non_bool_fail_closed():
    # K08-C F1："false" 非 bool——bool("false") 为 truthy 会误跳检查；必 fail-closed。
    with pytest.raises(ValueError):
        check_scene_continuity(_scene([_shot("s001", **BASE_STATE),
                                       {"shot_id": "s002", "time_skip": "false", "state": BASE_STATE}]))


def test_scene_transition_non_bool_fail_closed():
    with pytest.raises(ValueError):
        check_scene_continuity(_scene([_shot("s001", **BASE_STATE),
                                       {"shot_id": "s002", "scene_transition": 1, "state": BASE_STATE}]))


def test_time_skip_none_present_fail_closed():
    # 旗標「存在」即須為 bool——顯式 None 亦拒止（不靜默 bool() 放行）。
    with pytest.raises(ValueError):
        check_scene_continuity(_scene([_shot("s001", **BASE_STATE),
                                       {"shot_id": "s002", "time_skip": None, "state": BASE_STATE}]))


def test_story_duplicate_episode_and_bad_input_fail_closed():
    eng = _engine()
    with pytest.raises(ValueError):
        eng.add_episode("ep01", {})            # 重复集
    with pytest.raises(ValueError):
        eng.add_episode("", {})                # 空集 id
    with pytest.raises(ValueError):
        StoryContinuityEngine(episodes={"ep01": "not-a-mapping"})