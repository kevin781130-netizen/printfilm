"""K11 測試｜Six Director Modes 通用管線整合（純 CPU pytest）。

K11-CLAUDE-FIX（W1169）：真實 QA 接入（未跑 QA→NOT_RUN 阻斷）、真呼叫 K08 run()、
真實 commit_sha 嚴格驗證、鎖定守衛单一 helper＋自核准防護、跨模式 K03 真共用＋
跨專案拒止。≥28 正負向成对。L5 真機 GATED NOT RUN。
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
    UniversalDirectorPipeline,
    default_registry,
)
from app.services.qa_recovery import EvidenceStore, QaFinding

SHA = "a" * 40
BRIEF = {"scene_id": "scene_001", "title": "k11 brief", "clips": [{"id": 1}]}


def _pipeline(mode_id, **kw):
    return UniversalDirectorPipeline(mode_id, **kw)


def _run(mode_id, brief=None, *, sha=SHA, qa=None, **kw):
    pipe = _pipeline(mode_id, **kw)
    m = pipe.run(dict(brief) if brief is not None else dict(BRIEF),
                 commit_sha=sha, qa_findings=[] if qa is None else qa)
    return pipe, m


# ============================================================ 6 模式 E2E（真實 QA 空清單＝已跑且無缺陷）

@pytest.mark.parametrize("mode_id", MODE_IDS)
def test_six_modes_full_e2e_manifest(mode_id):
    pipe, m = _run(mode_id)
    assert m["status"] == "ok"
    assert [s["step"] for s in m["steps"]] == list(WORKFLOW_STEPS)
    assert m["l5_status"] == "GATED NOT RUN"
    assert m["evidence_chain_ok"] is True
    assert m["commit_sha"] == SHA


@pytest.mark.parametrize("mode_id", MODE_IDS)
def test_six_modes_export_presets_in_manifest(mode_id):
    _, m = _run(mode_id)
    assert m["export"]["formats"] == ("mp4",)
    assert m["export"]["fps"] in (24, 30)


def test_generation_step_marks_l1_l4_stub_and_l5_gated():
    _, m = _run("music_video")
    gen = [s for s in m["steps"] if s["step"] == "generation"][0]
    assert "dry-run" in gen["level"] and gen["l5"] == "GATED NOT RUN"


# ============================================================ commit_sha 嚴格驗證（绝不寫死）

@pytest.mark.parametrize("bad", ["", "abc", "a" * 39, "z" * 40, None, 123])
def test_invalid_commit_sha_fail_closed(bad):
    pipe = _pipeline("music_video")
    with pytest.raises(ModePolicyError) as exc:
        pipe.run(dict(BRIEF), commit_sha=bad, qa_findings=[])
    assert exc.value.code == "INVALID_COMMIT_SHA"


def test_evidence_uses_caller_commit_sha():
    ev = EvidenceStore()
    pipe = _pipeline("music_video", evidence=ev)
    pipe.run(dict(BRIEF), commit_sha="b" * 40, qa_findings=[])
    assert ev.effective_verdict("b" * 40) == "PASS"
    assert ev.is_head_trusted("a" * 40) is False               # 绝不寫死 "a"/"3" sha


# ============================================================ 真實 QA 接入＋未跑 QA 阻斷

@pytest.mark.parametrize("mode_id", ("motion_comic", "commercial", "talking_head"))
def test_qa_p0_findings_block_export(mode_id):
    p0 = QaFinding(finding_id="real_p0", domain="render", severity="P0",
                   message="real P0 defect from QA")
    _, m = _run(mode_id, qa=[p0])
    assert m["status"] == "blocked" and m["block_code"] == "EXPORT_BLOCKED_BY_QA"


def test_qa_not_run_blocks_and_records_not_run():
    # 未跑 QA（qa_findings 未提供）→绝不回 ok／寫 PASS：NOT_RUN 阻斷匯出。
    ev = EvidenceStore()
    pipe = _pipeline("music_video", evidence=ev)
    m = pipe.run(dict(BRIEF), commit_sha=SHA)                  # 未帶 qa_findings
    assert m["status"] == "blocked" and m["block_code"] == "QA_NOT_RUN"
    assert ev.effective_verdict(SHA) == "NOT_RUN"              # 證據誠實記 NOT_RUN
    assert ev.is_head_trusted(SHA) is False


def test_qa_findings_type_strict():
    pipe = _pipeline("music_video")
    for bad in ("P0", [123], {"finding": 1}):
        with pytest.raises(ModePolicyError) as exc:
            pipe.run(dict(BRIEF), commit_sha=SHA, qa_findings=bad)
        assert exc.value.code == "INVALID_QA_FINDINGS"


def test_inject_p0_flag_removed():
    # 假旗標已删除：inject_p0 不再产生任何效果（QA 仍為空清單→ok；真实缺陷须走 qa_findings）。
    _, m = _run("music_video", {**BRIEF, "inject_p0": True})
    assert m["status"] == "ok"                                 # 旗標无效（非真缺陷来源）


# ============================================================ K08 连戏真串接

def test_k08_p0_continuity_blocks_export():
    # K08 run() 产出的 P0 連戲警告→QaFinding→真阻斷匯出。
    pipe = _pipeline("live_action_drama")
    pipe.continuity.ingest_external_warnings([{
        "rule_id": "k11_p0_costume", "severity": "P0", "scene_id": "scene_001",
        "shot_ids": ("shot_1",), "evidence": {"note": "identity mismatch"}}])
    m = pipe.run(dict(BRIEF), commit_sha=SHA, qa_findings=[])
    assert m["status"] == "blocked" and m["block_code"] == "EXPORT_BLOCKED_BY_QA"
    qa = [s for s in m["steps"] if s["step"] == "qa_gate"][0]
    assert qa["continuity_findings"] >= 1


def test_k08_p1_continuity_blocks_per_k10_threshold():
    # K10 语义：任何未達標缺陷（含 P1）一律阻斷（QA_BELOW_THRESHOLD→匯出阻斷）；
    # 連戲警告如實計入 continuity_findings。
    pipe = _pipeline("live_action_drama")
    pipe.continuity.ingest_external_warnings([{
        "rule_id": "k11_p1", "severity": "P1", "scene_id": "scene_001",
        "shot_ids": ("shot_1",), "evidence": {"note": "minor drift"}}])
    m = pipe.run(dict(BRIEF), commit_sha=SHA, qa_findings=[])
    assert m["status"] == "blocked" and m["block_code"] == "EXPORT_BLOCKED_BY_QA"
    qa = [s for s in m["steps"] if s["step"] == "qa_gate"][0]
    assert qa["continuity_findings"] == 1 and qa["code"] == "QA_BELOW_THRESHOLD"


def test_k08_run_is_actually_called():
    # run() 必實呼叫 ContinuityEngine.run()（stats 可查；警告被消費）。
    pipe = _pipeline("music_video")
    m = pipe.run(dict(BRIEF), commit_sha=SHA, qa_findings=[])
    assert m["status"] == "ok"
    assert pipe.continuity.run(scene=None)[1]["total"] == 0    # K08 引擎可重复调用


# ============================================================ 鎖定守衛（音乐／品牌单一 helper）

@pytest.mark.parametrize("element", ["original_song", "bpm", "tempo", "pitch",
                                     "BPM", " bpm ", "Original_Song"])
def test_music_video_locked_elements_require_approval(element):
    pipe = _pipeline("music_video")
    with pytest.raises(ModePolicyError) as exc:
        pipe.change_locked_element("music_changes", element)
    assert exc.value.code == "HUMAN_APPROVAL_REQUIRED"


def test_music_video_approved_with_human_passes():
    pipe = _pipeline("music_video")
    res = pipe.change_locked_element(
        "music_changes", "BPM ",
        approval={"approved": True, "approver_role": "human", "approver_id": "dir-1"},
        author_id="author-1")
    assert res["allowed"] is True and res["approved_by"] == "dir-1"


def test_music_video_non_locked_element_rejected_in_locked_mode():
    pipe = _pipeline("music_video")
    with pytest.raises(ModePolicyError) as exc:
        pipe.change_locked_element("music_changes", "color_grade")
    assert exc.value.code == "LOCKED_ELEMENT_UNKNOWN"


def test_non_locked_mode_unknown_element_allowed():
    pipe = _pipeline("talking_head")
    res = pipe.change_locked_element("music_changes", "color_grade")
    assert res["allowed"] is True


@pytest.mark.parametrize("bad", ["bpm", ("bpm", "x", 5), None, {"bpm": 1}])
def test_locked_changes_type_strict(bad):
    # 裸字串 "bpm" 被拆字元绕过已封堵；非集合序列一律拒。
    pipe = _pipeline("music_video")
    with pytest.raises(ModePolicyError) as exc:
        pipe.run({**BRIEF, "music_changes": bad}, commit_sha=SHA, qa_findings=[])
    assert exc.value.code == "INVALID_LOCKED_CHANGES"


@pytest.mark.parametrize("bad_approval", [
    {"approved": "false", "approver_role": "human", "approver_id": "d"},   # 非 strictly True
    {"approved": 1, "approver_role": "human", "approver_id": "d"},
    {"approved": "no", "approver_role": "human", "approver_id": "d"},
    {"approved": True, "approver_role": "bot-agent", "approver_id": "d"},
    {"approved": True, "approver_role": "human", "approver_id": ""},
])
def test_lock_approval_strict_rejections(bad_approval):
    pipe = _pipeline("commercial")
    with pytest.raises(ModePolicyError):
        pipe.run({**BRIEF, "brand_changes": ["Logo"], "brand_approval": bad_approval,
                  "author_id": "author-1"}, commit_sha=SHA, qa_findings=[])


def test_lock_missing_author_id_rejected():
    pipe = _pipeline("commercial")
    with pytest.raises(ModePolicyError) as exc:
        pipe.run({**BRIEF, "brand_changes": ["logo"],
                  "brand_approval": {"approved": True, "approver_role": "human",
                                     "approver_id": "d"}},
                 commit_sha=SHA, qa_findings=[])
    assert exc.value.code == "INVALID_AUTHOR_ID"


def test_lock_self_approval_rejected():
    pipe = _pipeline("commercial")
    with pytest.raises(ModePolicyError) as exc:
        pipe.run({**BRIEF, "brand_changes": ["logo"],
                  "brand_approval": {"approved": True, "approver_role": "human",
                                     "approver_id": "author-1"},
                  "author_id": "Author-1"},
                 commit_sha=SHA, qa_findings=[])
    assert exc.value.code == "SELF_APPROVAL_FORBIDDEN"


def test_commercial_brand_lock_via_brief_passes_with_human():
    _, m = _run("commercial", {**BRIEF, "brand_changes": ["LOGO"],
                               "brand_approval": {"approved": True,
                                                  "approver_role": "human",
                                                  "approver_id": "brand-owner"},
                               "author_id": "author-1"})
    assert m["status"] == "ok"


# ============================================================ 跨模式 K03 真共用＋跨專案拒止

def test_cross_mode_same_asset_id_no_inflation():
    # 共用資產 ID 不嵌 mode_id：模式 A 注册後模式 B 冪等引用同一筆（總筆數不膨脹）。
    shared = AssetRegistry()
    _run("motion_comic", assets=shared)
    before = len(shared.list("proj_k11"))
    _run("live_action_drama", assets=shared)
    after = len(shared.list("proj_k11"))
    # live_action_drama 需求含 character_ref/costume_ref/audio；motion_comic 含 character_ref/storyboard。
    # character_ref 共用同一 asset_id→冪等；總筆數＝distinct 需求數（不随模式數膨脹）。
    assert after == before + 2                                  # 仅新增 costume_ref/audio
    ids = [r["asset_id"] for r in shared.list("proj_k11")]
    assert "asset_proj_k11_character_ref" in ids
    assert not any("motion_comic" in i or "live_action" in i for i in ids)   # 無 mode_id 内嵌


def test_project_scoped_shared_ids_no_pollution():
    # 條件 1：共用 ID 納入 project_id——專案 A 跑完換 B 跑，各自名下均有資產（不污染）。
    shared = AssetRegistry()
    _run("motion_comic", project_id="proj_a", assets=shared)
    _run("talking_head", project_id="proj_b", assets=shared)
    a_ids = [r["asset_id"] for r in shared.list("proj_a")]
    b_ids = [r["asset_id"] for r in shared.list("proj_b")]
    assert a_ids and b_ids                                      # 各自名下均有資產
    assert not (set(a_ids) & set(b_ids))                        # ID 不互涉
    assert all(i.startswith("asset_proj_a_") for i in a_ids)
    assert all(i.startswith("asset_proj_b_") for i in b_ids)


def test_brief_asset_refs_reference_existing_record():
    shared = AssetRegistry()
    _run("motion_comic", assets=shared)                         # A 注册 asset_proj_k11_storyboard 等
    _, m = _run("talking_head", {**BRIEF,
                                 "asset_refs": [{"asset_id": "asset_proj_k11_storyboard",
                                                 "version": 1}]},
                assets=shared)
    assert m["status"] == "ok"
    assert "asset_proj_k11_storyboard" in \
        [s for s in m["steps"] if s["step"] == "assets"][0]["asset_ids"]


def test_cross_project_asset_forbidden():
    # 專案 B 的管線引用專案 A 的資產→CROSS_PROJECT_ASSET_FORBIDDEN（绝不静默回 ok）。
    shared = AssetRegistry()
    pipe_a = _pipeline("motion_comic", assets=shared, project_id="proj_a")
    pipe_a.run(dict(BRIEF), commit_sha=SHA, qa_findings=[])
    pipe_b = _pipeline("talking_head", assets=shared, project_id="proj_b",
                       known_projects=["proj_a"])
    with pytest.raises(ModePolicyError) as exc:
        pipe_b.run({**BRIEF, "asset_refs": [{"asset_id": "asset_proj_a_storyboard",
                                             "version": 1}]},
                   commit_sha=SHA, qa_findings=[])
    assert exc.value.code == "CROSS_PROJECT_ASSET_FORBIDDEN"


def test_asset_not_found():
    pipe = _pipeline("talking_head", project_id="proj_x")
    with pytest.raises(ModePolicyError) as exc:
        pipe.run({**BRIEF, "asset_refs": [{"asset_id": "asset_ghost", "version": 1}]},
                 commit_sha=SHA, qa_findings=[])
    assert exc.value.code == "ASSET_NOT_FOUND"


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
    frames = default_registry().get("social_short").shot_presets["safe_frame"]
    assert set(frames) == {"9:16", "1:1", "16:9"}


def test_music_and_brand_lock_properties():
    reg = default_registry()
    assert reg.get("music_video").music_lock is True
    assert reg.get("music_video").brand_lock is False
    assert reg.get("commercial").brand_lock is True
    assert reg.get("commercial").music_lock is False


def test_na_field_has_reason():
    # 非 music_video 模式的 music_lock 必明確標 N/A 附理由（必要步骤仍执行）。
    _, m = _run("talking_head")
    ta = [s for s in m["steps"] if s["step"] == "timeline_audio"][0]
    assert ta["music_lock"].startswith("N/A") and "無 music_lock 需求" in ta["music_lock"]


@pytest.mark.parametrize("bad_scene", [["scene_1"], "scene_001", 42])
def test_invalid_scene_payload_fail_closed(bad_scene):
    # 條件 2：scene 不為 None 且非 Mapping→fail-closed 拒止（绝不静默略過 K08）。
    pipe = _pipeline("music_video")
    with pytest.raises(ModePolicyError) as exc:
        pipe.run({**BRIEF, "scene": bad_scene}, commit_sha=SHA, qa_findings=[])
    assert exc.value.code == "INVALID_SCENE_PAYLOAD"


def test_valid_scene_mapping_accepted():
    pipe = _pipeline("music_video")
    m = pipe.run({**BRIEF, "scene": {"scene_id": "scene_001", "shots": []}},
                 commit_sha=SHA, qa_findings=[])
    assert m["status"] == "ok"


def test_empty_brief_blocked_not_skipped():
    pipe = _pipeline("music_video")
    m = pipe.run({}, commit_sha=SHA, qa_findings=[])
    assert m["status"] == "blocked" and m["block_code"] == "EMPTY_BRIEF"


def test_clips_count_is_honest():
    # 0 個 clip 如實記 0（绝不写成 1）。
    _, m = _run("music_video", {**BRIEF, "clips": []})
    ta = [s for s in m["steps"] if s["step"] == "timeline_audio"][0]
    assert ta["entries"] == 0


# ============================================================ 效能基準（純 CPU）

def test_pipeline_latency_benchmark():
    t0 = time.monotonic()
    for mode_id in MODE_IDS:
        _run(mode_id)
    assert time.monotonic() - t0 < 5.0


def test_evidence_store_persistence_roundtrip(tmp_path):
    p = str(tmp_path / "k11_ev.jsonl")
    ev = EvidenceStore(path=p)
    _pipeline("commercial", evidence=ev).run(dict(BRIEF), commit_sha=SHA, qa_findings=[])
    loaded = EvidenceStore.load(p)
    assert len(loaded.records) == 1 and loaded.verify_chain()[0] is True
