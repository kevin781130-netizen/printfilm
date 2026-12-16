"""KNIFE 05 Visual QC 單元測試（Mock / 無 DB；真實 GPU / 視覺模型實測為 NOT_RUN）。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.services.visual_qc import service
from app.services.visual_qc.contract import (
    DEFAULT_STYLE_PROFILE_CONFIG,
    StyleProfileConfig,
    StyleThresholds,
    VisualCandidate,
    VisualEvidence,
    VisualModelInfo,
    VisualSample,
    VisualStyle,
    VisualVerdict,
    VisualVerdictStatus,
)

REAL = VisualStyle.REALISTIC
ANIME = VisualStyle.ANIME

IDENTITY_STATE = {"looks": {"look-1": [{"status": "LOCKED", "look_revision": 7}]}}


def good_sub_scores(**overrides) -> dict:
    sub = {"identity": 0.95, "pose": 0.9, "style_match": 0.92}
    sub.update(overrides)
    return sub


def model_info(confidence: float = 0.95) -> VisualModelInfo:
    return VisualModelInfo(model_id="mock-model", model_version="v1", confidence=confidence)


def make_evidence(sub_scores, confidence: float = 0.95, style: VisualStyle = REAL) -> VisualEvidence:
    return VisualEvidence(
        model_id="mock-model",
        model_version="v1",
        confidence=confidence,
        sub_scores=sub_scores,
        reasons=[],
        style_profile=DEFAULT_STYLE_PROFILE_CONFIG.for_style(style),
    )


def test_status_enum_values():
    assert {s.value for s in VisualVerdictStatus} == {"PASS", "FAIL", "REVIEW_REQUIRED", "NOT_RUN", "BLOCKED"}


def test_style_thresholds_are_independent_per_style():
    assert DEFAULT_STYLE_PROFILE_CONFIG.realistic.pass_threshold != DEFAULT_STYLE_PROFILE_CONFIG.anime.pass_threshold
    assert DEFAULT_STYLE_PROFILE_CONFIG.realistic.dimension_thresholds["identity"] != DEFAULT_STYLE_PROFILE_CONFIG.anime.dimension_thresholds["identity"]
    assert DEFAULT_STYLE_PROFILE_CONFIG.for_style(REAL).style is REAL
    assert DEFAULT_STYLE_PROFILE_CONFIG.for_style(ANIME).style is ANIME


def test_visual_evidence_requires_all_fields():
    with pytest.raises(ValidationError):
        VisualEvidence(model_id="m", confidence=0.9, sub_scores={}, reasons=[], style_profile=DEFAULT_STYLE_PROFILE_CONFIG.for_style(REAL))


def test_pass_verdict_requires_evidence():
    with pytest.raises(ValidationError):
        VisualVerdict(status=VisualVerdictStatus.PASS, style=REAL)


def test_fail_verdict_requires_evidence():
    with pytest.raises(ValidationError):
        VisualVerdict(status=VisualVerdictStatus.FAIL, style=REAL)


def test_not_run_verdict_must_not_carry_evidence():
    with pytest.raises(ValidationError):
        VisualVerdict(status=VisualVerdictStatus.NOT_RUN, style=REAL, evidence=make_evidence({"identity": 0.9}))


def test_pass_hard_gate_missing_dimension():
    ev = make_evidence({"identity": 0.95, "style_match": 0.92})  # pose 缺分數
    with pytest.raises(ValidationError):
        VisualVerdict(status=VisualVerdictStatus.PASS, style=REAL, evidence=ev)


def test_pass_hard_gate_low_dimension_score():
    ev = make_evidence({"identity": 0.5, "pose": 0.9, "style_match": 0.92})
    with pytest.raises(ValidationError):
        VisualVerdict(status=VisualVerdictStatus.PASS, style=REAL, evidence=ev)


def test_pass_hard_gate_low_confidence():
    ev = make_evidence({"identity": 0.95, "pose": 0.9, "style_match": 0.92}, confidence=0.5)
    with pytest.raises(ValidationError):
        VisualVerdict(status=VisualVerdictStatus.PASS, style=REAL, evidence=ev)


def test_evaluate_not_run_without_model():
    v = service.evaluate_visual_verdict(style=REAL, samples=[VisualSample(sample_id="s1", sub_scores=good_sub_scores())])
    assert v.status is VisualVerdictStatus.NOT_RUN
    assert v.evidence is None


def test_evaluate_not_run_without_samples():
    v = service.evaluate_visual_verdict(style=REAL, model=model_info())
    assert v.status is VisualVerdictStatus.NOT_RUN
    assert v.evidence is None


def test_evaluate_blocked_on_lock_issues():
    v = service.evaluate_visual_verdict(
        style=REAL,
        samples=[VisualSample(sample_id="s1", sub_scores=good_sub_scores())],
        model=model_info(),
        lock_issues=["identity lock missing for look look-1"],
    )
    assert v.status is VisualVerdictStatus.BLOCKED
    assert v.evidence is None
    assert v.lock_issues == ["identity lock missing for look look-1"]


def test_evaluate_pass_takes_min_across_samples():
    samples = [
        VisualSample(sample_id="s1", sub_scores=good_sub_scores()),
        VisualSample(sample_id="s2", sub_scores=good_sub_scores(**{"identity": 0.93, "pose": 0.87})),
    ]
    v = service.evaluate_visual_verdict(style=REAL, samples=samples, model=model_info())
    assert v.status is VisualVerdictStatus.PASS
    assert v.evidence is not None
    assert v.evidence.sub_scores == {"identity": 0.93, "pose": 0.87, "style_match": 0.92}
    assert v.sample_ids == ["s1", "s2"]


def test_evaluate_fail_names_failed_dimension():
    samples = [VisualSample(sample_id="s1", sub_scores=good_sub_scores(**{"identity": 0.5}))]
    v = service.evaluate_visual_verdict(style=REAL, samples=samples, model=model_info())
    assert v.status is VisualVerdictStatus.FAIL
    assert v.evidence is not None
    assert any("identity" in reason for reason in v.evidence.reasons)
    assert any("0.5" in reason for reason in v.evidence.reasons)


def test_evaluate_review_required_when_dimension_missing():
    samples = [VisualSample(sample_id="s1", sub_scores={"identity": 0.95, "style_match": 0.92})]
    v = service.evaluate_visual_verdict(style=REAL, samples=samples, model=model_info())
    assert v.status is VisualVerdictStatus.REVIEW_REQUIRED
    assert v.evidence is not None
    assert any("pose" in reason for reason in v.evidence.reasons)


def test_evaluate_fail_on_low_confidence():
    samples = [VisualSample(sample_id="s1", sub_scores=good_sub_scores())]
    v = service.evaluate_visual_verdict(style=REAL, samples=samples, model=model_info(confidence=0.5))
    assert v.status is VisualVerdictStatus.FAIL
    assert v.evidence is not None
    assert any("confidence" in reason for reason in v.evidence.reasons)


def test_evaluate_uses_custom_style_profile_config():
    strict = StyleProfileConfig(
        realistic=StyleThresholds(style=REAL, pass_threshold=0.99, dimension_thresholds={"identity": 0.99, "pose": 0.99, "style_match": 0.99}),
        anime=StyleThresholds(style=ANIME, pass_threshold=0.99, dimension_thresholds={"identity": 0.99, "pose": 0.99, "style_match": 0.99}),
    )
    samples = [VisualSample(sample_id="s1", sub_scores=good_sub_scores())]
    v = service.evaluate_visual_verdict(style=REAL, samples=samples, model=model_info(), profile_config=strict)
    assert v.status is VisualVerdictStatus.FAIL


def test_double_lock_issues_consistent():
    issues = service.double_lock_issues(
        identity_state=IDENTITY_STATE,
        continuity_locks={"char-1": 7},
        character_id="char-1",
        look_id="look-1",
        look_revision=7,
    )
    assert issues == []


def test_double_lock_issues_look_revision_mismatch():
    issues = service.double_lock_issues(identity_state=IDENTITY_STATE, continuity_locks=None, look_id="look-1", look_revision=8)
    assert len(issues) == 1
    assert "look-1" in issues[0]


def test_double_lock_issues_missing_identity_lock():
    issues = service.double_lock_issues(identity_state={"looks": {}}, continuity_locks=None, look_id="look-x", look_revision=3)
    assert issues == ["identity lock missing for look look-x"]


def test_double_lock_issues_continuity_disagrees():
    issues = service.double_lock_issues(
        identity_state=IDENTITY_STATE,
        continuity_locks={"char-1": 5},
        character_id="char-1",
        look_id="look-1",
        look_revision=7,
    )
    assert len(issues) == 1
    assert "disagrees" in issues[0]


def test_double_lock_issues_missing_continuity_lock():
    issues = service.double_lock_issues(
        identity_state=IDENTITY_STATE,
        continuity_locks={},
        character_id="char-1",
        look_id="look-1",
        look_revision=7,
    )
    assert issues == ["continuity lock missing for character char-1"]


def test_evaluate_qc_blocked_by_lock_mismatch():
    v = service.evaluate_visual_qc(
        identity_state=IDENTITY_STATE,
        continuity_locks={"char-1": 5},
        style=REAL,
        samples=[VisualSample(sample_id="s1", sub_scores=good_sub_scores())],
        model=model_info(),
        character_id="char-1",
        look_id="look-1",
        look_revision=7,
    )
    assert v.status is VisualVerdictStatus.BLOCKED
    assert v.evidence is None
    assert any("disagrees" in issue for issue in v.lock_issues)


def test_evaluate_qc_pass_with_matching_locks():
    v = service.evaluate_visual_qc(
        identity_state=IDENTITY_STATE,
        continuity_locks={"char-1": 7},
        style=REAL,
        samples=[VisualSample(sample_id="s1", sub_scores=good_sub_scores())],
        model=model_info(),
        character_id="char-1",
        look_id="look-1",
        look_revision=7,
    )
    assert v.status is VisualVerdictStatus.PASS


def test_rank_candidates_orders_by_confidence_then_id():
    c1 = VisualCandidate(candidate_id="c1", target_id="t1", style=REAL, confidence=0.5, sub_scores={})
    c2 = VisualCandidate(candidate_id="c2", target_id="t2", style=REAL, confidence=0.9, sub_scores={})
    c3 = VisualCandidate(candidate_id="c3", target_id="t3", style=REAL, confidence=0.9, sub_scores={})
    ranked = service.rank_candidates([c1, c2, c3])
    assert [c.candidate_id for c in ranked] == ["c2", "c3", "c1"]


def test_rank_candidates_filters_by_style():
    anime_c = VisualCandidate(candidate_id="a1", style=ANIME, confidence=0.99, sub_scores={})
    real_c = VisualCandidate(candidate_id="r1", style=REAL, confidence=0.5, sub_scores={})
    ranked = service.rank_candidates([anime_c, real_c], style=REAL)
    assert [c.candidate_id for c in ranked] == ["r1"]


def test_recommend_targeted_retake_fail_only_failed_target():
    samples = [
        VisualSample(sample_id="s1", sub_scores=good_sub_scores(**{"identity": 0.5})),
        VisualSample(sample_id="s2", sub_scores=good_sub_scores()),
    ]
    v = service.evaluate_visual_verdict(style=REAL, samples=samples, model=model_info())
    assert v.status is VisualVerdictStatus.FAIL
    plan = service.recommend_targeted_retake(v, samples=samples)
    assert plan.status is VisualVerdictStatus.FAIL
    assert len(plan.actions) == 1
    assert plan.actions[0].target_id == "s1"
    assert plan.actions[0].failed_dimensions == ["identity"]
    assert plan.actions[0].action == "targeted_retake"


def test_recommend_targeted_retake_fail_without_samples():
    samples = [VisualSample(sample_id="s1", sub_scores=good_sub_scores(**{"identity": 0.5}))]
    v = service.evaluate_visual_verdict(style=REAL, samples=samples, model=model_info())
    plan = service.recommend_targeted_retake(v)
    assert [a.target_id for a in plan.actions] == ["s1"]
    assert plan.actions[0].failed_dimensions == ["identity"]


def test_recommend_targeted_retake_review_required():
    samples = [VisualSample(sample_id="s1", sub_scores={"identity": 0.95, "style_match": 0.92})]
    v = service.evaluate_visual_verdict(style=REAL, samples=samples, model=model_info())
    assert v.status is VisualVerdictStatus.REVIEW_REQUIRED
    plan = service.recommend_targeted_retake(v, samples=samples)
    assert plan.status is VisualVerdictStatus.REVIEW_REQUIRED
    assert len(plan.actions) == 1
    assert plan.actions[0].target_id == "s1"
    assert plan.actions[0].failed_dimensions == ["pose"]
    assert plan.actions[0].action == "manual_review"


def test_recommend_targeted_retake_pass_no_actions():
    samples = [VisualSample(sample_id="s1", sub_scores=good_sub_scores())]
    v = service.evaluate_visual_verdict(style=REAL, samples=samples, model=model_info())
    plan = service.recommend_targeted_retake(v, samples=samples)
    assert plan.actions == []


def test_recommend_targeted_retake_not_run_no_actions():
    v = service.evaluate_visual_verdict(style=REAL, samples=[VisualSample(sample_id="s1", sub_scores=good_sub_scores())])
    plan = service.recommend_targeted_retake(v, samples=[VisualSample(sample_id="s1", sub_scores=good_sub_scores())])
    assert plan.actions == []
    assert plan.status is VisualVerdictStatus.NOT_RUN
