"""T1 根治鏡 2 掉白底護欄（W4195／W4201 返修）：依明確標記 has_scene_ref 決定是否加防白底負向詞＋場景鎖定句。零 GPU。"""
from __future__ import annotations

import pytest

from app.services import tela_serve_client as t


def _shot(**kw):
    base = {"shot_no": 1, "prompt": "雨夜街頭近景", "duration_s": 6}
    base.update(kw)
    return base


def test_pure_character_two_refs_without_marker_does_not_trigger():
    """W4201 反例：純角色 2 圖、has_scene_ref=False（預設）→ 不誤觸發防白底。"""
    plan = t.build_shot_request(_shot(character_refs=["c1.png", "c2.png"]), mode="short_drama")
    assert "white background" not in plan.body.get("negative_prompt", "")
    assert "No plain white or gray backdrop" not in plan.body["prompt"]


def test_single_scene_image_with_marker_triggers():
    """W4201：單張真場景圖＋has_scene_ref=True → 觸發（消除單圖漏判）。"""
    plan = t.build_shot_request(_shot(refs=["scene.png"], has_scene_ref=True), mode="short_drama")
    neg = plan.body.get("negative_prompt", "")
    assert "white background" in neg and "plain background" in neg and "studio backdrop" in neg
    assert "solid gray background" in neg and "empty white wall" in neg
    assert "No plain white or gray backdrop" in plan.body["prompt"]
    assert "even in close-ups" in plan.body["prompt"]


def test_marker_with_character_and_scene_refs_triggers():
    """角色圖＋場景圖且 has_scene_ref=True → 觸發。"""
    plan = t.build_shot_request(_shot(character_refs=["c1.png"], refs=["scene.png"], has_scene_ref=True), mode="short_drama")
    assert "white background" in plan.body.get("negative_prompt", "")
    assert "No plain white or gray backdrop" in plan.body["prompt"]


def test_marker_without_any_image_ref_does_not_trigger():
    """has_scene_ref=True 但實際沒有任何圖片參考 → 不觸發（image_refs 須非空）。"""
    plan = t.build_shot_request(_shot(has_scene_ref=True), mode="short_drama")
    assert "white background" not in plan.body.get("negative_prompt", "")
    assert "No plain white or gray backdrop" not in plan.body["prompt"]


def test_ref_cap_cutting_scene_image_does_not_trigger():
    """W4205 反例：ref_cap=1 把尾端場景圖裁掉 → 不加防白底負向詞與場景鎖定句。"""
    plan = t.build_shot_request(
        _shot(character_refs=["c1.png"], refs=["scene.png"], has_scene_ref=True),
        mode="short_drama", ref_cap=1,
    )
    assert "white background" not in plan.body.get("negative_prompt", "")
    assert "No plain white or gray backdrop" not in plan.body["prompt"]
    assert plan.dropped_refs == 1


def test_ref_cap_keeping_scene_image_triggers():
    """W4205：ref_cap=2 保留尾端場景圖 → 正常觸發護欄。"""
    plan = t.build_shot_request(
        _shot(character_refs=["c1.png"], refs=["scene.png"], has_scene_ref=True),
        mode="short_drama", ref_cap=2,
    )
    assert "white background" in plan.body.get("negative_prompt", "")
    assert "No plain white or gray backdrop" in plan.body["prompt"]


def test_prop_before_scene_with_ref_cap_one_does_not_trigger():
    """W4209 反例：道具圖排在場景圖前、ref_cap=1 裁掉尾端場景圖 → 絕不誤加防白底詞。
    精確條件＝原始 image_refs 的最後一張（orig_images[-1]）仍在最終 refs（len(orig_images) <= ref_cap）。"""
    plan = t.build_shot_request(
        _shot(character_refs=[], refs=["prop.png", "scene.png"], has_scene_ref=True),
        mode="short_drama", ref_cap=1,
    )
    assert "white background" not in plan.body.get("negative_prompt", "")
    assert "No plain white or gray backdrop" not in plan.body["prompt"]
    assert plan.dropped_refs == 1


def test_prop_then_scene_with_ref_cap_two_triggers():
    """W4209：ref_cap=2 保留尾端場景圖 → 正常觸發（即使道具圖排在前面）。"""
    plan = t.build_shot_request(
        _shot(character_refs=[], refs=["prop.png", "scene.png"], has_scene_ref=True),
        mode="short_drama", ref_cap=2,
    )
    assert "white background" in plan.body.get("negative_prompt", "")
    assert "No plain white or gray backdrop" in plan.body["prompt"]


def test_merge_negative_dedupes_no_subtitles_and_white_bg():
    """防白底詞與防字幕詞安全合併：去重、不重複 token。"""
    plan = t.build_shot_request(_shot(character_refs=["c1.png"], refs=["scene.png"], has_scene_ref=True), mode="short_drama")
    neg = plan.body.get("negative_prompt", "")
    assert neg.count("white background") == 1
    assert "subtitles" in neg  # no_subtitles 預設開啟仍保留
    tokens = [x.strip() for x in neg.split(",")]
    assert len(tokens) == len(set(tokens))


def test_merge_negative_helper_orders_and_dedupes():
    merged = t._merge_negative(["a, b", "b, c", "c"])
    assert merged == "a, b, c"


@pytest.mark.parametrize("value", ["white background", "WHITE BACKGROUND", "  white background  "])
def test_white_bg_keywords_are_case_normalised_in_negative(value):
    plan = t.build_shot_request(_shot(character_refs=["c1.png"], refs=["scene.png"], has_scene_ref=True), mode="short_drama")
    assert "white background" in plan.body["negative_prompt"].lower()


class _Client:
    def __enter__(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api import director_workflow as dw
        app = FastAPI()
        app.include_router(dw.router, prefix="/api")
        app.dependency_overrides[dw.get_current_user] = lambda: object()
        app.dependency_overrides[dw.get_db] = lambda: None
        self.client = TestClient(app)
        return self.client

    def __exit__(self, *exc):
        return False


def test_h3_format_shot_scene_lock_guard_when_has_scene_image():
    with _Client() as c:
        r = c.post("/api/director-workflow/h3-format-shot", json={
            "description": "雨夜街頭近景", "has_scene_image": True,
            "bindings": [{"role_slot": 1, "name": "小美", "appearance": "黑色長髮"}],
        })
        assert r.status_code == 200, r.text
        assert "No plain white or gray backdrop" in r.json()["prompt"]


def test_h3_format_shot_no_scene_lock_without_scene_image():
    with _Client() as c:
        r = c.post("/api/director-workflow/h3-format-shot", json={"description": "雨夜街頭近景"})
        assert r.status_code == 200, r.text
        assert "No plain white or gray backdrop" not in r.json()["prompt"]
