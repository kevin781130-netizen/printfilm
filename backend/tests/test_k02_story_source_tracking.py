"""K02-S1 劇本版本→分鏡來源追蹤：純函式單元測試（無 DB、無 GPU、無網路）。"""
from __future__ import annotations

import hashlib
from copy import deepcopy

import pytest

from app.printfilm_studio import production_pipeline as pp
from app.printfilm_studio import story_source_tracking as sst
from app.printfilm_studio.production_pipeline import ProductionPipelineError

SHA_A = "a" * 64


def _shot(sid: str, *, approval: str = "draft", with_media: bool = False) -> dict:
    shot = {
        "shot_id": sid,
        "revision": 3,
        "prompt": f"prompt-{sid}",
        "approval_status": approval,
        "stale": False,
        "stale_reason": "",
        "previs": {"sha256": "p" * 64, "artifact_path": f"previs/{sid}.png", "stale": False},
        "video": None,
    }
    if with_media:
        shot["video"] = {"sha256": "v" * 64, "artifact_path": f"video/{sid}.mp4"}
        shot["first_frame"] = {"sha256": "f" * 64, "artifact_path": f"ff/{sid}.png", "approval_state": "approved",
                               "approved_sha256": "f" * 64, "stale": False}
    return shot


def _doc(*shots: dict) -> dict:
    return {"version": 1, "nodes": [], "edges": [], "production": {"schema_version": 1, "project_id": 7, "assets": {},
                                                                    "shots": {s["shot_id"]: s for s in shots}}}


def _registered(doc: dict, text: str = "INT. ROOM - NIGHT\nhello", script_id: str = "ep1"):
    return sst.register_script_revision(doc, script_id, "EP1", text, "tester", now=1000.0)


def _code(excinfo) -> str:
    return excinfo.value.code


def _status(excinfo) -> int:
    return excinfo.value.details["http_status"]


# ------------------------------------------------------------------ sha
def test_sha_matches_known_vector_and_is_lowercase_hex64():
    assert sst.compute_script_sha256("abc") == hashlib.sha256(b"abc").hexdigest()
    assert sst.compute_script_sha256("") == hashlib.sha256(b"").hexdigest()
    assert len(sst.compute_script_sha256("x")) == 64


def test_sha_normalizes_crlf_and_cr_to_lf_but_does_not_strip():
    base = sst.compute_script_sha256("a\nb\n")
    assert sst.compute_script_sha256("a\r\nb\r\n") == base
    assert sst.compute_script_sha256("a\rb\r") == base
    assert sst.compute_script_sha256("a\nb") != base  # 尾端換行保留
    assert sst.compute_script_sha256(" a\nb\n") != base  # 前導空白保留
    assert sst.compute_script_sha256("a\n\nb\n") != base


def test_sha_is_utf8_without_bom():
    assert sst.compute_script_sha256("劇本") == hashlib.sha256("劇本".encode()).hexdigest()
    # 字串內若真有 U+FEFF 則屬於內容，不被吞掉
    assert sst.compute_script_sha256("﻿a") == hashlib.sha256("﻿a".encode()).hexdigest()


def test_sha_rejects_non_str():
    with pytest.raises(ProductionPipelineError) as e:
        sst.compute_script_sha256(b"abc")  # type: ignore[arg-type]
    assert _code(e) == "INVALID_SCRIPT_TEXT"


def test_pipeline_reexports_the_same_functions():
    for name in ("compute_script_sha256", "register_script_revision", "apply_script_revision",
                 "rebind_shot_source", "resolve_storyboard_gate"):
        assert getattr(pp, name) is getattr(sst, name)


# ------------------------------------------------------------------ register
def test_register_new_script_is_revision_1_and_stores_hash_not_text():
    doc = _doc()
    out, info = _registered(doc)
    script = out["production"]["scripts"]["ep1"]
    assert script == {"script_id": "ep1", "title": "EP1", "revision": 1,
                      "source_sha256": sst.compute_script_sha256("INT. ROOM - NIGHT\nhello"),
                      "updated_at": 1000.0, "updated_by": "tester"}
    assert info["changed"] is True and info["previous_revision"] is None
    assert "INT. ROOM" not in repr(out)  # 全文不入文件
    assert "scripts" not in doc["production"]  # 不改輸入


def test_register_changed_text_bumps_revision_and_same_text_is_idempotent():
    out, _ = _registered(_doc())
    out2, info2 = sst.register_script_revision(out, "ep1", "EP1", "changed", "u2", now=2000.0)
    assert out2["production"]["scripts"]["ep1"]["revision"] == 2
    assert info2["previous_revision"] == 1 and info2["changed"] is True
    out3, info3 = sst.register_script_revision(out2, "ep1", "EP1", "changed", "u3", now=3000.0)
    assert info3["changed"] is False
    assert out3["production"]["scripts"]["ep1"] == out2["production"]["scripts"]["ep1"]  # updated_by／時間不變


def test_register_line_ending_only_change_is_not_a_new_revision():
    out, _ = sst.register_script_revision(_doc(), "ep1", "EP1", "a\nb\n", "u", now=1.0)
    out2, info = sst.register_script_revision(out, "ep1", "EP1", "a\r\nb\r\n", "u", now=2.0)
    assert info["changed"] is False
    assert out2["production"]["scripts"]["ep1"]["revision"] == 1


@pytest.mark.parametrize("script_id", ["", "  ", "../x", "a/b", "a.b", "x" * 65, None, 5])
def test_register_rejects_bad_script_id(script_id):
    with pytest.raises(ProductionPipelineError) as e:
        sst.register_script_revision(_doc(), script_id, "T", "x", "u")  # type: ignore[arg-type]
    assert _code(e) == "INVALID_SCRIPT_ID" and _status(e) == 422


def test_register_rejects_missing_title_updated_by_and_non_str_text():
    for title, who, text, code in [("", "u", "x", "INVALID_SCRIPT_TITLE"), ("T", "", "x", "INVALID_UPDATED_BY"),
                                   ("T", "u", None, "INVALID_SCRIPT_TEXT")]:
        with pytest.raises(ProductionPipelineError) as e:
            sst.register_script_revision(_doc(), "ep1", title, text, who)  # type: ignore[arg-type]
        assert _code(e) == code


def test_register_rejects_non_dict_document():
    with pytest.raises(ProductionPipelineError) as e:
        sst.register_script_revision([], "ep1", "T", "x", "u")  # type: ignore[arg-type]
    assert _code(e) == "INVALID_DOCUMENT"


# ------------------------------------------------------------------ apply
def _two_revisions(*shots: dict):
    doc, _ = _registered(_doc(*shots), "v1")
    doc, _ = sst.register_script_revision(doc, "ep1", "EP1", "v2 changed", "tester", now=2000.0)
    return doc


def test_apply_marks_unapproved_affected_shots_and_keeps_prompt_previs_status():
    doc = _two_revisions(_shot("s1"), _shot("s2", approval="retake_requested"), _shot("s3"))
    before = deepcopy(doc)
    out, summary = sst.apply_script_revision(doc, "ep1", ["s1", "s2"])
    for sid in ("s1", "s2"):
        s = out["production"]["shots"][sid]
        assert s["stale"] is True and s["needs_update"] is True
        assert s["stale_reason"] == "script rev 2 affects shot"
        for key in ("prompt", "previs", "approval_status", "revision", "video"):
            assert s[key] == before["production"]["shots"][sid][key]
    assert summary["script_revision"] == 2
    assert summary["marked_unapproved"] == ["s1", "s2"] and summary["marked_approved"] == []
    assert summary["unchanged"] == ["s3"]
    assert doc == before  # 輸入不被改


def test_apply_approved_shot_only_gets_needs_update_everything_else_unchanged():
    doc = _two_revisions(_shot("s1", approval="approved", with_media=True))
    before = deepcopy(doc["production"]["shots"]["s1"])
    out, summary = sst.apply_script_revision(doc, "ep1", ["s1"])
    after = out["production"]["shots"]["s1"]
    assert after["needs_update"] is True and after["stale_reason"] == "source rebind required"
    assert after["stale"] is False
    for key in before:
        if key not in ("needs_update", "stale_reason"):
            assert after[key] == before[key], key  # approval_status／previs／video／first_frame 逐欄不變
    assert summary["marked_approved"] == ["s1"] and summary["marked_unapproved"] == []


def test_apply_leaves_unaffected_shots_byte_identical():
    doc = _two_revisions(_shot("s1"), _shot("s2", approval="approved", with_media=True))
    out, _ = sst.apply_script_revision(doc, "ep1", ["s1"])
    assert out["production"]["shots"]["s2"] == doc["production"]["shots"]["s2"]
    assert "needs_update" not in out["production"]["shots"]["s2"]


def test_apply_empty_affected_list_changes_nothing():
    doc = _two_revisions(_shot("s1"))
    out, summary = sst.apply_script_revision(doc, "ep1", [])
    assert out == doc and summary["marked_unapproved"] == [] and summary["marked_approved"] == []


def test_apply_dedupes_ids_and_is_idempotent():
    doc = _two_revisions(_shot("s1"))
    out, summary = sst.apply_script_revision(doc, "ep1", ["s1", "s1"])
    assert summary["marked_unapproved"] == ["s1"]
    out2, _ = sst.apply_script_revision(out, "ep1", ["s1"])
    assert out2["production"]["shots"] == out["production"]["shots"]


def test_apply_unknown_shot_is_atomic_nothing_marked():
    doc = _two_revisions(_shot("s1"))
    with pytest.raises(ProductionPipelineError) as e:
        sst.apply_script_revision(doc, "ep1", ["s1", "ghost"])
    assert _code(e) == "SHOT_NOT_FOUND" and _status(e) == 422
    assert "needs_update" not in doc["production"]["shots"]["s1"]


def test_apply_unregistered_script_is_422_incomplete_binding():
    with pytest.raises(ProductionPipelineError) as e:
        sst.apply_script_revision(_doc(_shot("s1")), "ep1", ["s1"])
    assert _code(e) == "INCOMPLETE_BINDING" and _status(e) == 422


def test_apply_rejects_shot_bound_to_other_script():
    doc = _two_revisions(_shot("s1"))
    doc["production"]["shots"]["s1"]["storyboard_source"] = {"script_id": "other", "script_revision": 1,
                                                             "source_sha256": SHA_A}
    with pytest.raises(ProductionPipelineError) as e:
        sst.apply_script_revision(doc, "ep1", ["s1"])
    assert _code(e) == "SCRIPT_MISMATCH"


@pytest.mark.parametrize("bad", ["s1", b"s1", None, 5])
def test_apply_rejects_non_list_affected(bad):
    doc = _two_revisions(_shot("s1"))
    with pytest.raises(ProductionPipelineError) as e:
        sst.apply_script_revision(doc, "ep1", bad)
    assert _code(e) == "INVALID_AFFECTED_SHOTS"


def test_apply_rejects_unsafe_shot_id():
    doc = _two_revisions(_shot("s1"))
    with pytest.raises(ProductionPipelineError) as e:
        sst.apply_script_revision(doc, "ep1", ["../s1"])
    assert _code(e) == "INVALID_SHOT_ID"


# ------------------------------------------------------------------ rebind
def _current(doc: dict, script_id: str = "ep1") -> tuple[int, str]:
    s = doc["production"]["scripts"][script_id]
    return s["revision"], s["source_sha256"]


def test_rebind_clears_markers_after_apply_for_unapproved_shot():
    doc = _two_revisions(_shot("s1"))
    doc, _ = sst.apply_script_revision(doc, "ep1", ["s1"])
    rev, sha = _current(doc)
    out = sst.rebind_shot_source(doc, "s1", "ep1", rev, sha)
    s = out["production"]["shots"]["s1"]
    assert s["storyboard_source"] == {"script_id": "ep1", "script_revision": 2, "source_sha256": sha}
    assert s["needs_update"] is False and s["stale"] is False and s["stale_reason"] == ""
    assert s["approval_status"] == "draft"  # 未 reapprove 不改核准狀態
    assert s["prompt"] == "prompt-s1"


def test_rebind_approved_shot_stays_approved_and_untouched_otherwise():
    doc = _two_revisions(_shot("s1", approval="approved", with_media=True))
    doc, _ = sst.apply_script_revision(doc, "ep1", ["s1"])
    before = deepcopy(doc["production"]["shots"]["s1"])
    rev, sha = _current(doc)
    out = sst.rebind_shot_source(doc, "s1", "ep1", rev, sha)
    after = out["production"]["shots"]["s1"]
    assert after["needs_update"] is False and after["stale_reason"] == ""
    for key in ("approval_status", "previs", "video", "first_frame", "prompt", "revision"):
        assert after[key] == before[key]


def test_rebind_reapprove_true_sets_approved():
    doc = _two_revisions(_shot("s1"))
    rev, sha = _current(doc)
    out = sst.rebind_shot_source(doc, "s1", "ep1", rev, sha, reapprove=True)
    assert out["production"]["shots"]["s1"]["approval_status"] == "approved"


def test_rebind_to_outdated_revision_or_sha_is_409_stale_storyboard():
    doc = _two_revisions(_shot("s1"))
    rev, sha = _current(doc)
    with pytest.raises(ProductionPipelineError) as e:
        sst.rebind_shot_source(doc, "s1", "ep1", rev - 1, sha)
    assert _code(e) == "STALE_STORYBOARD" and _status(e) == 409
    with pytest.raises(ProductionPipelineError) as e:
        sst.rebind_shot_source(doc, "s1", "ep1", rev, "b" * 64)
    assert _code(e) == "STALE_STORYBOARD"
    assert "storyboard_source" not in doc["production"]["shots"]["s1"]


@pytest.mark.parametrize("bad", ["", "A" * 64, "a" * 63, "g" * 64, None, 5])
def test_rebind_rejects_non_64_lowercase_hex_sha(bad):
    doc = _two_revisions(_shot("s1"))
    with pytest.raises(ProductionPipelineError) as e:
        sst.rebind_shot_source(doc, "s1", "ep1", 2, bad)
    assert _code(e) == "INVALID_SCRIPT_SHA" and _status(e) == 422


def test_rebind_unknown_script_or_shot_is_422():
    doc = _two_revisions(_shot("s1"))
    rev, sha = _current(doc)
    with pytest.raises(ProductionPipelineError) as e:
        sst.rebind_shot_source(doc, "s1", "nope", rev, sha)
    assert _code(e) == "INCOMPLETE_BINDING"
    with pytest.raises(ProductionPipelineError) as e:
        sst.rebind_shot_source(doc, "ghost", "ep1", rev, sha)
    assert _code(e) == "SHOT_NOT_FOUND"


def test_rebind_keeps_unrelated_upstream_stale_reason():
    doc = _two_revisions(_shot("s1"))
    s = doc["production"]["shots"]["s1"]
    s["stale"] = True
    s["stale_reason"] = "asset char-1 updated from rev 1 to rev 2"
    rev, sha = _current(doc)
    out = sst.rebind_shot_source(doc, "s1", "ep1", rev, sha)
    after = out["production"]["shots"]["s1"]
    assert after["stale"] is True and after["stale_reason"].startswith("asset char-1")
    assert after["needs_update"] is False


# ------------------------------------------------------------------ gate
def _tracked_doc(approval: str = "approved", with_media: bool = True):
    doc = _two_revisions(_shot("s1", approval=approval, with_media=with_media))
    rev, sha = _current(doc)
    doc = sst.rebind_shot_source(doc, "s1", "ep1", rev, sha)
    return doc, rev, sha


def test_gate_legacy_shot_without_source_passes_untracked():
    doc = _doc(_shot("s1", approval="approved"))
    assert sst.resolve_storyboard_gate(doc, doc["production"]["shots"]["s1"]) == {"source_tracked": False}


def test_gate_tracked_matching_binding_passes():
    doc, rev, sha = _tracked_doc()
    out = sst.resolve_storyboard_gate(doc, doc["production"]["shots"]["s1"], rev, sha)
    assert out == {"source_tracked": True, "script_id": "ep1", "script_revision": rev, "source_sha256": sha}


def test_gate_tracked_without_expected_values_is_422_incomplete_binding():
    doc, rev, sha = _tracked_doc()
    shot = doc["production"]["shots"]["s1"]
    for args in [(None, None), (rev, None), (None, sha)]:
        with pytest.raises(ProductionPipelineError) as e:
            sst.resolve_storyboard_gate(doc, shot, *args)
        assert _code(e) == "INCOMPLETE_BINDING" and _status(e) == 422


def test_gate_expected_sha_must_be_64_hex():
    doc, rev, sha = _tracked_doc()
    with pytest.raises(ProductionPipelineError) as e:
        sst.resolve_storyboard_gate(doc, doc["production"]["shots"]["s1"], rev, "XYZ")
    assert _code(e) == "INVALID_SCRIPT_SHA" and _status(e) == 422


def test_gate_approved_shot_after_script_revision_is_409_stale_storyboard():
    doc, rev, sha = _tracked_doc("approved")
    doc, _ = sst.register_script_revision(doc, "ep1", "EP1", "v3 new text", "u", now=3000.0)
    doc, _ = sst.apply_script_revision(doc, "ep1", ["s1"])
    shot = doc["production"]["shots"]["s1"]
    assert shot["approval_status"] == "approved"
    with pytest.raises(ProductionPipelineError) as e:
        sst.resolve_storyboard_gate(doc, shot, rev, sha)  # 帶舊綁定
    assert _code(e) == "STALE_STORYBOARD" and _status(e) == 409
    with pytest.raises(ProductionPipelineError) as e:
        sst.resolve_storyboard_gate(doc, shot)  # 被標記者無論帶什麼都不放行
    assert _code(e) == "STALE_STORYBOARD"


def test_gate_unapproved_affected_shot_is_409_shot_needs_update():
    doc, rev, sha = _tracked_doc("draft", with_media=False)
    doc, _ = sst.register_script_revision(doc, "ep1", "EP1", "v3 new text", "u", now=3000.0)
    doc, _ = sst.apply_script_revision(doc, "ep1", ["s1"])
    with pytest.raises(ProductionPipelineError) as e:
        sst.resolve_storyboard_gate(doc, doc["production"]["shots"]["s1"], rev, sha)
    assert _code(e) == "SHOT_NEEDS_UPDATE" and _status(e) == 409


def test_gate_detects_drift_even_when_nobody_called_apply():
    doc, rev, sha = _tracked_doc("approved")
    doc, _ = sst.register_script_revision(doc, "ep1", "EP1", "silently changed", "u", now=3000.0)  # 未呼叫 apply
    with pytest.raises(ProductionPipelineError) as e:
        sst.resolve_storyboard_gate(doc, doc["production"]["shots"]["s1"], rev, sha)
    assert _code(e) == "STALE_STORYBOARD"


def test_gate_request_not_matching_bound_source_is_409():
    doc, rev, sha = _tracked_doc("approved")
    shot = doc["production"]["shots"]["s1"]
    with pytest.raises(ProductionPipelineError) as e:
        sst.resolve_storyboard_gate(doc, shot, rev - 1, sha)
    assert _code(e) == "STALE_STORYBOARD"
    with pytest.raises(ProductionPipelineError) as e:
        sst.resolve_storyboard_gate(doc, shot, rev, "c" * 64)
    assert _code(e) == "STALE_STORYBOARD"


def test_gate_after_rebind_passes_again():
    doc, rev, sha = _tracked_doc("approved")
    doc, _ = sst.register_script_revision(doc, "ep1", "EP1", "v3 new text", "u", now=3000.0)
    doc, _ = sst.apply_script_revision(doc, "ep1", ["s1"])
    rev2, sha2 = _current(doc)
    doc = sst.rebind_shot_source(doc, "s1", "ep1", rev2, sha2)
    out = sst.resolve_storyboard_gate(doc, doc["production"]["shots"]["s1"], rev2, sha2)
    assert out["source_tracked"] is True and out["script_revision"] == rev2
    with pytest.raises(ProductionPipelineError):  # 重試帶舊 sha 仍不得成功
        sst.resolve_storyboard_gate(doc, doc["production"]["shots"]["s1"], rev, sha)


def test_gate_script_missing_or_malformed_binding_is_422():
    doc, rev, sha = _tracked_doc()
    shot = doc["production"]["shots"]["s1"]
    broken = deepcopy(doc)
    del broken["production"]["scripts"]["ep1"]
    with pytest.raises(ProductionPipelineError) as e:
        sst.resolve_storyboard_gate(broken, shot, rev, sha)
    assert _code(e) == "INCOMPLETE_BINDING" and _status(e) == 422

    cases = [
        ({"script_revision": 2, "source_sha256": sha}, "INCOMPLETE_BINDING"),  # 缺 script_id
        ({"script_id": "ep1", "source_sha256": sha}, "INCOMPLETE_BINDING"),  # 缺 revision
        ({"script_id": "ep1", "script_revision": 2}, "INCOMPLETE_BINDING"),  # 缺 sha
        ({"script_id": "ep1", "script_revision": 2, "source_sha256": "zz"}, "INVALID_SCRIPT_SHA"),
        ({"script_id": "ep1", "script_revision": True, "source_sha256": sha}, "INCOMPLETE_BINDING"),
        ({"script_id": "../x", "script_revision": 2, "source_sha256": sha}, "INCOMPLETE_BINDING"),
        ("not-a-dict", "INCOMPLETE_BINDING"),
    ]
    for src, code in cases:
        bad = deepcopy(shot)
        bad["storyboard_source"] = src
        with pytest.raises(ProductionPipelineError) as e:
            sst.resolve_storyboard_gate(doc, bad, rev, sha)
        assert _code(e) == code and _status(e) == 422, src


def test_gate_flagged_untracked_shot_is_not_silently_passed():
    doc = _two_revisions(_shot("s1", approval="approved"))
    doc, _ = sst.apply_script_revision(doc, "ep1", ["s1"])  # 無 storyboard_source 但被標記
    with pytest.raises(ProductionPipelineError) as e:
        sst.resolve_storyboard_gate(doc, doc["production"]["shots"]["s1"])
    assert _code(e) == "STALE_STORYBOARD"


# ------------------------------------------------------------------ feature flag
@pytest.mark.parametrize("where", ["top", "production"])
def test_feature_off_disables_marking_and_blocking(where):
    doc = _two_revisions(_shot("s1", approval="approved"))
    rev, sha = _current(doc)
    doc = sst.rebind_shot_source(doc, "s1", "ep1", rev, sha)
    if where == "top":
        doc["features"] = {"story_source_tracking": False}
    else:
        doc["production"]["features"] = {"story_source_tracking": False}
    assert sst.tracking_enabled(doc) is False
    snap = deepcopy(doc)
    out, summary = sst.apply_script_revision(doc, "ep1", ["s1"])
    assert out == snap and summary["enabled"] is False
    assert sst.rebind_shot_source(doc, "s1", "ep1", 1, SHA_A) == snap  # 關閉時 no-op，不驗證
    out2, info = sst.register_script_revision(doc, "ep1", "EP1", "other", "u")
    assert out2 == snap and info["enabled"] is False
    shot = doc["production"]["shots"]["s1"]
    shot["needs_update"] = True
    assert sst.resolve_storyboard_gate(doc, shot, None, None) == {"source_tracked": False, "tracking_disabled": True}


def test_feature_default_is_on_and_only_explicit_false_turns_off():
    assert sst.tracking_enabled({}) is True
    assert sst.tracking_enabled({"features": {}}) is True
    assert sst.tracking_enabled({"features": {"story_source_tracking": True}}) is True
    assert sst.tracking_enabled({"features": {"story_source_tracking": 0}}) is True  # 非嚴格 False 不關閉
    assert sst.tracking_enabled({"features": {"story_source_tracking": False}}) is False


# ------------------------------------------------------------------ 與真實 pipeline 的整合（不改既有行為）
def test_real_pipeline_shot_roundtrip_with_tracking_and_no_g3_regression():
    doc = {"version": 1, "toonflowCanvas": True, "nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1}}
    doc, _, _ = pp.upsert_asset(doc, project_id=9, asset_id="char-1", kind="character", name="A",
                                media_url="http://127.0.0.1:8000/static/a.png")
    doc, _ = pp.confirm_asset(doc, project_id=9, asset_id="char-1")
    doc, shot = pp.create_storyboard_shot(doc, project_id=9, shot_id="shot-01", order=1, title="t", prompt="p",
                                          asset_ids=["char-1"], approval_status="approved")
    doc, _ = sst.register_script_revision(doc, "ep1", "EP1", "v1", "u", now=1.0)
    doc, _ = sst.register_script_revision(doc, "ep1", "EP1", "v2", "u", now=2.0)
    before = deepcopy(doc["production"]["shots"]["shot-01"])
    doc, summary = sst.apply_script_revision(doc, "ep1", ["shot-01"])
    after = doc["production"]["shots"]["shot-01"]
    assert summary["marked_approved"] == ["shot-01"]
    assert after["approval_status"] == "approved" and after["revision"] == before["revision"]
    assert after["asset_revisions"] == before["asset_revisions"] and after["previs"] is None
    # 標記後經真實 pipeline 的 resume 仍可讀（不破壞文件結構）
    assert pp.resume_production(doc) is not None
