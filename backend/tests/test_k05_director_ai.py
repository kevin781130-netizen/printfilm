"""K05-C：DirectorProposal 三態流、冪等、Bot 禁代核准、已核准／locked_fields 保護與連戲整合測試（L4）。"""
from __future__ import annotations

import pytest

from app.director_core.contract import DirectorMode, ShotContract
from app.director_core.director_ai import (
    DirectorAIError,
    DirectorProposalStore,
    ProposalState,
)


def _make_shot(
    *,
    shot_id: str = "S01",
    revision: int = 1,
    approval_state: str | None = "draft",
    locked_fields: list[str] | None = None,
) -> ShotContract:
    return ShotContract(
        shot_id=shot_id,
        project_id=1,
        director_mode=DirectorMode.live_action_drama,
        revision=revision,
        scene_id="SC1",
        approval_state=approval_state,
        locked_fields=list(locked_fields or []),
        camera={"shot_size": "medium"},
        blocking="Hero enters frame from left",
    )


def _sample_suggestions() -> list[dict]:
    return [
        {
            "field": "camera",
            "value": {"shot_size": "close_up", "movement": "dolly_in", "focal_mm": 50.0},
            "rationale": "Emphasize emotional reveal on dialogue turn",
            "confidence": 0.9,
        },
        {
            "field": "blocking",
            "value": "Hero steps into key light and pauses",
            "rationale": "Aligns blocking with closer framing",
            "confidence": 0.85,
        },
    ]


def test_propose_idempotent_replay_and_conflict():
    store = DirectorProposalStore()
    p1, replayed1 = store.propose(
        proposal_id="prop-001",
        target_shot_id="S01",
        source={"type": "script", "ref": "ep01_sc01"},
        suggestions=_sample_suggestions(),
        base_revision=1,
    )
    assert p1.approval_state == ProposalState.PROPOSED
    assert replayed1 is False

    # 同 proposal_id + 同 payload → 冪等回放
    p2, replayed2 = store.propose(
        proposal_id="prop-001",
        target_shot_id="S01",
        source={"ref": "ep01_sc01", "type": "script"},
        suggestions=_sample_suggestions(),
        base_revision=1,
    )
    assert replayed2 is True
    assert p2.payload_digest == p1.payload_digest

    # 同 proposal_id + 不同 payload → IDEMPOTENCY_KEY_REUSED
    with pytest.raises(DirectorAIError) as exc:
        store.propose(
            proposal_id="prop-001",
            target_shot_id="S01",
            source={"type": "script", "ref": "ep01_sc99"},
            suggestions=_sample_suggestions(),
            base_revision=1,
        )
    assert exc.value.code == "IDEMPOTENCY_KEY_REUSED"


def test_bot_approval_forbidden_and_human_approve_applies_atomically():
    store = DirectorProposalStore()
    shot = _make_shot(shot_id="S01", revision=1, approval_state="draft")
    store.propose(
        proposal_id="prop-002",
        target_shot_id="S01",
        source={"type": "scene", "ref": "SC1"},
        suggestions=_sample_suggestions(),
        base_revision=1,
    )

    # 未核准前原 shot 完全不動
    assert shot.revision == 1
    assert shot.camera is not None and shot.camera.shot_size.value == "medium"

    # Bot 嚴禁代核准
    for bad_type, bad_id in (("bot", "gemini-neon"), ("agent", "chief"), ("human", "   ")):
        with pytest.raises(DirectorAIError) as exc:
            store.approve_proposal(
                "prop-002",
                shot,
                reviewer_id=bad_id,
                reviewer_type=bad_type,
            )
        assert exc.value.code == "BOT_APPROVAL_FORBIDDEN"

    # 狀態仍為 proposed，未受污染
    assert store.get("prop-002").approval_state == ProposalState.PROPOSED

    # 人類明確核准 + 搭配 cinematography_rules 產出連戲檢查摘要
    approved, new_shot = store.approve_proposal(
        "prop-002",
        shot,
        reviewer_id="director_frankie",
        reviewer_type="human",
        decision_note="Approved closer framing for beat 2",
        previous_shot_for_continuity={"shot_id": "S00", "scene_id": "SC1", "axis_side": "left"},
        shot_pair_current={"shot_id": "S01", "scene_id": "SC1", "axis_side": "right"},
    )
    assert approved.approval_state == ProposalState.APPROVED
    assert approved.reviewer_id == "director_frankie"
    assert new_shot.revision == 2
    assert new_shot.camera is not None and new_shot.camera.shot_size.value == "close_up"
    assert new_shot.blocking == "Hero steps into key light and pauses"
    # 原 shot 不可變
    assert shot.revision == 1
    # 連戲檢查摘要抓到 AXIS_180
    assert any(v["code"] == "AXIS_180" for v in approved.continuity_summary)

    # 終態不可再轉移
    with pytest.raises(DirectorAIError) as exc_term:
        store.reject_proposal("prop-002", reviewer_id="director_frankie", reviewer_type="human")
    assert exc_term.value.code == "PROPOSAL_STATE_INVALID"


def test_reject_flow_is_terminal():
    store = DirectorProposalStore()
    shot = _make_shot(shot_id="S02", revision=1)
    store.propose(
        proposal_id="prop-003",
        target_shot_id="S02",
        source={"type": "script"},
        suggestions=_sample_suggestions(),
        base_revision=1,
    )
    rejected = store.reject_proposal(
        "prop-003",
        reviewer_id="director_frankie",
        reviewer_type="human",
        decision_note="Keep wide establishing shot",
    )
    assert rejected.approval_state == ProposalState.REJECTED
    with pytest.raises(DirectorAIError) as exc:
        store.approve_proposal("prop-003", shot, reviewer_id="director_frankie", reviewer_type="human")
    assert exc.value.code == "PROPOSAL_STATE_INVALID"


def test_approved_shot_and_locked_fields_protected():
    store = DirectorProposalStore()
    # 1) 已核准鏡頭不得被候選直接覆蓋
    approved_shot = _make_shot(shot_id="S03", revision=3, approval_state="approved")
    store.propose(
        proposal_id="prop-004",
        target_shot_id="S03",
        source={"type": "script"},
        suggestions=_sample_suggestions(),
        base_revision=3,
    )
    with pytest.raises(DirectorAIError) as exc_app:
        store.approve_proposal(
            "prop-004",
            approved_shot,
            reviewer_id="director_frankie",
            reviewer_type="human",
        )
    assert exc_app.value.code == "APPROVED_SHOT_PROTECTED"
    assert store.get("prop-004").approval_state == ProposalState.PROPOSED

    # 2) locked_fields 保護（原子性拒絕，不留半寫）
    locked_shot = _make_shot(shot_id="S04", revision=2, approval_state="draft", locked_fields=["blocking"])
    store.propose(
        proposal_id="prop-005",
        target_shot_id="S04",
        source={"type": "script"},
        suggestions=_sample_suggestions(),
        base_revision=2,
    )
    with pytest.raises(DirectorAIError) as exc_lock:
        store.approve_proposal(
            "prop-005",
            locked_shot,
            reviewer_id="director_frankie",
            reviewer_type="human",
        )
    assert exc_lock.value.code == "LOCKED_FIELD_PROTECTED"
    assert store.get("prop-005").approval_state == ProposalState.PROPOSED
    assert locked_shot.camera is not None and locked_shot.camera.shot_size.value == "medium"

    # 3) revision 競態 → REVISION_CONFLICT
    stale_shot = _make_shot(shot_id="S04", revision=9, approval_state="draft")
    with pytest.raises(DirectorAIError) as exc_rev:
        store.approve_proposal(
            "prop-005",
            stale_shot,
            reviewer_id="director_frankie",
            reviewer_type="human",
        )
    assert exc_rev.value.code == "REVISION_CONFLICT"
