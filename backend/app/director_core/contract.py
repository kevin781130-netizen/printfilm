"""KNIFE 01-A Shot Contract.

Downstream tasks (K01-B/C/D) depend on this importable interface:
- app.director_core.contract.DirectorMode (6 modes)
- nested submodels Camera, Lens, Lighting, Performance (extra="allow")
- app.director_core.contract.ShotContract with required
  shot_id / project_id / director_mode / revision and
  contract_version default "1.0"
- export_json_schema()
"""

import math
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class DirectorMode(str, Enum):
    motion_comic = "motion_comic"
    live_action_drama = "live_action_drama"
    music_video = "music_video"
    social_short = "social_short"
    talking_head = "talking_head"
    commercial = "commercial"


class Camera(BaseModel):
    model_config = ConfigDict(extra="allow")


class Lens(BaseModel):
    model_config = ConfigDict(extra="allow")


class Lighting(BaseModel):
    model_config = ConfigDict(extra="allow")


class Performance(BaseModel):
    model_config = ConfigDict(extra="allow")


class ShotContract(BaseModel):
    contract_version: str = "1.0"
    shot_id: str
    project_id: int
    director_mode: DirectorMode
    revision: int
    episode_id: int | None = None
    scene_id: str | None = None
    start_frame: int | None = None
    end_frame: int | None = None
    duration: float | None = None
    fps: int | None = None
    character_refs: list[str] = Field(default_factory=list)
    scene_ref: str | None = None
    prop_refs: list[str] = Field(default_factory=list)
    costume_refs: list[str] = Field(default_factory=list)
    performance: Performance | None = None
    emotion: str | None = None
    blocking: str | None = None
    camera: Camera | None = None
    lens: Lens | None = None
    camera_path: str | None = None
    lighting: Lighting | None = None
    visual_style: str | None = None
    start_frame_ref: str | None = None
    end_frame_ref: str | None = None
    pose_refs: list[str] = Field(default_factory=list)
    depth_refs: list[str] = Field(default_factory=list)
    audio_refs: list[str] = Field(default_factory=list)
    dialogue: str | None = None
    continuity_constraints: str | None = None
    locked_fields: list[str] = Field(default_factory=list)
    generation_profile: dict[str, Any] | None = None
    qa_requirements: dict[str, Any] | None = None
    approval_state: str | None = None
    extensions: dict[str, Any] = {}
    title: str | None = None
    description: str | None = None
    order: int | None = None

    @model_validator(mode="after")
    def _validate_frame_duration(self) -> "ShotContract":
        if self.start_frame is None or self.end_frame is None or self.fps is None:
            return self
        if self.fps <= 0:
            raise ValueError("fps must be a positive integer when frame fields are set")
        derived = (self.end_frame - self.start_frame) / self.fps
        if self.duration is None:
            self.duration = derived
        elif not math.isclose(
            self.duration, derived, rel_tol=1e-9, abs_tol=1e-9
        ):
            raise ValueError(
                f"duration {self.duration} is inconsistent with "
                f"(end_frame - start_frame) / fps = {derived}"
            )
        return self

    @field_validator("locked_fields")
    @classmethod
    def _validate_locked_fields(cls, value: list[str]) -> list[str]:
        valid = set(cls.model_fields)
        for key in value:
            if key not in valid:
                raise ValueError(
                    f"locked_fields contains unknown contract field: {key!r}"
                )
        return value


def export_json_schema() -> dict[str, Any]:
    return ShotContract.model_json_schema()
