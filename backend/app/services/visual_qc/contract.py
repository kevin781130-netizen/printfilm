"""Visual QC 契約（KNIFE 05）：獨立於 continuity_qc 的 schema 與狀態機。

視覺 QC 不得重用 contract QC 的狀態機；PASS 有硬閘門：
PASS / FAIL / REVIEW_REQUIRED 必須有 VisualEvidence（model_id、model_version、confidence、sub_scores、reasons、style_profile）；
NOT_RUN / BLOCKED 一律不得帶模型證據。
"""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class VisualVerdictStatus(str, Enum):
    """視覺 QC 獨立狀態；NOT_RUN / BLOCKED 一律不得產生 PASS。"""
    PASS = "PASS"
    FAIL = "FAIL"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    NOT_RUN = "NOT_RUN"
    BLOCKED = "BLOCKED"


class VisualStyle(str, Enum):
    """風格：realistic 為真人，anime 為動漫；兩者各自獨立可配置閾值。"""
    REALISTIC = "realistic"
    ANIME = "anime"


class StyleThresholds(BaseModel):
    """每風格獨立可配置的閾值；禁止寫死單一 0.85。"""
    style: VisualStyle
    pass_threshold: float = Field(ge=0.0, le=1.0)
    dimension_thresholds: dict[str, float] = Field(default_factory=dict)

    def meets_dimension(self, dimension: str, score: float) -> bool:
        """未設定該維度閾值時不阻擋；否則需達到閾值。"""
        threshold = self.dimension_thresholds.get(dimension)
        return threshold is None or score >= threshold


class StyleProfileConfig(BaseModel):
    """realistic / anime 各自獨立的 StyleThresholds。"""
    realistic: StyleThresholds
    anime: StyleThresholds

    def for_style(self, style: VisualStyle) -> StyleThresholds:
        """回傳指定風格的閾值組。"""
        if style not in (VisualStyle.REALISTIC, VisualStyle.ANIME):
            raise ValueError(f"unsupported visual style: {style!r}")
        return self.realistic if style is VisualStyle.REALISTIC else self.anime


DEFAULT_STYLE_PROFILE_CONFIG = StyleProfileConfig(
    realistic=StyleThresholds(
        style=VisualStyle.REALISTIC,
        pass_threshold=0.9,
        dimension_thresholds={"identity": 0.9, "pose": 0.85, "style_match": 0.9},
    ),
    anime=StyleThresholds(
        style=VisualStyle.ANIME,
        pass_threshold=0.8,
        dimension_thresholds={"identity": 0.8, "pose": 0.7, "style_match": 0.8},
    ),
)


class VisualEvidence(BaseModel):
    """模型執行後的必填證據。"""
    model_id: str
    model_version: str
    confidence: float = Field(ge=0.0, le=1.0)
    sub_scores: dict[str, float]
    reasons: list[str]
    style_profile: StyleThresholds


class VisualVerdict(BaseModel):
    """視覺 QC 獨立 verdict；evidence 為 None 時只能是 NOT_RUN / BLOCKED。"""
    status: VisualVerdictStatus
    style: VisualStyle
    evidence: VisualEvidence | None = None
    lock_issues: list[str] = Field(default_factory=list)
    sample_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _hard_gate(self):
        """硬閘門：PASS / FAIL / REVIEW_REQUIRED 必須有 evidence；NOT_RUN / BLOCKED 不得有 evidence。

        另對 PASS 做完整閾值檢查：style_profile.dimension_thresholds 的每個維度
        都必須有 sub_score 且達到閾值，confidence 必須 >= pass_threshold。
        """
        if self.status in (VisualVerdictStatus.PASS, VisualVerdictStatus.FAIL, VisualVerdictStatus.REVIEW_REQUIRED):
            if self.evidence is None:
                raise ValueError(f"{self.status} requires VisualEvidence")
        elif self.evidence is not None:
            raise ValueError(f"{self.status} must not carry model evidence")
        if self.evidence is not None and self.evidence.style_profile.style is not self.style:
            raise ValueError("evidence.style_profile 的 style 必須與 verdict.style 一致")
        if self.status == VisualVerdictStatus.PASS and self.evidence is not None:
            for dimension, threshold in self.evidence.style_profile.dimension_thresholds.items():
                if dimension not in self.evidence.sub_scores:
                    raise ValueError(f"PASS requires sub_score for dimension {dimension}")
                if not self.evidence.style_profile.meets_dimension(dimension, self.evidence.sub_scores[dimension]):
                    raise ValueError(f"PASS requires {dimension} >= threshold {threshold}")
            if self.evidence.confidence < self.evidence.style_profile.pass_threshold:
                raise ValueError(
                    f"PASS requires confidence >= pass_threshold {self.evidence.style_profile.pass_threshold}"
                )
        return self


class VisualModelInfo(BaseModel):
    """模型執行回報：模型識別與整體 confidence。"""
    model_id: str
    model_version: str
    confidence: float = Field(ge=0.0, le=1.0)


class VisualSample(BaseModel):
    """樣本（鏡頭 / 目標）的逐維度分數。"""
    sample_id: str
    sub_scores: dict[str, float] = Field(default_factory=dict)


class VisualCandidate(BaseModel):
    """候選：可並排對比的視覺模型輸出。"""
    candidate_id: str
    target_id: str | None = None
    style: VisualStyle
    confidence: float = Field(ge=0.0, le=1.0)
    sub_scores: dict[str, float] = Field(default_factory=dict)


class TargetedRetakeAction(BaseModel):
    """定向重拍動作：target_id 只列出有失敗維度的 target。"""
    target_id: str
    failed_dimensions: list[str]
    action: Literal["targeted_retake", "manual_review"]


class RetakePlan(BaseModel):
    """定向重拍建議輸出。"""
    status: VisualVerdictStatus
    actions: list[TargetedRetakeAction] = Field(default_factory=list)
    note: str
