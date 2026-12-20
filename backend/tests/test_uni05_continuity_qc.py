"""Tests for UNI-05 character/scene continuity, media probe, and targeted retake QC."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.printfilm_studio.continuity_qc import (
    audit_project_continuity,
    configure_character_nine_slots,
    evaluate_shot_qc,
    execute_targeted_retake,
    lock_character_revision,
    probe_media_file,
)
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    confirm_asset,
    create_storyboard_shot,
    record_video_output,
    render_previs_3d,
    upsert_asset,
)


def _base_canvas() -> dict:
    return {"version": 1, "toonflowCanvas": True, "nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1}}


def _make_real_mp4(dest: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    proc = subprocess.run(
        [
            ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=blue:s=160x90:d=0.5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest),
        ],
        capture_output=True,
        timeout=20,
    )
    return proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def test_nine_slot_character_template_and_revision_locking(tmp_path):
    doc = _base_canvas()
    doc, _, _ = upsert_asset(
        doc, project_id=7, asset_id="char-lin", kind="character",
        name="林岚", media_url="http://127.0.0.1:8000/static/lin_v1.png",
    )
    doc, char = configure_character_nine_slots(
        doc,
        project_id=7,
        asset_id="char-lin",
        slots={
            "front": "http://127.0.0.1:8000/static/front.png",
            "left_profile": "http://127.0.0.1:8000/static/left.png",
            "closeup_face": "http://127.0.0.1:8000/static/face.png",
        },
    )
    assert len(char["reference_slots"]) == 3
    assert char["reference_template"]["front"].endswith("front.png")

    with pytest.raises(ProductionPipelineError, match="INVALID_SLOT_ROLE"):
        configure_character_nine_slots(doc, project_id=7, asset_id="char-lin", slots={"unknown": "http://x/a.png"})

    doc, _ = confirm_asset(doc, project_id=7, asset_id="char-lin")
    doc, locked_rev = lock_character_revision(doc, project_id=7, asset_id="char-lin")
    assert locked_rev == 1

    doc, _ = create_storyboard_shot(
        doc, project_id=7, shot_id="shot-1", order=1, title="S1", prompt="walk", asset_ids=["char-lin"]
    )
    doc, _ = create_storyboard_shot(
        doc, project_id=7, shot_id="shot-2", order=2, title="S2", prompt="turn", asset_ids=["char-lin"]
    )
    assert audit_project_continuity(doc) == []

    # Updating character without re-confirming/retaking causes stale & revision drift detection
    doc, _, _ = upsert_asset(
        doc, project_id=7, asset_id="char-lin", kind="character",
        name="林岚 v2", media_url="http://127.0.0.1:8000/static/lin_v2.png",
    )
    issues = audit_project_continuity(doc)
    codes = {i.code for i in issues}
    assert "STALE_ASSET" in codes


def test_media_probe_rejects_wrong_media_and_accepts_valid_image_and_video(tmp_path):
    # Valid PNG passes
    png = tmp_path / "valid.png"
    Image.new("RGB", (128, 72), "#224466").save(png, format="PNG")
    img_res = probe_media_file(png, expected_kind="image")
    assert img_res.valid is True
    assert img_res.width == 128 and img_res.height == 72

    # PNG disguised as .mp4 must be rejected as WRONG_MEDIA_TYPE
    fake_mp4 = tmp_path / "disguised.mp4"
    fake_mp4.write_bytes(png.read_bytes())
    wrong = probe_media_file(fake_mp4, expected_kind="video")
    assert wrong.valid is False
    assert wrong.error_code == "WRONG_MEDIA_TYPE"

    # Empty file rejected
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    assert probe_media_file(empty, expected_kind="video").error_code == "EMPTY_FILE"

    # Real FFmpeg-encoded MP4 passes full ffprobe + codec + fps + frame decode verification when ffmpeg is installed
    real_mp4 = tmp_path / "real.mp4"
    if _make_real_mp4(real_mp4):
        vid_res = probe_media_file(real_mp4, expected_kind="video")
        assert vid_res.valid is True
        assert vid_res.mime_type == "video/mp4"
        assert vid_res.width == 160 and vid_res.height == 90
        assert vid_res.codec == "h264"
        assert vid_res.frame_rate is not None and vid_res.frame_rate > 0
        assert vid_res.frame_decoded is True
        assert vid_res.qc_status == "PASS"

    # JPEG disguised with require_png_signature=True fails PNG signature verification
    jpg = tmp_path / "fake.png"
    Image.new("RGB", (32, 32), "#335577").save(jpg, format="JPEG")
    bad_sig = probe_media_file(jpg, expected_kind="image", require_png_signature=True)
    assert bad_sig.valid is False
    assert bad_sig.error_code == "INVALID_PNG_SIGNATURE"
    assert bad_sig.qc_status == "FAIL"


def test_qc_distinguishes_pass_fail_not_run_and_external_blocked(tmp_path, monkeypatch):
    """QC must explicitly distinguish PASS, FAIL, NOT_RUN, and EXTERNAL_BLOCKED — never mark NOT_RUN as PASS."""
    doc = _base_canvas()
    doc, _, _ = upsert_asset(
        doc, project_id=11, asset_id="char-q", kind="character",
        name="Q", media_url="http://127.0.0.1:8000/static/q.png",
    )
    doc, _ = confirm_asset(doc, project_id=11, asset_id="char-q")
    doc, _ = create_storyboard_shot(
        doc, project_id=11, shot_id="shot-1", order=1, title="S1", prompt="p1", asset_ids=["char-q"]
    )
    doc, _ = render_previs_3d(doc, project_id=11, shot_id="shot-1", output_dir=tmp_path)
    doc, _ = record_video_output(
        doc, project_id=11, shot_id="shot-1", task_id="t1", output_url="http://x/s1.mp4", model_id="wan2.1"
    )

    # 1) No media_path with require_media_probe=True -> NOT_RUN (passed=False)
    not_run = evaluate_shot_qc(doc, shot_id="shot-1", media_path=None, expected_kind="video", require_media_probe=True)
    assert not_run.status == "NOT_RUN"
    assert not_run.passed is False

    # 2) Valid MP4 header but ffprobe/ffmpeg unavailable -> EXTERNAL_BLOCKED (passed=False)
    mp4_stub = tmp_path / "stub.mp4"
    mp4_stub.write_bytes(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2")
    monkeypatch.setattr("app.printfilm_studio.continuity_qc.shutil.which", lambda _name: None)
    blocked = evaluate_shot_qc(doc, shot_id="shot-1", media_path=mp4_stub, expected_kind="video")
    assert blocked.status == "EXTERNAL_BLOCKED"
    assert blocked.passed is False

    # 3) Valid PNG -> PASS (passed=True)
    png = tmp_path / "ok.png"
    Image.new("RGB", (64, 64), "#112233").save(png, format="PNG")
    passed = evaluate_shot_qc(doc, shot_id="shot-1", media_path=png, expected_kind="image")
    assert passed.status == "PASS"
    assert passed.passed is True
    assert passed.probe is not None and passed.probe.png_signature_valid is True


def test_targeted_retake_preserves_original_output_and_enforces_retake_bound(tmp_path):
    doc = _base_canvas()
    doc, _, _ = upsert_asset(
        doc, project_id=9, asset_id="char-a", kind="character",
        name="角色A", media_url="http://127.0.0.1:8000/static/a.png",
    )
    doc, _ = confirm_asset(doc, project_id=9, asset_id="char-a")
    doc, _ = create_storyboard_shot(
        doc, project_id=9, shot_id="shot-1", order=1, title="S1", prompt="p1", asset_ids=["char-a"]
    )
    doc, _ = create_storyboard_shot(
        doc, project_id=9, shot_id="shot-2", order=2, title="S2", prompt="p2", asset_ids=["char-a"]
    )
    doc, _ = render_previs_3d(doc, project_id=9, shot_id="shot-1", output_dir=tmp_path)
    doc, _ = render_previs_3d(doc, project_id=9, shot_id="shot-2", output_dir=tmp_path)
    doc, _ = record_video_output(
        doc, project_id=9, shot_id="shot-1", task_id="t1", output_url="http://x/s1_orig.mp4", model_id="wan2.1"
    )
    doc, _ = record_video_output(
        doc, project_id=9, shot_id="shot-2", task_id="t2", output_url="http://x/s2_orig.mp4", model_id="wan2.1"
    )

    bad_file = tmp_path / "corrupt.mp4"
    bad_file.write_bytes(b"not a video")
    report = evaluate_shot_qc(doc, shot_id="shot-1", media_path=bad_file, expected_kind="video")
    assert report.passed is False
    assert report.recommended_action == "targeted_retake"

    # Retake only shot-1; shot-2 untouched, original shot-1 output preserved
    doc, retaken = execute_targeted_retake(
        doc, project_id=9, shot_id="shot-1", reason="WRONG_MEDIA_TYPE", max_retakes=2
    )
    assert len(retaken["video_history"]) == 1
    assert retaken["video_history"][0]["output_url"] == "http://x/s1_orig.mp4"
    assert len(retaken["retake_log"]) == 1
    assert doc["production"]["shots"]["shot-2"]["video"]["output_url"] == "http://x/s2_orig.mp4"

    # Retake bound prevents uncontrolled infinite retries
    doc, _ = execute_targeted_retake(doc, project_id=9, shot_id="shot-1", reason="retry2", max_retakes=2)
    with pytest.raises(ProductionPipelineError, match="RETAKE_LIMIT_EXCEEDED"):
        execute_targeted_retake(doc, project_id=9, shot_id="shot-1", reason="retry3", max_retakes=2)


def test_f3_formal_pipeline_qc_wiring_defaults_and_rejection(tmp_path):
    """F-3: QC defaults are NOT_RUN (never PASS), record_video_output enforces real QC, and corrupt files are rejected."""
    from app.printfilm_studio.continuity_qc import (
        QC_STATUS_NOT_RUN,
        MediaProbeResult,
        QcReport,
    )
    from app.printfilm_studio.production_pipeline import resume_production

    # 1) Dataclass defaults must NEVER be PASS.
    default_probe = MediaProbeResult(valid=False, kind="unknown", mime_type="", size_bytes=0, sha256="")
    assert default_probe.qc_status == QC_STATUS_NOT_RUN
    default_report = QcReport(shot_id="shot-1", passed=False)
    assert default_report.status == QC_STATUS_NOT_RUN

    doc = _base_canvas()
    doc, _, _ = upsert_asset(
        doc, project_id=21, asset_id="char-f3", kind="character",
        name="F3", media_url="http://127.0.0.1:8000/static/f3.png",
    )
    doc, _ = confirm_asset(doc, project_id=21, asset_id="char-f3")
    doc, _ = create_storyboard_shot(
        doc, project_id=21, shot_id="shot-1", order=1, title="S1", prompt="walk", asset_ids=["char-f3"]
    )
    doc, _ = render_previs_3d(doc, project_id=21, shot_id="shot-1", output_dir=tmp_path)

    # 2) URL-only record without media_path records qc_status=NOT_RUN (never PASS) and qc_complete=False.
    doc, rec_no_probe = record_video_output(
        doc, project_id=21, shot_id="shot-1", task_id="t0", output_url="http://x/unprobed.mp4", model_id="wan2.1"
    )
    assert rec_no_probe["qc_status"] == QC_STATUS_NOT_RUN
    assert resume_production(doc)["qc_complete"] is False
    assert resume_production(doc)["qc_pending_shots"] == ["shot-1"]

    # 3) evaluate_shot_qc default require_media_probe=True returns NOT_RUN when media_path is omitted.
    default_eval = evaluate_shot_qc(doc, shot_id="shot-1")
    assert default_eval.status == QC_STATUS_NOT_RUN
    assert default_eval.passed is False

    # 4) Passing corrupt video to record_video_output raises VIDEO_QC_FAILED and preserves prior record!
    corrupt = tmp_path / "corrupt.mp4"
    corrupt.write_bytes(b"not-a-valid-mp4-stream")
    with pytest.raises(ProductionPipelineError, match="VIDEO_QC_FAILED"):
        record_video_output(
            doc, project_id=21, shot_id="shot-1", task_id="t-bad",
            output_url="http://x/bad.mp4", model_id="wan2.1", media_path=corrupt, trusted_roots=[tmp_path],
        )
    assert doc["production"]["shots"]["shot-1"]["video"]["task_id"] == "t0"

    # 5) Passing real FFmpeg-encoded MP4 passes full ffprobe (including frame_count & container) + frame decode.
    real_mp4 = tmp_path / "real_f3.mp4"
    if _make_real_mp4(real_mp4):
        doc, rec_pass = record_video_output(
            doc, project_id=21, shot_id="shot-1", task_id="t-good",
            output_url="http://x/good.mp4", model_id="wan2.1", media_path=real_mp4, trusted_roots=[tmp_path],
        )
        assert rec_pass["qc_status"] == "PASS"
        assert rec_pass["probe"]["frame_count"] is not None and rec_pass["probe"]["frame_count"] >= 1
        assert rec_pass["probe"]["container_format"]
        assert rec_pass["probe"]["frame_decoded"] is True
        assert resume_production(doc)["qc_complete"] is True
        assert resume_production(doc)["qc_passed_shots"] == ["shot-1"]
