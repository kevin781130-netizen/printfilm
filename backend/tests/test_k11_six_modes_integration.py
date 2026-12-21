"""K11 測試｜Six Director Modes 通用管線整合（純 CPU pytest）。

≥28 正負向成对：6 模式 10 步 E2E＋manifest＋證據鏈、跨模式 K03 資產重用实证、
music_video／commercial 鎖定守衛（拒止 vs 獨立人類核准放行）、QA P0 阻斷匯出、
ModeProfile 缺欄／未知模式 fail-closed、效能基準計時。L5 真機 GATED NOT RUN。
"""
from __future__ import annotations

import time

import pytest

from app.services.asset_registry import AssetRegistry
from app.services.director_modes import (
    MODE_IDS,
    WORKFLOW_STEPS,
    ModePolicyError,
    ModeProfile,
    ModeProfileError,
    ModeRegistry,
    UniversalDirectorPipeline,
    default_registry,
)
from app.services.qa_recovery import EvidenceStore

BRIEF = {"scene_id": "scene_001", "title": "k11 brief", "clips": [{"id": 1}]}


def _pipeline(mode_id, **kw):
    return UniversalDirectorPipeline(mode_id, **kw)


# ============================================================ 6 模式 E2E

@pytest.mark.parametrize("mode_id", MODE_IDS)
def test_six_modes_full_e2e_manifest(mode_id):
    pipe = _pipeline(mode_id)
    m = pipe.run(dict(BRIEF))
    assert m["status"] == "ok"
    assert [s["step"] for s in m["steps"]] == list(WORKFLOW_STEPS)
    assert all(s["status"] in ("ok", "N/A") for s in m["steps"])
    assert m["l5_status"] == "GATED NOT RUN"                 # 誠實標註，绝不偽造真影片
    assert m["evidence_chain_ok"] is True                    # K10 證據鏈完整


@pytest.mark.parametrize("mode_id", MODE_IDS)
def test_six_modes_export_presets_in_manifest(mode_id):
    m = _pipeline(mode_id).run(dict(BRIEF))
    assert m["export"]["formats"] == ("mp4",)
    assert m["export"]["fps"] in (24, 30)


def test_generation_step_marks_l1_l4_stub_and_l5_gated():
    m = _pipeline("music_video").run(dict(BRIEF))
    gen = [s for s in m["steps"] if s["step"] == "generation"][0]
    assert "dry-run" in gen["level"] and gen["l5"] == "GATED NOT RUN"


# ============================================================ 跨模式 K03 資產重用实证

def test_cross_mode_shared_asset_registry():
    shared = AssetRegistry()
    p1 = _pipeline("motion_comic", assets=shared)
    p2 = _pipeline("live_action_drama", assets=shared)
    m1 = p1.run(dict(BRIEF))
    m2 = p2.run(dict(BRIEF))
    # 同一 AssetRegistry：兩模式各自登记，且重复登记同 digest 幂等（K03 语义）。
    ids1 = [s for s in m1["steps"] if s["step"] == "assets"][0]["asset_ids"]
    ids2 = [s for s in m2["steps"] if s["step"] == "assets"][0]["asset_ids"]
    assert ids1 and ids2
    listing = shared.list("proj_k11")
    assert len(listing) == len(ids1) + len(ids2)
    # 同一 asset_id 重复 register 同 digest→幂等回同记录（跨模式共用实证）。
    rec = {"asset_id": "asset_shared_hero", "type": "character_ref",
           "project_id": "proj_k11", "version": 1,
           "digest": "sha256:shared", "media_ref": "stub://shared"}
    shared.register(rec)
    again = shared.register(rec)
    assert again["asset_id"] == "asset_shared_hero"


def test_asset_pin_blocks_override_cross_mode():
    shared = AssetRegistry()
    rec = {"asset_id": "asset_hero", "type": "character_ref", "project_id": "proj_k11",
           "version": 1, "digest": "sha256:v1", "media_ref": "stub://hero"}
    shared.register(rec)
    shared.pin("asset_hero", 1, holder="k11")
    from app.services.asset_registry import AssetRegistryError
    with pytest.raises(AssetRegistryError) as exc:
        shared.register({"asset_id": "asset_hero", "type": "character_ref",
                         "project_id": "proj_k11", "version": 1,
                         "digest": "sha256:v2", "media_ref": "stub://hero2"})
    assert exc.value.code == "ASSET_PINNED_OVERRIDE"


# ============================================================ music_video 鎖定守衛

@pytest.mark.parametrize("element", ["original_song", "bpm", "pitch"])
def test_music_video_change_without_approval_violation(element):
    pipe = _pipeline("music_video")
    with pytest.raises(ModePolicyError) as exc:
        pipe.change_music_element(element)
    assert exc.value.code == "MUSIC_LOCK_VIOLATION"


@pytest.mark.parametrize("element", ["original_song", "bpm", "pitch"])
def test_music_video_change_with_human_approval_passes(element):
    pipe = _pipeline("music_video")
    res = pipe.change_music_element(element, approved=True, approver_role="human",
                                    approver_id="director-1")
    assert res["allowed"] is True and res["approved_by"] == "director-1"


def test_music_video_bot_approval_rejected():
    pipe = _pipeline("music_video")
    with pytest.raises(ModePolicyError) as exc:
        pipe.change_music_element("bpm", approved=True, approver_role="bot",
                                  approver_id="boss")
    assert exc.value.code == "HUMAN_APPROVAL_REQUIRED"


def test_music_video_pipeline_lock_guard_via_brief():
    pipe = _pipeline("music_video")
    with pytest.raises(ModePolicyError) as exc:
        pipe.run({**BRIEF, "music_changes": ["bpm"]})
    assert exc.value.code == "MUSIC_LOCK_VIOLATION"
    m = pipe.run({**BRIEF, "music_changes": ["bpm"],
                  "music_approval": {"approved": True, "approver_role": "human",
                                     "approver_id": "director-1"}})
    assert m["status"] == "ok"


def test_music_video_non_locked_element_allowed():
    pipe = _pipeline("music_video")
    res = pipe.change_music_element("color_grade")
    assert res["allowed"] is True and res["approved_by"] is None


# ============================================================ commercial 鎖定守衛

@pytest.mark.parametrize("element", ["product", "brand", "logo"])
def test_commercial_change_without_approval_violation(element):
    pipe = _pipeline("commercial")
    with pytest.raises(ModePolicyError) as exc:
        pipe.change_brand_element(element)
    assert exc.value.code == "BRAND_LOCK_VIOLATION"


def test_commercial_change_with_human_approval_passes():
    pipe = _pipeline("commercial")
    res = pipe.change_brand_element("logo", approved=True, approver_role="human",
                                    approver_id="brand-owner")
    assert res["allowed"] is True


def test_commercial_pipeline_lock_guard_via_brief():
    pipe = _pipeline("commercial")
    with pytest.raises(ModePolicyError):
        pipe.run({**BRIEF, "brand_changes": ["logo"]})
    m = pipe.run({**BRIEF, "brand_changes": ["logo"],
                  "brand_approval": {"approved": True, "approver_role": "human",
                                     "approver_id": "brand-owner"}})
    assert m["status"] == "ok"


# ============================================================ QA P0 阻斷匯出

@pytest.mark.parametrize("mode_id", ("motion_comic", "commercial", "talking_head"))
def test_qa_p0_blocks_export(mode_id):
    m = _pipeline(mode_id).run({**BRIEF, "inject_p0": True})
    assert m["status"] == "blocked" and m["block_code"] == "EXPORT_BLOCKED_BY_QA"
    export = [s for s in m["steps"] if s["step"] == "export_manifest"][0]
    assert export["status"] == "blocked"


def test_qa_evidence_fail_recorded_for_p0():
    ev = EvidenceStore()
    pipe = _pipeline("music_video", evidence=ev)
    pipe.run({**BRIEF, "inject_p0": True})
    assert ev.effective_verdict("3" * 40) == "FAIL"          # 證據留痕如实
    pipe2 = _pipeline("music_video", evidence=ev)
    pipe2.run(dict(BRIEF))
    assert ev.effective_verdict("3" * 40) == "FAIL"          # 同 HEAD 先 FAIL 绝不蓋過


# ============================================================ ModeProfile 契約 fail-closed

def test_unknown_mode_fail_closed():
    with pytest.raises(ModeProfileError) as exc:
        _pipeline("no_such_mode")
    assert exc.value.code == "UNKNOWN_MODE"


def test_profile_missing_field_fail_closed():
    with pytest.raises((TypeError, ModeProfileError)):
        ModeProfile(mode_id="x", mode_name="X", supported_engines=("e",),
                    workflow=WORKFLOW_STEPS, shot_presets={"a": 1},
                    camera_presets={"a": 1}, lighting_presets={"a": 1},
                    asset_requirements={"a": True}, generation_profiles={"a": 1},
                    qa_rules={"a": 1}, export_presets={"a": 1})  # 缺 ui_configuration


def test_profile_bad_workflow_fail_closed():
    reg = default_registry()
    p = reg.get("music_video")
    with pytest.raises(ModeProfileError):
        ModeProfile(mode_id=p.mode_id, mode_name=p.mode_name,
                    supported_engines=p.supported_engines,
                    workflow=("project",),                                # 非 10 步
                    shot_presets=p.shot_presets, camera_presets=p.camera_presets,
                    lighting_presets=p.lighting_presets,
                    asset_requirements=p.asset_requirements,
                    generation_profiles=p.generation_profiles, qa_rules=p.qa_rules,
                    export_presets=p.export_presets, ui_configuration=p.ui_configuration)


def test_music_video_music_lock_must_be_true():
    reg = default_registry()
    p = reg.get("music_video")
    ui = dict(p.ui_configuration)
    ui["music_lock"] = False
    with pytest.raises(ModeProfileError) as exc:
        ModeProfile(mode_id=p.mode_id, mode_name=p.mode_name,
                    supported_engines=p.supported_engines, workflow=p.workflow,
                    shot_presets=p.shot_presets, camera_presets=p.camera_presets,
                    lighting_presets=p.lighting_presets,
                    asset_requirements=p.asset_requirements,
                    generation_profiles=p.generation_profiles, qa_rules=p.qa_rules,
                    export_presets=p.export_presets, ui_configuration=ui)
    assert exc.value.code == "MUSIC_LOCK_REQUIRED"


def test_registry_duplicate_and_list():
    reg = default_registry()
    assert set(reg.list_modes()) == set(MODE_IDS)
    p = reg.get("social_short")
    with pytest.raises(ModeProfileError) as exc:
        reg.register(p)
    assert exc.value.code == "DUPLICATE_MODE"


def test_social_short_safe_frames():
    reg = default_registry()
    frames = reg.get("social_short").shot_presets["safe_frame"]
    assert set(frames) == {"9:16", "1:1", "16:9"}


def test_music_and_brand_lock_properties():
    reg = default_registry()
    assert reg.get("music_video").music_lock is True
    assert reg.get("music_video").brand_lock is False
    assert reg.get("commercial").brand_lock is True
    assert reg.get("commercial").music_lock is False


def test_na_fields_have_reason():
    # 非 music_video 模式的 music_lock 必明確標 N/A 附理由（绝不以 N/A 跳過必要步骤）。
    m = _pipeline("talking_head").run(dict(BRIEF))
    ta = [s for s in m["steps"] if s["step"] == "timeline_audio"]
    assert len(ta) == 1 and ta[0]["status"] == "ok"          # 必要步骤仍执行
    assert ta[0]["music_lock"].startswith("N/A") and "無 music_lock 需求" in ta[0]["music_lock"]
    m2 = _pipeline("music_video").run(dict(BRIEF))
    ta2 = [s for s in m2["steps"] if s["step"] == "timeline_audio"][0]
    assert "music_lock" not in ta2                           # music_video 无此 N/A


def test_empty_brief_blocked_not_skipped():
    m = _pipeline("music_video").run({})
    assert m["status"] == "blocked"                          # 空 brief→阻斷（不静默通過）


# ============================================================ 效能基準（純 CPU）

def test_pipeline_latency_benchmark():
    t0 = time.monotonic()
    for mode_id in MODE_IDS:
        _pipeline(mode_id).run(dict(BRIEF))
    elapsed = time.monotonic() - t0
    assert elapsed < 5.0                                     # 6 模式全跑纯 CPU 延迟基准


# ============================================================ K08 連戲核心沿用实证

def test_continuity_engine_ingest_via_pipeline():
    pipe = _pipeline("live_action_drama")
    n = pipe.continuity.ingest_external_warnings([{
        "rule_id": "k11_costume", "severity": "P1", "scene_id": "scene_001",
        "shot_ids": ("shot_1",), "evidence": {"note": "costume drift"}}])
    assert n == 1                                            # K08 共用核心直接消费


def test_evidence_store_persistence_roundtrip(tmp_path):
    p = str(tmp_path / "k11_ev.jsonl")
    ev = EvidenceStore(path=p)
    _pipeline("commercial", evidence=ev).run(dict(BRIEF))
    from app.services.qa_recovery import EvidenceStore as ES
    loaded = ES.load(p)
    assert len(loaded.records) == 1 and loaded.verify_chain()[0] is True
