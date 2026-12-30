"""T1 根治鏡 2 掉白底護欄（W4195）：有場景圖時併入防白底負向詞＋場景鎖定句；無場景圖不亂加。零 GPU。"""
from __future__ import annotations

import pytest

from app.services import tela_serve_client as t


def _shot(**kw):
    base = {"shot_no": 1, "prompt": "雨夜街頭近景", "duration_s": 6}
    base.update(kw)
    return base


def test_scene_image_two_refs_adds_white_bg_negative_and_lock():
    """兩張以上圖片參考＝角色圖＋場景圖：負向詞併入防白底，prompt 加場景鎖定句。"""
    plan = t.build_shot_request(_shot(character_refs=["c1.png"], refs=["scene.png"]), mode="short_drama")
    neg = plan.body.get("negative_prompt", "")
    assert "white background" in neg and "plain background" in neg and "studio backdrop" in neg
    assert "solid gray background" in neg and "empty white wall" in neg
    assert "嚴禁純白或灰白素底背景" in plan.body["prompt"]
    assert "近景或特寫" in plan.body["prompt"]


def test_single_ref_no_scene_keyword_does_not_add_white_bg():
    """僅一張參考圖且 prompt 未提場景定稿：不亂加防白底負向詞。"""
    plan = t.build_shot_request(_shot(character_refs=["c1.png"]), mode="short_drama")
    neg = plan.body.get("negative_prompt", "")
    assert "white background" not in neg
    assert "嚴禁純白或灰白素底背景" not in plan.body["prompt"]


def test_scene_keyword_in_prompt_triggers_guard():
    """prompt 提到場景定稿空景即觸發護欄（即使只有一張圖）。"""
    plan = t.build_shot_request(_shot(prompt="場景定稿空景，人物走入", character_refs=["c1.png"]), mode="short_drama")
    assert "white background" in plan.body.get("negative_prompt", "")
    assert "嚴禁純白或灰白素底背景" in plan.body["prompt"]


def test_merge_negative_dedupes_no_subtitles_and_white_bg():
    """防白底詞與防字幕詞安全合併：去重、不重複 token。"""
    plan = t.build_shot_request(_shot(character_refs=["c1.png"], refs=["scene.png"]), mode="short_drama")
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
    plan = t.build_shot_request(_shot(character_refs=["c1.png"], refs=["scene.png"]), mode="short_drama")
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
        assert "嚴禁純白或灰白素底背景" in r.json()["prompt"]


def test_h3_format_shot_no_scene_lock_without_scene_image():
    with _Client() as c:
        r = c.post("/api/director-workflow/h3-format-shot", json={"description": "雨夜街頭近景"})
        assert r.status_code == 200, r.text
        assert "嚴禁純白或灰白素底背景" not in r.json()["prompt"]
