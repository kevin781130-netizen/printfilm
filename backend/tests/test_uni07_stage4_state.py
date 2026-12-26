"""UNI-07 S1：Production State Layer（pending/generating/completed/qc_failed/failed/cancelled/stale）純狀態測試。"""
from __future__ import annotations

import pytest

from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    mark_video_failed,
    mark_video_generating,
    mark_video_pending,
    record_video_output,
    regenerate_shot,
    render_previs_3d,
    resume_production,
    upsert_asset,
)
from tests.uni07_support import PROJECT_ID, build_document, make_corrupt_mp4, make_mp4, shot_binding

SHOT = "shot-01"


def _pending(doc, task_id="task-1"):
    sha, rev = shot_binding(doc, SHOT)
    return mark_video_pending(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id=task_id,
                              expected_previs_sha256=sha, expected_storyboard_revision=rev)[0]


def _record(doc, path, task_id="task-1", **kw):
    sha, rev = shot_binding(doc, SHOT)
    return record_video_output(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id=task_id,
                               output_url=f"/static/{path.name}", model_id="wan2.1-local", media_path=path,
                               expected_previs_sha256=kw.pop("sha", sha), expected_storyboard_revision=kw.pop("rev", rev),
                               strict=True, trusted_roots=(path.parent,), **kw)


def test_no_previs_means_no_video_dispatch(tmp_path):
    doc = build_document(tmp_path)
    doc, _ = regenerate_shot(doc, project_id=PROJECT_ID, shot_id=SHOT)  # Previs 被清除
    with pytest.raises(ProductionPipelineError) as exc:
        mark_video_pending(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id="task-1",
                           expected_previs_sha256="x", expected_storyboard_revision=2)
    assert exc.value.code == "PREVIS_REQUIRED"


def test_pending_is_idempotent_and_single_active_task_per_shot(tmp_path):
    doc = build_document(tmp_path)
    doc = _pending(doc, "task-1")
    again = _pending(doc, "task-1")  # 相同 task_id 重複登記：冪等
    assert again["production"]["shots"][SHOT]["video_task"]["status"] == "pending"
    with pytest.raises(ProductionPipelineError) as exc:  # 重複派發不同任務：互斥
        _pending(doc, "task-2")
    assert exc.value.code == "SHOT_TASK_IN_FLIGHT"


def test_dispatch_rejects_outdated_previs_or_storyboard_revision(tmp_path):
    doc = build_document(tmp_path)
    sha, rev = shot_binding(doc, SHOT)
    with pytest.raises(ProductionPipelineError) as e1:
        mark_video_pending(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id="t", expected_previs_sha256="0" * 64,
                           expected_storyboard_revision=rev)
    with pytest.raises(ProductionPipelineError) as e2:
        mark_video_pending(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id="t", expected_previs_sha256=sha,
                           expected_storyboard_revision=rev + 1)
    assert e1.value.code == e2.value.code == "STALE_VIDEO_TASK"


def test_state_machine_generating_failed_cancelled_and_no_downgrade(tmp_path):
    doc = _pending(build_document(tmp_path))
    doc, rec = mark_video_generating(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id="task-1")
    assert rec["status"] == "generating"
    doc, rec = mark_video_failed(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id="task-1",
                                 error_type="Boom", error_message="x", status="cancelled")
    assert rec["status"] == "cancelled" and rec["finished_at"]
    # 終態重複送達冪等，且不被降級／改寫
    _, rec2 = mark_video_failed(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id="task-1",
                                error_type="Other", error_message="y", status="failed")
    assert rec2["status"] == "cancelled"
    with pytest.raises(ProductionPipelineError) as exc:
        mark_video_failed(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id="task-1", error_type="e",
                          error_message="m", status="completed")
    assert exc.value.code == "INVALID_VIDEO_TASK_STATUS"
    # 失敗後可重新登記新任務
    assert _pending(doc, "task-2")["production"]["shots"][SHOT]["video_task"]["task_id"] == "task-2"


def test_strict_record_passes_and_is_idempotent(tmp_path):
    doc = _pending(build_document(tmp_path))
    video = make_mp4(tmp_path / "out.mp4")
    doc, rec = _record(doc, video)
    shot = doc["production"]["shots"][SHOT]
    assert rec["qc_status"] == "PASS" and shot["video_task"]["status"] == "completed"
    assert shot["video_task"]["artifact_sha256"] == rec["probe"]["sha256"]
    again, rec2 = _record(doc, video)  # 同 task_id 重送：冪等，不產生歷史
    assert rec2["completed_at"] == rec["completed_at"]
    assert not again["production"]["shots"][SHOT].get("video_history")


def test_strict_fail_closed_on_missing_binding(tmp_path):
    doc = _pending(build_document(tmp_path))
    sha, rev = shot_binding(doc, SHOT)
    video = make_mp4(tmp_path / "out.mp4")
    base = dict(project_id=PROJECT_ID, shot_id=SHOT, task_id="task-1", output_url="/static/out.mp4",
                model_id="m", strict=True)
    for kw in (
        dict(media_path=video, expected_previs_sha256=None, expected_storyboard_revision=rev),
        dict(media_path=video, expected_previs_sha256=sha, expected_storyboard_revision=None),
        dict(media_path=None, expected_previs_sha256=sha, expected_storyboard_revision=rev),
    ):
        with pytest.raises(ProductionPipelineError) as exc:
            record_video_output(doc, **base, **kw)
        assert exc.value.code == "INCOMPLETE_BINDING"
    assert not doc["production"]["shots"][SHOT].get("video")


def test_qc_failure_writes_no_video_and_unregistered_task_rejected(tmp_path):
    doc = _pending(build_document(tmp_path))
    bad = make_corrupt_mp4(tmp_path / "bad.mp4")
    with pytest.raises(ProductionPipelineError) as exc:
        _record(doc, bad)
    assert exc.value.code == "VIDEO_QC_FAILED" and exc.value.details["qc_report"]["passed"] is False
    assert not doc["production"]["shots"][SHOT].get("video")
    with pytest.raises(ProductionPipelineError) as exc2:  # 未登記的任務輸出一律拒收
        _record(doc, make_mp4(tmp_path / "ok.mp4"), task_id="task-unknown")
    assert exc2.value.code == "STALE_VIDEO_TASK"


def test_previs_change_marks_active_task_stale_and_rejects_late_output(tmp_path):
    doc = _pending(build_document(tmp_path))
    old_sha, old_rev = shot_binding(doc, SHOT)
    video = make_mp4(tmp_path / "late.mp4")
    doc, _ = render_previs_3d(doc, project_id=PROJECT_ID, shot_id=SHOT, scene_spec={"camera": {"yaw": 70.0}, "background": "#223344"},
                              output_dir=tmp_path / "previs")
    assert doc["production"]["shots"][SHOT]["video_task"]["status"] == "stale"
    with pytest.raises(ProductionPipelineError) as exc:  # 以舊 SHA 回寫：拒收
        _record(doc, video, sha=old_sha, rev=old_rev)
    assert exc.value.code == "STALE_VIDEO_OUTPUT"
    with pytest.raises(ProductionPipelineError) as exc2:  # 以新 SHA 回寫但任務已 stale：仍拒收
        _record(doc, video)
    assert exc2.value.code == "STALE_VIDEO_TASK"


def test_storyboard_revision_change_rejects_old_task_output(tmp_path):
    doc = _pending(build_document(tmp_path))
    old_sha, old_rev = shot_binding(doc, SHOT)
    video = make_mp4(tmp_path / "late.mp4")
    doc, _ = regenerate_shot(doc, project_id=PROJECT_ID, shot_id=SHOT)
    doc, _ = render_previs_3d(doc, project_id=PROJECT_ID, shot_id=SHOT, output_dir=tmp_path / "previs")
    with pytest.raises(ProductionPipelineError) as exc:
        _record(doc, video, sha=old_sha, rev=old_rev)
    assert exc.value.code == "STALE_VIDEO_OUTPUT"


def test_late_old_task_cannot_overwrite_new_completed_video(tmp_path):
    doc = _pending(build_document(tmp_path), "task-1")
    doc, _ = mark_video_failed(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id="task-1", error_type="x",
                               error_message="x", status="failed")
    doc = _pending(doc, "task-2")
    doc, new = _record(doc, make_mp4(tmp_path / "new.mp4", "green"), task_id="task-2")
    with pytest.raises(ProductionPipelineError):  # 舊任務晚到：不得覆蓋
        _record(doc, make_mp4(tmp_path / "old.mp4", "red"), task_id="task-1")
    assert doc["production"]["shots"][SHOT]["video"]["task_id"] == "task-2"
    assert doc["production"]["shots"][SHOT]["video"]["completed_at"] == new["completed_at"]


def test_resume_reports_in_flight_qc_failed_and_failed_shots(tmp_path):
    doc = build_document(tmp_path, shots=("shot-01", "shot-02", "shot-03"))
    for sid, status in (("shot-02", "qc_failed"), ("shot-03", "failed")):
        sha, rev = shot_binding(doc, sid)
        doc, _ = mark_video_pending(doc, project_id=PROJECT_ID, shot_id=sid, task_id=f"t-{sid}",
                                    expected_previs_sha256=sha, expected_storyboard_revision=rev)
        doc, _ = mark_video_failed(doc, project_id=PROJECT_ID, shot_id=sid, task_id=f"t-{sid}", error_type="e",
                                   error_message="m", status=status)
    sha, rev = shot_binding(doc, "shot-01")
    doc, _ = mark_video_pending(doc, project_id=PROJECT_ID, shot_id="shot-01", task_id="t-1",
                                expected_previs_sha256=sha, expected_storyboard_revision=rev)
    report = resume_production(doc)
    assert report["in_flight_shots"] == ["shot-01"]
    assert report["qc_failed_shots"] == ["shot-02"] and report["failed_shots"] == ["shot-03"]
    assert report["completed_shots"] == [] and report["complete"] is False


def test_asset_update_marks_active_task_stale(tmp_path):
    doc = _pending(build_document(tmp_path))
    doc, _, affected = upsert_asset(doc, project_id=PROJECT_ID, asset_id="char-hero", kind="character", name="林岚",
                                    media_url="http://127.0.0.1:8000/static/hero_v2.png")
    assert affected == [SHOT]
    assert doc["production"]["shots"][SHOT]["video_task"]["status"] == "stale"


def test_invalid_task_id_rejected(tmp_path):
    doc = build_document(tmp_path)
    sha, rev = shot_binding(doc, SHOT)
    for tid in ("", "  ", "x" * 129, None):
        with pytest.raises(ProductionPipelineError) as exc:
            mark_video_pending(doc, project_id=PROJECT_ID, shot_id=SHOT, task_id=tid,
                               expected_previs_sha256=sha, expected_storyboard_revision=rev)
        assert exc.value.code == "INVALID_TASK_ID"
