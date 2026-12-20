"""UNI-04 Previs 強化回歸：路徑越界防護（P1-B）與 Previs 變更使影片失效（P2-A）。"""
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
    render_previs_3d,
    resume_production,
    upsert_asset,
    validate_shot_id,
)
from app.services.media_models import register_local_video_strategy

PROJECT_ID = 7


def _empty_canvas() -> dict:
    return {"version": 1, "toonflowCanvas": True, "nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1}}


def _doc_with_confirmed_asset() -> dict:
    doc, _, _ = upsert_asset(
        _empty_canvas(), project_id=PROJECT_ID, asset_id="char-a", kind="character",
        name="A", media_url="http://127.0.0.1:8000/static/a.png",
    )
    doc, _ = confirm_asset(doc, project_id=PROJECT_ID, asset_id="char-a")
    return doc


def _doc_with_shot(shot_id: str = "shot-1") -> dict:
    doc, _ = create_storyboard_shot(
        _doc_with_confirmed_asset(), project_id=PROJECT_ID, shot_id=shot_id, order=1,
        title="t", prompt="p", asset_ids=["char-a"],
    )
    return doc


@pytest.fixture
def local_video_model(monkeypatch):
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    register_local_video_strategy("wan2.1-local")
    return "wan2.1-local"


# ---------------- P1-B：路徑越界 ----------------

@pytest.mark.parametrize(
    "bad_id",
    [
        "../escape",
        "x/../../escaped",
        "..",
        ".",
        "a/b",
        "a\\b",
        "..\\..\\evil",
        "/etc/passwd",
        "C:\\Windows\\evil",
        "C:evil",
        "shot.png",
        "-leading-dash",
        " ",
        "",
        "a" * 65,
        "shot\x00x",
    ],
)
def test_unsafe_shot_ids_are_rejected_at_storyboard_and_previs(bad_id, tmp_path):
    with pytest.raises(ProductionPipelineError, match="INVALID_SHOT_ID"):
        validate_shot_id(bad_id)
    with pytest.raises(ProductionPipelineError, match="INVALID_SHOT_ID"):
        create_storyboard_shot(
            _doc_with_confirmed_asset(), project_id=PROJECT_ID, shot_id=bad_id, order=1,
            title="t", prompt="p", asset_ids=["char-a"],
        )
    # 即使舊文件（直接寫入 production.shots）已含惡意 ID，渲染階段仍須拒絕且不寫任何檔案。
    doc = _doc_with_shot()
    doc["production"]["shots"][bad_id] = dict(doc["production"]["shots"]["shot-1"], shot_id=bad_id)
    out = tmp_path / "project"
    out.mkdir()
    with pytest.raises(ProductionPipelineError, match="INVALID_SHOT_ID"):
        render_previs_3d(doc, project_id=PROJECT_ID, shot_id=bad_id, output_dir=out)
    assert list(tmp_path.rglob("*.png")) == []


def test_previs_never_writes_outside_authorized_directory(tmp_path):
    out = tmp_path / "authorized"
    out.mkdir()
    doc = _doc_with_shot("shot-1")
    doc, previs = render_previs_3d(doc, project_id=PROJECT_ID, shot_id="shot-1", output_dir=out)
    written = Path(previs["artifact_path"]).resolve()
    assert written.parent == out.resolve()
    assert written.is_file()
    # 授權目錄外不得出現任何檔案
    outside = [p for p in tmp_path.rglob("*.png") if out.resolve() not in p.resolve().parents]
    assert outside == []


def test_symlinked_output_dir_escape_is_blocked(tmp_path):
    """output_dir 本身經 resolve 後才作為邊界；檔名永遠只是單一路徑片段。"""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, True)
    except OSError:
        pytest.skip("symlink not supported on this platform")
    doc = _doc_with_shot("shot-1")
    doc, previs = render_previs_3d(doc, project_id=PROJECT_ID, shot_id="shot-1", output_dir=link)
    assert Path(previs["artifact_path"]).parent == real.resolve()


# ---------------- P2-A：Previs 變更使舊影片失效 ----------------

def test_changed_previs_marks_video_stale_and_resume_requests_regeneration(tmp_path, local_video_model):
    doc = _doc_with_shot("shot-1")
    doc, previs_v1 = render_previs_3d(doc, project_id=PROJECT_ID, shot_id="shot-1", output_dir=tmp_path)
    doc, video_v1 = record_video_output(
        doc, trusted_roots=[tmp_path], project_id=PROJECT_ID, shot_id="shot-1", task_id="t1",
        output_url="http://127.0.0.1:8000/static/v1.mp4", model_id=local_video_model,
        expected_previs_sha256=previs_v1["sha256"],
    )
    assert resume_production(doc)["complete"] is True

    # 修改 scene_spec 後重新渲染 Previs
    new_spec = {"camera": {"yaw": 80.0, "pitch": 5.0, "distance": 5.0, "fov": 70.0}, "background": "#223344"}
    doc, previs_v2 = render_previs_3d(
        doc, project_id=PROJECT_ID, shot_id="shot-1", scene_spec=new_spec, output_dir=tmp_path
    )
    assert previs_v2["sha256"] != previs_v1["sha256"]

    shot = doc["production"]["shots"]["shot-1"]
    assert shot["video"]["stale"] is True
    assert previs_v1["sha256"][:12] in shot["video"]["stale_reason"]
    # 舊影片紀錄與舊 Previs 檔案均保留，不覆寫、不破壞
    assert shot["video"]["output_url"] == video_v1["output_url"]
    assert [h["sha256"] for h in shot["previs_history"]] == [previs_v1["sha256"]]
    assert Path(previs_v1["artifact_path"]).is_file()
    assert Path(previs_v1["artifact_path"]) != Path(previs_v2["artifact_path"])

    status = resume_production(doc)
    assert status["complete"] is False
    assert status["qc_complete"] is False
    assert status["completed_shots"] == []
    assert status["needs_video"] == ["shot-1"]

    # 重新生成：新影片綁定新 Previs，舊影片進入 video_history
    doc, video_v2 = record_video_output(
        doc, trusted_roots=[tmp_path], project_id=PROJECT_ID, shot_id="shot-1", task_id="t2",
        output_url="http://127.0.0.1:8000/static/v2.mp4", model_id=local_video_model,
        expected_previs_sha256=previs_v2["sha256"],
    )
    assert video_v2["previs_sha256"] == previs_v2["sha256"]
    shot = doc["production"]["shots"]["shot-1"]
    assert [h["output_url"] for h in shot["video_history"]] == ["http://127.0.0.1:8000/static/v1.mp4"]
    assert resume_production(doc)["complete"] is True


def test_identical_previs_rerender_keeps_video_valid(tmp_path, local_video_model):
    doc = _doc_with_shot("shot-1")
    doc, _ = render_previs_3d(doc, project_id=PROJECT_ID, shot_id="shot-1", output_dir=tmp_path)
    doc, _ = record_video_output(
        doc, trusted_roots=[tmp_path], project_id=PROJECT_ID, shot_id="shot-1", task_id="t1",
        output_url="http://127.0.0.1:8000/static/v1.mp4", model_id=local_video_model,
    )
    # 預演畫面逐位元相同（含相同 shot_id 標籤）→ SHA256 不變，影片仍有效
    doc, _ = render_previs_3d(doc, project_id=PROJECT_ID, shot_id="shot-1", output_dir=tmp_path)
    assert resume_production(doc)["complete"] is True


def test_resume_detects_hash_mismatch_even_without_stale_flag(tmp_path, local_video_model):
    """防禦縱深：舊文件或手動竄改使 stale 旗標缺失時，仍以 SHA256 / 分鏡修訂比對判定影片失效。"""
    doc = _doc_with_shot("shot-1")
    doc, _ = render_previs_3d(doc, project_id=PROJECT_ID, shot_id="shot-1", output_dir=tmp_path)
    doc, _ = record_video_output(
        doc, trusted_roots=[tmp_path], project_id=PROJECT_ID, shot_id="shot-1", task_id="t1",
        output_url="http://127.0.0.1:8000/static/v1.mp4", model_id=local_video_model,
    )
    tampered = json.loads(json.dumps(doc))
    tampered["production"]["shots"]["shot-1"]["video"]["previs_sha256"] = "0" * 64
    assert resume_production(tampered)["needs_video"] == ["shot-1"]
    assert resume_production(tampered)["complete"] is False

    tampered = json.loads(json.dumps(doc))
    tampered["production"]["shots"]["shot-1"]["video"]["storyboard_revision"] = 99
    assert resume_production(tampered)["needs_video"] == ["shot-1"]


def test_late_video_from_outdated_previs_cannot_overwrite_new_version(tmp_path, local_video_model):
    doc = _doc_with_shot("shot-1")
    doc, previs_v1 = render_previs_3d(doc, project_id=PROJECT_ID, shot_id="shot-1", output_dir=tmp_path)
    plan_v1 = prepare_video_generation(doc, trusted_roots=[tmp_path], project_id=PROJECT_ID, shot_id="shot-1", model_id=local_video_model)
    doc, previs_v2 = render_previs_3d(
        doc, project_id=PROJECT_ID, shot_id="shot-1",
        scene_spec={"background": "#552211"}, output_dir=tmp_path,
    )
    # 以舊 previs 為基礎的任務晚到，必須被拒絕
    with pytest.raises(ProductionPipelineError, match="STALE_VIDEO_OUTPUT"):
        record_video_output(
            doc, trusted_roots=[tmp_path], project_id=PROJECT_ID, shot_id="shot-1", task_id="late",
            output_url="http://127.0.0.1:8000/static/late.mp4", model_id=local_video_model,
            expected_previs_sha256=plan_v1["previs_sha256"],
        )
    with pytest.raises(ProductionPipelineError, match="STALE_VIDEO_OUTPUT"):
        record_video_output(
            doc, trusted_roots=[tmp_path], project_id=PROJECT_ID, shot_id="shot-1", task_id="late",
            output_url="http://127.0.0.1:8000/static/late.mp4", model_id=local_video_model,
            expected_storyboard_revision=0,
        )
    assert doc["production"]["shots"]["shot-1"]["video"] is None
    assert previs_v1["sha256"] != previs_v2["sha256"]


def test_reopen_resume_and_single_shot_regen_do_not_touch_other_shots(tmp_path, local_video_model):
    doc = _doc_with_shot("shot-1")
    doc, _ = create_storyboard_shot(
        doc, project_id=PROJECT_ID, shot_id="shot-2", order=2, title="t2", prompt="p2", asset_ids=["char-a"],
    )
    for sid in ("shot-1", "shot-2"):
        doc, _ = render_previs_3d(doc, project_id=PROJECT_ID, shot_id=sid, output_dir=tmp_path)
        doc, _ = record_video_output(
            doc, trusted_roots=[tmp_path], project_id=PROJECT_ID, shot_id=sid, task_id=f"t-{sid}",
            output_url=f"http://127.0.0.1:8000/static/{sid}.mp4", model_id=local_video_model,
        )
    reopened = decode_canvas_document(json.loads(json.dumps(encode_canvas_document(doc))))
    assert resume_production(reopened)["complete"] is True

    reopened, _ = render_previs_3d(
        reopened, project_id=PROJECT_ID, shot_id="shot-1",
        scene_spec={"background": "#112233"}, output_dir=tmp_path,
    )
    status = resume_production(reopened)
    assert status["needs_video"] == ["shot-1"]
    assert status["completed_shots"] == ["shot-2"]
