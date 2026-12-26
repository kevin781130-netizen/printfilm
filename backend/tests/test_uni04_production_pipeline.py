"""Tests for UNI-04 four-stage short-drama production pipeline."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.printfilm_studio.canvas.codec import decode_canvas_document, encode_canvas_document
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    confirm_asset,
    create_storyboard_shot,
    prepare_video_generation,
    record_video_output,
    regenerate_shot,
    render_previs_3d,
    resume_production,
    upsert_asset,
)
from app.services.media_models import register_local_video_strategy


def _empty_canvas() -> dict:
    return {"version": 1, "toonflowCanvas": True, "nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1}}


def test_full_four_stage_pipeline_reopen_invalidation_and_single_shot_regen(tmp_path, monkeypatch):
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    register_local_video_strategy("wan2.1-local")

    doc = _empty_canvas()
    project_id = 42

    # Stage 1: Create character & scene assets
    doc, hero, _ = upsert_asset(
        doc, project_id=project_id, asset_id="char-hero", kind="character",
        name="林岚", media_url="http://127.0.0.1:8000/static/hero_v1.png",
    )
    doc, alley, _ = upsert_asset(
        doc, project_id=project_id, asset_id="scene-alley", kind="scene",
        name="雨夜窄巷", media_url="http://127.0.0.1:8000/static/alley_v1.png",
    )
    assert hero["revision"] == 1 and hero["status"] == "draft"

    # Unconfirmed assets cannot enter storyboard
    with pytest.raises(ProductionPipelineError, match="ASSET_NOT_CONFIRMED"):
        create_storyboard_shot(
            doc, project_id=project_id, shot_id="shot-01", order=1,
            title="镜头1", prompt="林岚走进雨夜窄巷", asset_ids=["char-hero", "scene-alley"],
        )

    doc, _ = confirm_asset(doc, project_id=project_id, asset_id="char-hero")
    doc, _ = confirm_asset(doc, project_id=project_id, asset_id="scene-alley")

    # Stage 2: Storyboard (2 shots)
    doc, shot1 = create_storyboard_shot(
        doc, project_id=project_id, shot_id="shot-01", order=1,
        title="镜头1", prompt="林岚走进雨夜窄巷", asset_ids=["char-hero", "scene-alley"], duration=5,
    )
    doc, shot2 = create_storyboard_shot(
        doc, project_id=project_id, shot_id="shot-02", order=2,
        title="镜头2", prompt="林岚回头望向霓虹", asset_ids=["char-hero"], duration=5,
    )
    assert shot1["asset_revisions"] == {"char-hero": 1, "scene-alley": 1}
    assert shot2["asset_revisions"] == {"char-hero": 1}

    # Stage 3: 3D Previs produces real non-empty PNG artifacts bound to director3d nodes
    doc, previs1 = render_previs_3d(doc, project_id=project_id, shot_id="shot-01", output_dir=tmp_path)
    doc, previs2 = render_previs_3d(doc, project_id=project_id, shot_id="shot-02", output_dir=tmp_path)
    assert Path(previs1["artifact_path"]).is_file()
    assert previs1["size_bytes"] > 500
    assert any(n["id"] == "director3d:shot-01" and n["type"] == "director3d" for n in doc["nodes"])

    # Stage 4: Capability-aware video preparation rejects unsupported reference_videos / audio on LocalVideoStrategy
    with pytest.raises(ProductionPipelineError, match="UNSUPPORTED_REFERENCE_VIDEO"):
        prepare_video_generation(
            doc, trusted_roots=[tmp_path], project_id=project_id, shot_id="shot-01", model_id="wan2.1-local",
            reference_videos=["http://127.0.0.1:8000/static/ref.mp4"],
        )
    with pytest.raises(ProductionPipelineError, match="UNSUPPORTED_AUDIO"):
        prepare_video_generation(
            doc, trusted_roots=[tmp_path], project_id=project_id, shot_id="shot-01", model_id="wan2.1-local",
            generate_audio=True,
        )

    plan1 = prepare_video_generation(doc, trusted_roots=[tmp_path], project_id=project_id, shot_id="shot-01", model_id="wan2.1-local")
    assert plan1["project_id"] == project_id
    assert plan1["shot_id"] == "shot-01"
    assert plan1["previs_sha256"] == previs1["sha256"]
    assert plan1["asset_revisions"] == {"char-hero": 1, "scene-alley": 1}

    doc, _ = record_video_output(
        doc, trusted_roots=[tmp_path], project_id=project_id, shot_id="shot-01", task_id="local-video:job-1",
        output_url="http://127.0.0.1:8000/static/shot1.mp4", model_id="wan2.1-local",
    )

    # Simulate persist -> reopen -> resume: shot-01 complete, shot-02 still needs video
    persisted = json.dumps(encode_canvas_document(doc))
    reopened = decode_canvas_document(json.loads(persisted))
    status = resume_production(reopened)
    assert status["completed_shots"] == ["shot-01"]
    assert status["needs_video"] == ["shot-02"]
    assert status["complete"] is False

    # Complete shot-02
    reopened, _ = record_video_output(
        reopened, project_id=project_id, shot_id="shot-02", task_id="local-video:job-2",
        output_url="http://127.0.0.1:8000/static/shot2.mp4", model_id="wan2.1-local",
    )
    assert resume_production(reopened)["complete"] is True

    # Upstream asset change invalidates only dependent shots
    reopened, alley_v2, affected = upsert_asset(
        reopened, project_id=project_id, asset_id="scene-alley", kind="scene",
        name="雨夜窄巷 v2", media_url="http://127.0.0.1:8000/static/alley_v2.png",
    )
    assert alley_v2["revision"] == 2
    assert affected == ["shot-01"]
    after_change = resume_production(reopened)
    assert after_change["stale_shots"] == ["shot-01"]
    assert after_change["completed_shots"] == ["shot-02"]

    # Single-shot regeneration preserves shot-02 and original shot-01 video history
    reopened, _ = confirm_asset(reopened, project_id=project_id, asset_id="scene-alley")
    reopened, regen = regenerate_shot(reopened, project_id=project_id, shot_id="shot-01")
    assert regen["asset_revisions"]["scene-alley"] == 2
    assert len(regen["video_history"]) == 1
    assert regen["video_history"][0]["output_url"] == "http://127.0.0.1:8000/static/shot1.mp4"
    assert resume_production(reopened)["completed_shots"] == ["shot-02"]
    assert resume_production(reopened)["needs_previs"] == ["shot-01"]
