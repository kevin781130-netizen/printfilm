"""UNI-director：導演審批與派發欄位（execution_mode / target_duration_sec / approval_status）。

驗證 create_storyboard_shot / update_shot_director_fields / get_dispatchable_shots
的三個新欄位、預設值、輸入驗證、skip/審批派發閘門，以及與舊資料的向下相容。
"""
from __future__ import annotations

from copy import deepcopy

import pytest

from app.printfilm_studio.canvas.codec import decode_canvas_document, encode_canvas_document
from app.printfilm_studio.production_dispatch import ProductionDispatchError
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    confirm_asset,
    create_storyboard_shot,
    get_dispatchable_shots,
    update_shot_director_fields,
    upsert_asset,
)
from app.services.media_models import register_local_video_strategy


def _empty_canvas() -> dict:
    return {"version": 1, "toonflowCanvas": True, "nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1}}


def _seed_confirmed_assets(doc, project_id: int):
    doc, hero, _ = upsert_asset(
        doc, project_id=project_id, asset_id="char-hero", kind="character",
        name="林岚", media_url="http://127.0.0.1:8000/static/hero.png",
    )
    doc, _ = confirm_asset(doc, project_id=project_id, asset_id="char-hero")
    return doc


def _make_shot(doc, project_id: int, shot_id: str = "shot-01", **kw):
    defaults = dict(
        order=1, title="镜头1", prompt="测试镜头", asset_ids=["char-hero"],
        duration=5,
    )
    defaults.update(kw)
    return create_storyboard_shot(doc, project_id=project_id, shot_id=shot_id, **defaults)


def test_create_storyboard_shot_defaults_are_dispatchable_except_approval():
    """新欄位預設值：execution_mode='video'、target_duration_sec=5.0、approval_status='draft'。
    舊資料不受影響：approval_status='draft' 所以預設不可派發。
    """
    register_local_video_strategy("wan2.1-local")
    doc = _empty_canvas()
    project_id = 42
    doc = _seed_confirmed_assets(doc, project_id)

    doc, shot = _make_shot(doc, project_id, "shot-01")
    assert shot["execution_mode"] == "video"
    assert shot["target_duration_sec"] == 5.0
    assert shot["approval_status"] == "draft"

    # 預設 draft 不可派發（雖然 execution_mode 為 video）
    assert len(get_dispatchable_shots(encode_canvas_document(doc), project_id)) == 0


def test_create_storyboard_shot_explicit_fields():
    """明確傳入三個新欄位應被原樣寫入。"""
    register_local_video_strategy("wan2.1-local")
    doc = _empty_canvas()
    project_id = 42
    doc = _seed_confirmed_assets(doc, project_id)

    doc, shot = _make_shot(
        doc, project_id, "shot-01",
        execution_mode="image", target_duration_sec=8.5, approval_status="approved",
    )
    assert shot["execution_mode"] == "image"
    assert shot["target_duration_sec"] == 8.5
    assert shot["approval_status"] == "approved"

    # approved + image 可派發
    dispatchable = get_dispatchable_shots(encode_canvas_document(doc), project_id)
    assert [s["shot_id"] for s in dispatchable] == ["shot-01"]


def test_skip_shot_not_dispatchable():
    """execution_mode='skip' 的鏡頭即使 approved 也不列入可派發清單。"""
    register_local_video_strategy("wan2.1-local")
    doc = _empty_canvas()
    project_id = 42
    doc = _seed_confirmed_assets(doc, project_id)

    doc, shot = _make_shot(
        doc, project_id, "shot-01",
        execution_mode="skip", target_duration_sec=5.0, approval_status="approved",
    )
    assert shot["execution_mode"] == "skip"
    assert len(get_dispatchable_shots(encode_canvas_document(doc), project_id)) == 0


def test_mixed_shots_only_approved_non_skip_dispatched():
    """多鏡時只有 approval_status='approved' 且 execution_mode!='skip' 被派發。"""
    register_local_video_strategy("wan2.1-local")
    doc = _empty_canvas()
    project_id = 42
    doc = _seed_confirmed_assets(doc, project_id)

    doc, _ = _make_shot(doc, project_id, "shot-01", execution_mode="video", approval_status="approved")  # dispatchable
    doc, _ = _make_shot(doc, project_id, "shot-02", execution_mode="skip", approval_status="approved")  # skip
    doc, _ = _make_shot(doc, project_id, "shot-03", execution_mode="video", approval_status="draft")  # not approved
    doc, _ = _make_shot(doc, project_id, "shot-04", execution_mode="video", approval_status="retake_requested")  # not approved

    dispatchable = get_dispatchable_shots(encode_canvas_document(doc), project_id)
    assert [s["shot_id"] for s in dispatchable] == ["shot-01"]


def test_update_shot_director_fields_partial():
    """update_shot_director_fields 部分更新：未傳入欄位不動。"""
    register_local_video_strategy("wan2.1-local")
    doc = _empty_canvas()
    project_id = 42
    doc = _seed_confirmed_assets(doc, project_id)

    doc, _ = _make_shot(doc, project_id, "shot-01", execution_mode="video", target_duration_sec=5.0, approval_status="draft")

    # 只改 approval_status
    doc, shot = update_shot_director_fields(
        doc, project_id=project_id, shot_id="shot-01", approval_status="approved",
    )
    assert shot["execution_mode"] == "video"   # 不動
    assert shot["target_duration_sec"] == 5.0  # 不動
    assert shot["approval_status"] == "approved"

    # 再改 execution_mode + duration
    doc, shot = update_shot_director_fields(
        doc, project_id=project_id, shot_id="shot-01", execution_mode="skip", target_duration_sec=2.0,
    )
    assert shot["execution_mode"] == "skip"
    assert shot["target_duration_sec"] == 2.0
    assert shot["approval_status"] == "approved"  # 不動


def test_invalid_execution_mode_rejected():
    register_local_video_strategy("wan2.1-local")
    doc = _empty_canvas()
    project_id = 42
    doc = _seed_confirmed_assets(doc, project_id)
    with pytest.raises(ProductionPipelineError, match="INVALID_EXECUTION_MODE"):
        create_storyboard_shot(
            doc, project_id=project_id, shot_id="s", order=1, title="t", prompt="p",
            asset_ids=["char-hero"], execution_mode="invalid_mode",
        )


def test_target_duration_out_of_range_rejected():
    register_local_video_strategy("wan2.1-local")
    doc = _empty_canvas()
    project_id = 42
    doc = _seed_confirmed_assets(doc, project_id)
    with pytest.raises(ProductionPipelineError, match="INVALID_TARGET_DURATION"):
        create_storyboard_shot(
            doc, project_id=project_id, shot_id="s", order=1, title="t", prompt="p",
            asset_ids=["char-hero"], target_duration_sec=1.0,  # < 2.0
        )
    with pytest.raises(ProductionPipelineError, match="INVALID_TARGET_DURATION"):
        create_storyboard_shot(
            doc, project_id=project_id, shot_id="s2", order=2, title="t", prompt="p",
            asset_ids=["char-hero"], target_duration_sec=20.0,  # > 15.0
        )


def test_invalid_approval_status_rejected():
    register_local_video_strategy("wan2.1-local")
    doc = _empty_canvas()
    project_id = 42
    doc = _seed_confirmed_assets(doc, project_id)
    with pytest.raises(ProductionPipelineError, match="INVALID_APPROVAL_STATUS"):
        create_storyboard_shot(
            doc, project_id=project_id, shot_id="s", order=1, title="t", prompt="p",
            asset_ids=["char-hero"], approval_status="unknown_status",
        )


def test_legacy_shot_without_new_fields_is_backward_compatible():
    """舊資料缺三個新欄位：execution_mode 預設 'video'、target_duration_sec 5.0、approval_status 'draft'。"""
    register_local_video_strategy("wan2.1-local")
    doc = _empty_canvas()
    project_id = 42
    doc = _seed_confirmed_assets(doc, project_id)

    # 手動構建缺新欄位的舊鏡头（模擬既有舊資料）
    doc = decode_canvas_document(encode_canvas_document(doc))
    doc["production"]["shots"]["legacy-shot"] = {
        "shot_id": "legacy-shot", "project_id": project_id, "order": 1,
        "title": "舊鏡头", "prompt": "舊資料", "duration": 5, "camera": "medium_shot",
        "asset_ids": ["char-hero"], "asset_revisions": {"char-hero": 1},
        "revision": 1, "stale": False, "stale_reason": "",
        "previs": None, "video": None,
        # 故意不寫 execution_mode / target_duration_sec / approval_status
        "updated_at": 1.0,
    }
    encoded = encode_canvas_document(doc)
    dispatched = get_dispatchable_shots(encoded, project_id)
    # approval_status 缺失 -> draft -> 不派發
    assert [s["shot_id"] for s in dispatched] == []

