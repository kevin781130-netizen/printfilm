# -*- coding: utf-8 -*-
"""FP180-A5｜idea_to_preprod CPU 測試（假 LLM，不呼叫外部服務；純 stdlib＋pytest）。

覆蓋：正常／缺欄位／總長不足（gap fail-closed 不截斷）／格式切換（vertical_ad
锁定 9:16）／畸形 LLM 输出／既有模型寫入（DramaScript/Episode/Fragment/Asset）。
"""
from __future__ import annotations

import json

import pytest

from app.models_drama import (DramaAsset, DramaEpisode,
                              DramaEpisodeFragment, DramaProject, DramaScript)
from app.services.idea_to_preprod import (
    FORMATS,
    MIN_TOTAL_SEC,
    IdeaToPreprodError,
    plan_from_idea,
    write_plan_to_project,
)


def _fake_llm(n_shots: int = 7, per_sec: int = 26, *, mutate=None):
    """假 LLM：回傳結構化合規輸出（Σ=26×n_shots）。mutate 用于缺陷构造。"""
    def llm(payload: dict):
        result = {
            "title": "測試構想",
            "characters": [
                {"name": "主角甲", "role": "protagonist",
                 "voice_requirement": "温暖男声"},
                {"name": "主角乙", "role": "deuteragonist"},
            ],
            "scenes": [
                {"name": "場景一", "description": "城市清晨"},
                {"name": "場景二", "description": "屋頂黃昏"},
            ],
            "shots": [
                {"order": i + 1, "duration_sec": per_sec,
                 "dialogue": f"對白 {i + 1}",
                 "audio_requirement": "環境音" if i % 2 == 0 else ""}
                for i in range(n_shots)
            ],
        }
        if mutate:
            mutate(result, payload)
        return result
    return llm


class FakeSession:
    def __init__(self):
        self.added: list = []

    def add(self, obj):
        self.added.append(obj)


def _project():
    p = DramaProject(title="FP180-A5 測試專案")
    p.id = 1
    return p


# ---------- 正常路径 ----------

def test_plan_ok_meets_target():
    res = plan_from_idea(idea="一個少年在屋頂追夢的故事", format="short_drama",
                         llm=_fake_llm(n_shots=7, per_sec=26))  # Σ=182
    assert res["status"] == "ok"
    assert res["total_sec"] == 182
    assert res["plan"]["format"] == "short_drama"
    orders = [s["order"] for s in res["plan"]["shots"]]
    assert orders == sorted(orders)


def test_plan_default_target_is_181():
    res = plan_from_idea(idea="x" * 8, format="mv", llm=_fake_llm(7, 26))
    assert res["target_total_sec"] == MIN_TOTAL_SEC == 181
    assert res["status"] == "ok"


def test_plan_boundary_exactly_181_ok():
    res = plan_from_idea(idea="邊界測試", format="animation",
                         llm=_fake_llm(n_shots=181, per_sec=1))
    assert res["status"] == "ok"
    assert res["total_sec"] == 181


# ---------- 總長不足：gap fail-closed，不靜默截斷 ----------

def test_plan_gap_returns_missing_sec():
    res = plan_from_idea(idea="總長不足", format="short_drama",
                         llm=_fake_llm(n_shots=4, per_sec=25))  # Σ=100
    assert res["status"] == "gap"
    assert res["gap_sec"] == 81
    assert res["target_total_sec"] == 181
    assert res["total_sec"] == 100


def test_plan_gap_does_not_truncate_shots():
    res = plan_from_idea(idea="不截斷", format="mv",
                         llm=_fake_llm(n_shots=4, per_sec=25))
    # 缺口回傳但 plan 内鏡數完整保留（不靜默丢弃镜头）
    assert len(res["plan"]["shots"]) == 4


# ---------- 缺欄位／畸形輸出 fail-closed ----------

def test_missing_shot_duration_rejected():
    def mutate(result, payload):
        del result["shots"][0]["duration_sec"]
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="缺欄位", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    # 缺 duration_sec → None → _strict_int 拒（INVALID_INT；fail-closed 精确码）
    assert ctx.value.code == "INVALID_INT"


def test_missing_character_name_rejected():
    def mutate(result, payload):
        del result["characters"][0]["name"]
    with pytest.raises(IdeaToPreprodError):
        plan_from_idea(idea="缺名", format="short_drama",
                       llm=_fake_llm(mutate=mutate))


def test_shots_not_list_rejected():
    def mutate(result, payload):
        result["shots"] = "not-a-list"
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="型別錯", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "SCHEMA_TYPE"


def test_bool_duration_rejected():
    def mutate(result, payload):
        result["shots"][0]["duration_sec"] = True
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="bool 冒充", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "INVALID_INT"


def test_extra_top_level_keys_rejected():
    def mutate(result, payload):
        result["unexpected"] = 1
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="多餘欄位", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "SCHEMA_EXTRA_KEYS"


def test_duplicate_shot_order_rejected():
    def mutate(result, payload):
        result["shots"][1]["order"] = result["shots"][0]["order"]
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="order 重複", format="short_drama",
                       llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "DUPLICATE_SHOT_ORDER"


def test_llm_non_dict_rejected():
    for bad in (None, "json", [1, 2], 42):
        with pytest.raises(IdeaToPreprodError) as ctx:
            plan_from_idea(idea="bad llm", format="short_drama",
                           llm=lambda payload, b=bad: b)
        assert ctx.value.code == "LLM_INVALID_OUTPUT"


def test_llm_non_callable_rejected():
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="no llm", format="short_drama", llm="not-callable")
    assert ctx.value.code == "LLM_REQUIRED"


# ---------- 輸入驗證／格式切換 ----------

def test_idea_invalid_rejected():
    for bad in ("", "   ", "含\u200b零寬", None, 42):
        with pytest.raises(IdeaToPreprodError):
            plan_from_idea(idea=bad, format="short_drama", llm=_fake_llm())


def test_format_whitelist_enforced():
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="bad format", format="tiktok", llm=_fake_llm())
    assert ctx.value.code == "FORMAT_UNSUPPORTED"
    for fmt in FORMATS:  # 五格式全可接受
        res = plan_from_idea(idea="格式巡禮", format=fmt, llm=_fake_llm(7, 26))
        assert res["plan"]["format"] == fmt


def test_target_below_min_rejected():
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="太短", format="short_drama", target_total_sec=180,
                       llm=_fake_llm())
    assert ctx.value.code == "TARGET_BELOW_MIN"


def test_vertical_ad_locked_aspect():
    # 锁定 9:16：shot 带 16:9 → 拒；9:16 → 过
    def mutate_169(result, payload):
        result["shots"][0]["aspect_ratio"] = "16:9"
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="直式广告", format="vertical_ad",
                       llm=_fake_llm(mutate=mutate_169))
    assert ctx.value.code == "ASPECT_LOCKED"
    res = plan_from_idea(idea="直式广告", format="vertical_ad",
                         llm=_fake_llm(7, 26))
    assert res["plan"]["aspect_ratio"] == "9:16"


def test_invalid_aspect_rejected():
    def mutate(result, payload):
        result["shots"][0]["aspect_ratio"] = "4:3x"
    with pytest.raises(IdeaToPreprodError) as ctx:
        plan_from_idea(idea="非法畫幅", format="mv", llm=_fake_llm(mutate=mutate))
    assert ctx.value.code == "INVALID_ASPECT"


# ---------- 既有模型寫入（同一專案，不建重複模型） ----------

def test_write_plan_uses_existing_models():
    res = plan_from_idea(idea="寫入測試", format="short_drama",
                         llm=_fake_llm(7, 26))
    assert res["status"] == "ok"
    project = _project()
    session = FakeSession()
    out = write_plan_to_project(project, res["plan"], session=session,
                                source="一句構想：追夢少年")
    # 型別断言：全為既有 models_drama 模型（無新模型）
    assert isinstance(out["script"], DramaScript)
    assert isinstance(out["episode"], DramaEpisode)
    assert all(isinstance(f, DramaEpisodeFragment) for f in out["fragments"])
    assert all(isinstance(a, DramaAsset) for a in out["assets"])
    # sort_order 连号；duration_sec 落档；content 可解析且含对白/声音需求
    orders = [f.sort_order for f in out["fragments"]]
    assert orders == list(range(len(res["plan"]["shots"])))
    for f, shot in zip(out["fragments"], res["plan"]["shots"]):
        assert f.duration_sec == shot["duration_sec"]
        parsed = json.loads(f.content)
        assert parsed["order"] == shot["order"]
        assert f.params["dialogue"] == shot["dialogue"]
        assert f.params["audio_requirement"] == shot["audio_requirement"]
    # 角色资产
    assert len(out["assets"]) == len(res["plan"]["characters"])
    assert all(a.type == "character" for a in out["assets"])
    # script episode_content 承载完整 plan
    assert out["script"].episode_content["format"] == "short_drama"
    assert out["total_sec"] == 182
    # 所有物件均经 session.add（假 session 收齐）
    assert len(session.added) == 1 + 1 + len(out["fragments"]) + len(out["assets"])


def test_write_plan_empty_shots_rejected():
    project = _project()
    with pytest.raises(IdeaToPreprodError) as ctx:
        write_plan_to_project(project, {"format": "mv", "shots": []},
                              session=FakeSession())
    assert ctx.value.code == "INVALID_PLAN"


def test_write_plan_invalid_plan_rejected():
    with pytest.raises(IdeaToPreprodError):
        write_plan_to_project(_project(), "not-a-plan", session=FakeSession())


if __name__ == "__main__":
    pytest.main([__file__, "-v"])