"""KNIFE 01-A Shot Contract — interface-first skeleton.

Downstream tasks (K01-B/C/D) depend on this importable interface:
- app.director_core.contract.DirectorMode (6 modes)
- nested submodels Camera, Lens, Lighting, Performance (extra="allow")
- app.director_core.contract.ShotContract with required
  shot_id / project_id / director_mode / revision and
  contract_version default "1.0"
"""

from enum import Enum

from pydantic import BaseModel, ConfigDict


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
