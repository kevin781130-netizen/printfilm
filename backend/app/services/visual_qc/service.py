"""Visual QC 評估服務（KNIFE 05）：狀態機判定、候選排序、定向重拍建議與雙鎖檢查。

視覺 QC 獨立於 contract QC；雙鎖檢查只讀 identity 鎖（經 locked_revision 引用），
continuity 鎖（B）只讀引用 A 的鎖定，不另起第二套鎖。
"""
from __future__ import annotations

from app.services.visual_qc.contract import (
    DEFAULT_STYLE_PROFILE_CONFIG,
    RetakePlan,
    StyleProfileConfig,
    TargetedRetakeAction,
    VisualCandidate,
    VisualEvidence,
    VisualModelInfo,
    VisualSample,
    VisualStyle,
    VisualVerdict,
    VisualVerdictStatus,
)
from app.services.drama.character_identity import locked_revision


def double_lock_issues(
    *,
    identity_state: dict | None,
    continuity_locks: dict | None,
    character_id: str | None = None,
    look_id: str | None = None,
    look_revision: int | None = None,
) -> list[str]:
    """檢查雙鎖一致：A 為身份鎖（經 locked_revision 引用），B 只讀引用 A 的鎖定。"""
    issues: list[str] = []
    locked: int | None = None
    if look_id is not None:
        locked = locked_revision(identity_state, look_id) if identity_state is not None else None
        if locked is None:
            issues.append(f"identity lock missing for look {look_id}")
        elif look_revision is not None and look_revision != locked:
            issues.append(f"look {look_id} bound at revision {look_revision} but identity lock is {locked}")
    if character_id is not None:
        continuity_rev = (continuity_locks or {}).get(character_id)
        if continuity_rev is None:
            issues.append(f"continuity lock missing for character {character_id}")
        elif locked is not None and continuity_rev != locked:
            issues.append(f"continuity lock {continuity_rev} for character {character_id} disagrees with identity lock {locked}")
    return issues


def evaluate_visual_verdict(
    *,
    style: VisualStyle,
    samples: list[VisualSample] | None = None,
    model: VisualModelInfo | None = None,
    profile_config: StyleProfileConfig | None = None,
    lock_issues: list[str] | None = None,
) -> VisualVerdict:
    """依樣本分數、模型 evidence 與 style profile 閾值計算視覺 verdict。"""
    profile = (profile_config or DEFAULT_STYLE_PROFILE_CONFIG).for_style(style)
    if lock_issues:
        return VisualVerdict(status=VisualVerdictStatus.BLOCKED, style=style, lock_issues=list(lock_issues))
    if model is None or not samples:
        return VisualVerdict(status=VisualVerdictStatus.NOT_RUN, style=style)
    dimensions: set[str] = set(profile.dimension_thresholds)
    for sample in samples:
        dimensions.update(sample.sub_scores)
    sub_scores: dict[str, float] = {}
    failed: list[str] = []
    undecided: list[str] = []
    for dimension in sorted(dimensions):
        values = [sample.sub_scores.get(dimension) for sample in samples]
        if any(value is None for value in values):
            undecided.append(dimension)
            continue
        score = min(value for value in values if value is not None)
        sub_scores[dimension] = score
        if not profile.meets_dimension(dimension, score):
            failed.append(dimension)
    reasons: list[str] = []
    if failed:
        for dimension in failed:
            threshold = profile.dimension_thresholds[dimension]
            reasons.append(f"{dimension}: min score {sub_scores[dimension]} < threshold {threshold}")
    if undecided:
        for dimension in undecided:
            missing_ids = [sample.sample_id for sample in samples if dimension not in sample.sub_scores]
            reasons.append(f"{dimension}: missing score in {', '.join(missing_ids)}")
    if failed:
        status = VisualVerdictStatus.FAIL
    elif undecided:
        status = VisualVerdictStatus.REVIEW_REQUIRED
    elif model.confidence < profile.pass_threshold:
        status = VisualVerdictStatus.FAIL
        reasons.append(f"confidence {model.confidence} < pass_threshold {profile.pass_threshold}")
    else:
        status = VisualVerdictStatus.PASS
    evidence = VisualEvidence(
        model_id=model.model_id,
        model_version=model.model_version,
        confidence=model.confidence,
        sub_scores=sub_scores,
        reasons=reasons,
        style_profile=profile,
    )
    return VisualVerdict(
        status=status,
        style=style,
        evidence=evidence,
        sample_ids=[sample.sample_id for sample in samples],
    )


def evaluate_visual_qc(
    *,
    identity_state: dict | None,
    continuity_locks: dict | None,
    style: VisualStyle,
    samples: list[VisualSample] | None = None,
    model: VisualModelInfo | None = None,
    profile_config: StyleProfileConfig | None = None,
    character_id: str | None = None,
    look_id: str | None = None,
    look_revision: int | None = None,
) -> VisualVerdict:
    """evaluate_visual_verdict 加上雙鎖檢查；雙鎖不符時 BLOCKED。"""
    issues = double_lock_issues(
        identity_state=identity_state,
        continuity_locks=continuity_locks,
        character_id=character_id,
        look_id=look_id,
        look_revision=look_revision,
    )
    return evaluate_visual_verdict(
        style=style,
        samples=samples,
        model=model,
        profile_config=profile_config,
        lock_issues=issues,
    )


def rank_candidates(
    candidates: list[VisualCandidate],
    *,
    style: VisualStyle | None = None,
) -> list[VisualCandidate]:
    """依 confidence 降序排序；信心相同按 candidate_id 穩定排序；保留所有候選（不過濾）。"""
    pool = list(candidates)
    if style is not None:
        pool = [candidate for candidate in pool if candidate.style is style]
    return sorted(pool, key=lambda candidate: (-candidate.confidence, candidate.candidate_id))


def recommend_targeted_retake(
    verdict: VisualVerdict,
    *,
    samples: list[VisualSample] | None = None,
) -> RetakePlan:
    """依 verdict 輸出定向重拍建議：只列出有失敗維度的 target，避免盲目全重跑。"""
    if verdict.status == VisualVerdictStatus.PASS:
        return RetakePlan(status=VisualVerdictStatus.PASS, actions=[], note="已通過，不需重拍。")
    if verdict.status in (VisualVerdictStatus.NOT_RUN, VisualVerdictStatus.BLOCKED):
        return RetakePlan(
            status=verdict.status,
            actions=[],
            note="模型未執行或雙鎖不符，不建議重拍。",
        )
    if samples is None:
        # 未提供樣本：以 verdict.sample_ids 推導 target；FAIL 時無法細分，列出全部 failed_dimensions。
        samples = [VisualSample(sample_id=sample_id) for sample_id in verdict.sample_ids]
        have_samples = False
    else:
        have_samples = True
    dimension_universe: set[str] = set()
    failed_dimensions: set[str] = set()
    evidence = verdict.evidence
    profile = evidence.style_profile if evidence is not None else None
    if evidence is not None:
        dimension_universe.update(evidence.sub_scores)
        if profile is not None:
            dimension_universe.update(profile.dimension_thresholds)
            for dimension, score in evidence.sub_scores.items():
                if not profile.meets_dimension(dimension, score):
                    failed_dimensions.add(dimension)
    actions: list[TargetedRetakeAction] = []
    for sample in samples:
        if verdict.status == VisualVerdictStatus.FAIL:
            sample_failed: list[str] = []
            if have_samples:
                for dimension in sorted(failed_dimensions):
                    if dimension in sample.sub_scores and (profile is None or not profile.meets_dimension(dimension, sample.sub_scores[dimension])):
                        sample_failed.append(dimension)
                if failed_dimensions and not sample_failed:
                    continue
            else:
                sample_failed = sorted(failed_dimensions)
            actions.append(
                TargetedRetakeAction(target_id=sample.sample_id, failed_dimensions=sample_failed, action="targeted_retake")
            )
        else:
            undecided = [dimension for dimension in sorted(dimension_universe) if dimension not in sample.sub_scores]
            if undecided:
                actions.append(
                    TargetedRetakeAction(target_id=sample.sample_id, failed_dimensions=undecided, action="manual_review")
                )
    if verdict.status == VisualVerdictStatus.FAIL:
        note = "FAIL：只重拍 failed_dimensions 標示的 target；信心不足時列全部 sample target。"
    else:
        note = "REVIEW_REQUIRED：只列出未判定維度的 target，需人工確認。"
    return RetakePlan(status=verdict.status, actions=actions, note=note)
