"""G3-S2: first_frame binding in production_pipeline (mark_video_pending / record_video_output / set_first_frame / approve_first_frame)."""
from __future__ import annotations

import pytest

from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    approve_first_frame,
    first_frame_is_approved,
    mark_video_pending,
    record_video_output,
    set_first_frame,
)
from tests.uni07_support import build_document


SHOT = "shot-01"
PROJECT_ID = 42


def _set_first_frame(shot, sha: str, **overrides):
    ff = {"sha256": sha, "stale": False}
    ff.update(overrides)
    shot["first_frame"] = ff
    return ff


def test_mark_video_pending_requires_expected_first_frame_sha_when_first_frame_exists(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    _set_first_frame(shot, "a" * 64)
    with pytest.raises(ProductionPipelineError) as exc:
        mark_video_pending(
            doc,
            project_id=PROJECT_ID,
            shot_id=SHOT,
            task_id="task-1",
            expected_previs_sha256=shot["previs"]["sha256"],
            expected_storyboard_revision=int(shot["revision"]),
        )
    assert exc.value.code == "FIRST_FRAME_REQUIRED"


def test_mark_video_pending_rejects_first_frame_sha_mismatch(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    _set_first_frame(shot, "a" * 64)
    with pytest.raises(ProductionPipelineError) as exc:
        mark_video_pending(
            doc,
            project_id=PROJECT_ID,
            shot_id=SHOT,
            task_id="task-1",
            expected_previs_sha256=shot["previs"]["sha256"],
            expected_storyboard_revision=int(shot["revision"]),
            expected_first_frame_sha256="b" * 64,
        )
    assert exc.value.code == "STALE_FIRST_FRAME"


def test_mark_video_pending_rejects_stale_first_frame(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    _set_first_frame(shot, "a" * 64, stale=True)
    with pytest.raises(ProductionPipelineError) as exc:
        mark_video_pending(
            doc,
            project_id=PROJECT_ID,
            shot_id=SHOT,
            task_id="task-1",
            expected_previs_sha256=shot["previs"]["sha256"],
            expected_storyboard_revision=int(shot["revision"]),
            expected_first_frame_sha256="a" * 64,
        )
    assert exc.value.code == "STALE_FIRST_FRAME"


def test_mark_video_pending_accepts_matching_first_frame_and_records_binding(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    sha = "a" * 64
    _set_first_frame(shot, sha)
    doc, record = mark_video_pending(
        doc,
        project_id=PROJECT_ID,
        shot_id=SHOT,
        task_id="task-1",
        expected_previs_sha256=shot["previs"]["sha256"],
        expected_storyboard_revision=int(shot["revision"]),
        expected_first_frame_sha256=sha,
    )
    task = doc["production"]["shots"][SHOT]["video_task"]
    assert task["first_frame_sha256"] == sha


def test_record_video_output_rejects_when_first_frame_sha_changes(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    sha = "a" * 64
    _set_first_frame(shot, sha)
    doc, task_rec = mark_video_pending(
        doc,
        project_id=PROJECT_ID,
        shot_id=SHOT,
        task_id="task-1",
        expected_previs_sha256=shot["previs"]["sha256"],
        expected_storyboard_revision=int(shot["revision"]),
        expected_first_frame_sha256=sha,
    )
    # Tamper the first_frame sha after the task was bound.
    shot = doc["production"]["shots"][SHOT]
    shot["first_frame"]["sha256"] = "b" * 64
    with pytest.raises(ProductionPipelineError) as exc:
        record_video_output(
            doc,
            project_id=PROJECT_ID,
            shot_id=SHOT,
            task_id="task-1",
            output_url="/static/out.mp4",
            model_id="m",
        )
    assert exc.value.code == "STALE_FIRST_FRAME"


def test_set_first_frame_resets_approval_on_new_sha(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    old_sha = "a" * 64
    new_sha = "b" * 64
    _set_first_frame(shot, old_sha, approval_state="approved", approved_sha256=old_sha)
    doc, ff = set_first_frame(
        doc,
        project_id=PROJECT_ID,
        shot_id=SHOT,
        first_frame={"sha256": new_sha, "stale": False},
    )
    shot = doc["production"]["shots"][SHOT]
    assert shot["first_frame"]["sha256"] == new_sha
    assert shot["first_frame"]["approval_state"] == "pending"
    assert shot["first_frame"]["approved_sha256"] is None


def test_set_first_frame_same_sha_keeps_approval(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    sha = "a" * 64
    _set_first_frame(shot, sha, approval_state="approved", approved_sha256=sha)
    doc, ff = set_first_frame(
        doc,
        project_id=PROJECT_ID,
        shot_id=SHOT,
        first_frame={"sha256": sha, "stale": False},
    )
    shot = doc["production"]["shots"][SHOT]
    assert shot["first_frame"]["approval_state"] == "approved"
    assert shot["first_frame"]["approved_sha256"] == sha


def test_approve_first_frame_sets_approved_fields(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    sha = "a" * 64
    _set_first_frame(shot, sha)
    doc, ff = approve_first_frame(
        doc,
        project_id=PROJECT_ID,
        shot_id=SHOT,
        decision="approved",
        expected_first_frame_sha256=sha,
        approver="alice",
    )
    shot = doc["production"]["shots"][SHOT]
    ff = shot["first_frame"]
    assert ff["approval_state"] == "approved"
    assert ff["approved_sha256"] == sha
    assert ff["approver"] == "alice"
    assert first_frame_is_approved(shot) is True


def test_approve_first_frame_rejects_sha_mismatch(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    sha = "a" * 64
    _set_first_frame(shot, sha)
    with pytest.raises(ProductionPipelineError) as exc:
        approve_first_frame(
            doc,
            project_id=PROJECT_ID,
            shot_id=SHOT,
            decision="approved",
            expected_first_frame_sha256="b" * 64,
            approver="alice",
        )
    assert exc.value.code == "STALE_FIRST_FRAME"


def test_approve_first_frame_is_idempotent(tmp_path):
    doc = build_document(tmp_path)
    shot = doc["production"]["shots"][SHOT]
    sha = "a" * 64
    _set_first_frame(shot, sha)
    doc, ff1 = approve_first_frame(
        doc,
        project_id=PROJECT_ID,
        shot_id=SHOT,
        decision="approved",
        expected_first_frame_sha256=sha,
        approver="alice",
    )
    before = ff1["approved_at"]
    doc, ff2 = approve_first_frame(
        doc,
        project_id=PROJECT_ID,
        shot_id=SHOT,
        decision="approved",
        expected_first_frame_sha256=sha,
        approver="bob",
    )
    assert ff2["approved_at"] == before
    assert ff2["approver"] == "alice"
