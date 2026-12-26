"""K05-C｜DirectorProposal 候選建議與人工核准流（純 Python 標準庫＋消費 contract/cinematography_rules）。

設計原則：
- 候選建議僅存於候選區，未核准前絕不改動目標 `ShotContract`。
- 三態狀態機：`proposed -> approved | rejected`（終態不可逆轉）。
- `proposal_id` 冪等：同 `proposal_id`＋同 payload 回放；不同 payload 拒止 `IDEMPOTENCY_KEY_REUSED`。
- 硬性保護：
  - Bot 嚴禁代核准：必須 `reviewer_type == "human"` 且非空 `reviewer_id`，否則 `BOT_APPROVAL_FORBIDDEN`。
  - 已核准鏡頭保護：目標 `ShotContract.approval_state == "approved"` 一律拒止 `APPROVED_SHOT_PROTECTED`。
  - `locked_fields` 保護：任一建議欄位命中 `locked_fields` 一律整筆拒止 `LOCKED_FIELD_PROTECTED`（原子性，不留半寫）。
  - 版本競態保護：`base_revision != target_shot.revision` 拒止 `REVISION_CONFLICT`。
- 核准套用時可選搭配 `evaluate_shot_pair_cinematography` 產出連戲檢查摘要供查核。
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Mapping, Sequence

from app.director_core.cinematography_rules import (
    evaluate_shot_pair_cinematography,
    extract_cinematography_input,
)
from app.director_core.contract import ShotContract

# K05-FIX：連戲可評估欄位（檢查器实际消费的键）；兩側皆無→explicit unassessed，绝不静默當成通過
_EVALUABLE_CINEMA_KEYS: tuple[str, ...] = (
    "axis_side", "screen_direction", "eyeline", "crossing_exception", "crossing_reason",
    "is_reverse_shot", "subject_id", "target_id", "action_id", "action_progress",
    "character_positions", "allow_spatial_jump",
)


def _has_evaluable_cinematography(data: Mapping[str, Any]) -> bool:
    """評估輸入是否含至少一個檢查器可消费的欄位（camera_pos 三元組齐備另计）。"""
    if any(data.get(key) is not None for key in _EVALUABLE_CINEMA_KEYS):
        return True
    return all(data.get(key) is not None for key in ("camera_pos", "subject_a_pos", "subject_b_pos"))

ALLOWED_SUGGESTION_FIELDS: frozenset[str] = frozenset(
    {
        "camera",
        "lens",
        "camera_path",
        "lighting",
        "blocking",
        "visual_style",
        "emotion",
        "continuity_constraints",
        "title",
        "description",
    }
)


class ProposalState(str, Enum):
    """DirectorProposal 三態狀態機。"""

    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"


class DirectorAIError(ValueError):
    """DirectorProposal 流程錯誤；`code` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class ProposalSuggestion:
    """單筆導演建議項目（附可稽核理由與信心分數）。"""

    field: str
    value: Any
    rationale: str
    confidence: float = 0.8

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "value": deepcopy(self.value),
            "rationale": self.rationale,
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class DirectorProposal:
    """候選提案不可變快照。"""

    proposal_id: str
    target_shot_id: str
    source: dict[str, Any]
    suggestions: tuple[ProposalSuggestion, ...]
    approval_state: ProposalState
    base_revision: int
    payload_digest: str
    created_at: str
    reviewer_id: str | None = None
    reviewer_type: str | None = None
    decision_note: str | None = None
    decided_at: str | None = None
    continuity_summary: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "target_shot_id": self.target_shot_id,
            "source": deepcopy(self.source),
            "suggestions": [s.to_dict() for s in self.suggestions],
            "approval_state": self.approval_state.value,
            "base_revision": self.base_revision,
            "payload_digest": self.payload_digest,
            "created_at": self.created_at,
            "reviewer_id": self.reviewer_id,
            "reviewer_type": self.reviewer_type,
            "decision_note": self.decision_note,
            "decided_at": self.decided_at,
            "continuity_summary": list(deepcopy(self.continuity_summary)),
        }


def _canonical_digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _require_human_reviewer(reviewer_id: str, reviewer_type: str) -> str:
    clean_type = str(reviewer_type or "").strip().lower()
    clean_id = str(reviewer_id or "").strip()
    if clean_type != "human" or not clean_id:
        raise DirectorAIError(
            "BOT_APPROVAL_FORBIDDEN",
            "only an explicitly identified human reviewer (reviewer_type='human') may approve or reject proposals",
            details={"reviewer_type": reviewer_type, "reviewer_id_present": bool(clean_id)},
        )
    return clean_id


def _normalize_suggestions(suggestions: Sequence[Mapping[str, Any] | ProposalSuggestion]) -> tuple[ProposalSuggestion, ...]:
    if not suggestions:
        raise DirectorAIError("PROPOSAL_INVALID", "suggestions must be a non-empty sequence")
    seen_fields: set[str] = set()
    normalized: list[ProposalSuggestion] = []
    for item in suggestions:
        if isinstance(item, ProposalSuggestion):
            fld, val, rat, conf = item.field, item.value, item.rationale, item.confidence
        elif isinstance(item, Mapping):
            fld = str(item.get("field") or "").strip()
            val = item.get("value")
            rat = str(item.get("rationale") or "").strip()
            conf = item.get("confidence", 0.8)
        else:
            raise DirectorAIError("PROPOSAL_INVALID", "each suggestion must be a mapping or ProposalSuggestion")

        if fld not in ALLOWED_SUGGESTION_FIELDS:
            raise DirectorAIError(
                "PROPOSAL_INVALID",
                f"suggestion field {fld!r} is not in allowed whitelist",
                details={"field": fld},
            )
        if fld in seen_fields:
            raise DirectorAIError("PROPOSAL_DUPLICATE_FIELD", f"duplicate suggestion field: {fld!r}")
        seen_fields.add(fld)
        if not rat:
            raise DirectorAIError("PROPOSAL_INVALID", f"suggestion for {fld!r} requires non-empty rationale")
        if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not (0.0 <= float(conf) <= 1.0):
            raise DirectorAIError("PROPOSAL_INVALID", f"confidence for {fld!r} must be in [0.0, 1.0]")
        normalized.append(ProposalSuggestion(field=fld, value=deepcopy(val), rationale=rat, confidence=float(conf)))
    return tuple(normalized)


class DirectorProposalStore:
    """記憶體候選提案區（不與 K09 TaskRun/command_id 混用，不自動核准）。"""

    def __init__(self) -> None:
        self._proposals: dict[str, DirectorProposal] = {}

    def get(self, proposal_id: str) -> DirectorProposal:
        rec = self._proposals.get(proposal_id)
        if rec is None:
            raise DirectorAIError("PROPOSAL_NOT_FOUND", f"proposal {proposal_id!r} not found")
        return rec

    def propose(
        self,
        *,
        proposal_id: str,
        target_shot_id: str,
        source: Mapping[str, Any],
        suggestions: Sequence[Mapping[str, Any] | ProposalSuggestion],
        base_revision: int,
    ) -> tuple[DirectorProposal, bool]:
        """建立候選提案（冪等）。回傳 `(proposal, replayed)`。"""
        clean_pid = str(proposal_id or "").strip()
        clean_shot_id = str(target_shot_id or "").strip()
        if not clean_pid:
            raise DirectorAIError("PROPOSAL_INVALID", "proposal_id is required")
        if not clean_shot_id:
            raise DirectorAIError("PROPOSAL_INVALID", "target_shot_id is required")
        if not isinstance(source, Mapping):
            raise DirectorAIError("PROPOSAL_INVALID", "source must be a mapping")
        if isinstance(base_revision, bool) or not isinstance(base_revision, int) or base_revision < 0:
            raise DirectorAIError("PROPOSAL_INVALID", "base_revision must be a non-negative integer")

        norm_suggestions = _normalize_suggestions(suggestions)
        canonical_payload = {
            "proposal_id": clean_pid,
            "target_shot_id": clean_shot_id,
            "source": deepcopy(dict(source)),
            "suggestions": [s.to_dict() for s in norm_suggestions],
            "base_revision": base_revision,
        }
        digest = _canonical_digest(canonical_payload)

        existing = self._proposals.get(clean_pid)
        if existing is not None:
            if existing.payload_digest == digest:
                return existing, True
            raise DirectorAIError(
                "IDEMPOTENCY_KEY_REUSED",
                f"proposal_id {clean_pid!r} already exists with different payload",
                details={"proposal_id": clean_pid},
            )

        proposal = DirectorProposal(
            proposal_id=clean_pid,
            target_shot_id=clean_shot_id,
            source=deepcopy(dict(source)),
            suggestions=norm_suggestions,
            approval_state=ProposalState.PROPOSED,
            base_revision=base_revision,
            payload_digest=digest,
            created_at=datetime.now(UTC).isoformat(),
        )
        self._proposals[clean_pid] = proposal
        return proposal, False

    def reject_proposal(
        self,
        proposal_id: str,
        *,
        reviewer_id: str,
        reviewer_type: str = "human",
        decision_note: str = "",
    ) -> DirectorProposal:
        """人類審批人拒絕候選提案（轉為終態 `rejected`）。"""
        proposal = self.get(proposal_id)
        if proposal.approval_state != ProposalState.PROPOSED:
            raise DirectorAIError(
                "PROPOSAL_STATE_INVALID",
                f"cannot reject proposal in terminal state {proposal.approval_state.value!r}",
            )
        clean_reviewer = _require_human_reviewer(reviewer_id, reviewer_type)
        updated = DirectorProposal(
            proposal_id=proposal.proposal_id,
            target_shot_id=proposal.target_shot_id,
            source=proposal.source,
            suggestions=proposal.suggestions,
            approval_state=ProposalState.REJECTED,
            base_revision=proposal.base_revision,
            payload_digest=proposal.payload_digest,
            created_at=proposal.created_at,
            reviewer_id=clean_reviewer,
            reviewer_type="human",
            decision_note=str(decision_note or "").strip() or None,
            decided_at=datetime.now(UTC).isoformat(),
            continuity_summary=proposal.continuity_summary,
        )
        self._proposals[proposal_id] = updated
        return updated

    def approve_proposal(
        self,
        proposal_id: str,
        target_shot: ShotContract,
        *,
        reviewer_id: str,
        reviewer_type: str,
        decision_note: str = "",
        previous_shot_for_continuity: Mapping[str, Any] | None = None,
        shot_pair_current: Mapping[str, Any] | None = None,
    ) -> tuple[DirectorProposal, ShotContract]:
        """人類審批人核准提案並原子性套用至新 revision 之 `ShotContract`（原物件不變）。"""
        proposal = self.get(proposal_id)
        if proposal.approval_state != ProposalState.PROPOSED:
            raise DirectorAIError(
                "PROPOSAL_STATE_INVALID",
                f"cannot approve proposal in terminal state {proposal.approval_state.value!r}",
            )
        clean_reviewer = _require_human_reviewer(reviewer_id, reviewer_type)

        if target_shot.shot_id != proposal.target_shot_id:
            raise DirectorAIError(
                "TARGET_SHOT_MISMATCH",
                f"proposal targets {proposal.target_shot_id!r}, got {target_shot.shot_id!r}",
            )
        if target_shot.revision != proposal.base_revision:
            raise DirectorAIError(
                "REVISION_CONFLICT",
                f"base_revision {proposal.base_revision} != current revision {target_shot.revision}",
                details={"base_revision": proposal.base_revision, "current_revision": target_shot.revision},
            )
        if str(target_shot.approval_state or "").strip().lower() == "approved":
            raise DirectorAIError(
                "APPROVED_SHOT_PROTECTED",
                f"shot {target_shot.shot_id!r} is already approved and cannot be overwritten directly by a proposal",
            )

        locked_set = set(target_shot.locked_fields or [])
        blocked_fields = [s.field for s in proposal.suggestions if s.field in locked_set]
        if blocked_fields:
            raise DirectorAIError(
                "LOCKED_FIELD_PROTECTED",
                f"proposal touches locked fields: {blocked_fields}",
                details={"locked_fields": blocked_fields},
            )

        # 原子性建構新 revision ShotContract（任一欄位驗證失敗則整筆拒絕、不改變提案狀態）
        raw_next = target_shot.model_dump()
        for s in proposal.suggestions:
            raw_next[s.field] = deepcopy(s.value)
        raw_next["revision"] = target_shot.revision + 1
        try:
            new_shot = ShotContract.model_validate(raw_next)
        except Exception as exc:
            raise DirectorAIError("PROPOSAL_APPLY_INVALID", f"applying proposal failed schema validation: {exc}") from exc

        continuity_summary: tuple[dict[str, Any], ...] = ()
        if previous_shot_for_continuity is not None:
            # K05-FIX（K05_C_QA 觀察 1／CLAUDE_FINAL_REVIEW §3-1、§5-2）：缺 shot_pair_current 時
            # 不再縮成 {"shot_id","scene_id"}（檢查器静默略過→看似通過的 fail-open），改以
            # **套用後的 new_shot** 经 extract_cinematography_input 對映（camera.axis.* 巢狀→扁平）
            # 與 previous_shot_for_continuity 做真實連戲檢查；两侧皆缺可評估欄位→
            # explicit continuity_status="unassessed"，绝不静默當成通過。
            prev_eval = extract_cinematography_input(previous_shot_for_continuity)
            current_eval = (
                extract_cinematography_input(shot_pair_current)
                if shot_pair_current is not None
                else extract_cinematography_input(new_shot)
            )
            violations = evaluate_shot_pair_cinematography(prev_eval, current_eval)
            continuity_summary = tuple(v.to_dict() for v in violations)
            if not _has_evaluable_cinematography(prev_eval) and not _has_evaluable_cinematography(current_eval):
                # 工单口径：两侧皆缺可评估栏位→explicit unassessed，绝不静默当成通过。
                # （单侧缺栏位时检查器仅能跳过该侧比对——属已知限制，见 K05_FIX_REPORT。）
                continuity_summary = continuity_summary + ({
                    "code": "CONTINUITY_UNASSESSED",
                    "severity": "info",
                    "continuity_status": "unassessed",
                    "reason": "insufficient_cinematography_data",
                    "evidence": {
                        "has_evaluable_previous": _has_evaluable_cinematography(prev_eval),
                        "has_evaluable_current": _has_evaluable_cinematography(current_eval),
                    },
                    "shot_a_id": str(prev_eval.get("shot_id") or "previous"),
                    "shot_b_id": str(current_eval.get("shot_id") or new_shot.shot_id),
                },)

        updated = DirectorProposal(
            proposal_id=proposal.proposal_id,
            target_shot_id=proposal.target_shot_id,
            source=proposal.source,
            suggestions=proposal.suggestions,
            approval_state=ProposalState.APPROVED,
            base_revision=proposal.base_revision,
            payload_digest=proposal.payload_digest,
            created_at=proposal.created_at,
            reviewer_id=clean_reviewer,
            reviewer_type="human",
            decision_note=str(decision_note or "").strip() or None,
            decided_at=datetime.now(UTC).isoformat(),
            continuity_summary=continuity_summary,
        )
        self._proposals[proposal_id] = updated
        return updated, new_shot


__all__ = [
    "ALLOWED_SUGGESTION_FIELDS",
    "DirectorAIError",
    "DirectorProposal",
    "DirectorProposalStore",
    "ProposalState",
    "ProposalSuggestion",
]
