"""K11｜Six Director Modes：ModeProfile 12 欄契約＋6 大模式註冊（純 stdlib）。

重錨 ``389cac9532533577578a3f2884f3dde95187f8a0``（KNIFE 10 結案 HEAD）。
六大模式共用同一核心管線（orchestrator），本模組只做 Profile 契約與註冊——**絕不複製六套引擎**。
任何缺欄／空值／非法型別 fail-closed 拒止。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Mapping, Sequence, Tuple

# 10 步製作閉環（唯一權威順序；六模式共用）。
WORKFLOW_STEPS: Tuple[str, ...] = (
    "project", "script_or_brief", "scene", "assets", "shot", "camera",
    "generation", "timeline_audio", "qa_gate", "export_manifest")

REQUIRED_FIELDS: Tuple[str, ...] = (
    "mode_id", "mode_name", "supported_engines", "workflow", "shot_presets",
    "camera_presets", "lighting_presets", "asset_requirements", "generation_profiles",
    "qa_rules", "export_presets", "ui_configuration")

MODE_IDS: Tuple[str, ...] = ("motion_comic", "live_action_drama", "music_video",
                             "social_short", "talking_head", "commercial")


class ModeProfileError(ValueError):
    """ModeProfile 契約／注册失败；``code`` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _require_nonempty_str(value, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ModeProfileError("INVALID_PROFILE_FIELD", f"{name} 必須是非空字串")
    return value.strip()


def _require_str_tuple(value, name: str) -> Tuple[str, ...]:
    if not isinstance(value, (tuple, list)) or not value:
        raise ModeProfileError("INVALID_PROFILE_FIELD", f"{name} 必須是非空序列")
    out = []
    for v in value:
        if not isinstance(v, str) or not v.strip():
            raise ModeProfileError("INVALID_PROFILE_FIELD", f"{name} 元素必須是非空字串")
        out.append(v.strip())
    return tuple(out)


def _require_mapping(value, name: str) -> Mapping:
    if not isinstance(value, Mapping) or not value:
        raise ModeProfileError("INVALID_PROFILE_FIELD", f"{name} 必須是非空 mapping")
    return dict(value)


@dataclass(frozen=True)
class ModeProfile:
    """12 必填欄契約（frozen；嚴格驗證）。"""

    mode_id: str
    mode_name: str
    supported_engines: Tuple[str, ...]
    workflow: Tuple[str, ...]
    shot_presets: Mapping
    camera_presets: Mapping
    lighting_presets: Mapping
    asset_requirements: Mapping
    generation_profiles: Mapping
    qa_rules: Mapping
    export_presets: Mapping
    ui_configuration: Mapping

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode_id", _require_nonempty_str(self.mode_id, "mode_id"))
        object.__setattr__(self, "mode_name", _require_nonempty_str(self.mode_name, "mode_name"))
        object.__setattr__(self, "supported_engines",
                           _require_str_tuple(self.supported_engines, "supported_engines"))
        wf = _require_str_tuple(self.workflow, "workflow")
        if wf != WORKFLOW_STEPS:
            raise ModeProfileError("INVALID_WORKFLOW",
                                   f"workflow 必為 10 步閉環唯一順序 {WORKFLOW_STEPS}")
        for name in ("shot_presets", "camera_presets", "lighting_presets",
                     "asset_requirements", "generation_profiles", "qa_rules",
                     "export_presets", "ui_configuration"):
            object.__setattr__(self, name, _require_mapping(getattr(self, name), name))
        # music_video 強制 music_lock；commercial 強制 brand_lock（ui_configuration 必標記）。
        if self.mode_id == "music_video" and self.ui_configuration.get("music_lock") is not True:
            raise ModeProfileError("MUSIC_LOCK_REQUIRED",
                                   "music_video 的 ui_configuration.music_lock 必為 True")
        if self.mode_id == "commercial" and self.ui_configuration.get("brand_lock") is not True:
            raise ModeProfileError("BRAND_LOCK_REQUIRED",
                                   "commercial 的 ui_configuration.brand_lock 必為 True")

    @property
    def music_lock(self) -> bool:
        """原曲／BPM 速度／音高鎖定（music_video 恒 True；不可由呼叫端覆寫）。"""
        return self.mode_id == "music_video"

    @property
    def brand_lock(self) -> bool:
        """商品／品牌／Logo 鎖定（commercial 恒 True；不可由呼叫端覆寫）。"""
        return self.mode_id == "commercial"


class ModeRegistry:
    """單一註冊表查詢；不重複造引擎（六模式共用 orchestrator 核心）。"""

    def __init__(self) -> None:
        self._profiles: Dict[str, ModeProfile] = {}

    def register(self, profile: ModeProfile) -> ModeProfile:
        if not isinstance(profile, ModeProfile):
            raise ModeProfileError("INVALID_PROFILE", "必為 ModeProfile 实例")
        if profile.mode_id in self._profiles:
            raise ModeProfileError("DUPLICATE_MODE", f"mode {profile.mode_id!r} 已注册")
        self._profiles[profile.mode_id] = profile
        return profile

    def get(self, mode_id: str) -> ModeProfile:
        key = str(mode_id or "").strip()
        profile = self._profiles.get(key)
        if profile is None:
            raise ModeProfileError("UNKNOWN_MODE", f"未知 mode_id：{mode_id!r}")
        return profile

    def list_modes(self) -> Tuple[str, ...]:
        return tuple(self._profiles)


def _base(mode_id: str, mode_name: str, engines: Sequence[str], *,
          shot: Mapping, camera: Mapping, lighting: Mapping, assets: Mapping,
          gen: Mapping, qa: Mapping, export: Mapping, ui: Mapping) -> ModeProfile:
    return ModeProfile(
        mode_id=mode_id, mode_name=mode_name, supported_engines=tuple(engines),
        workflow=WORKFLOW_STEPS, shot_presets=shot, camera_presets=camera,
        lighting_presets=lighting, asset_requirements=assets, generation_profiles=gen,
        qa_rules=qa, export_presets=export, ui_configuration=ui)


_QA_RULES = {"p0_blocks_export": True, "continuity_engine": "K08",
             "evidence_store": "K10", "rework_categories": "K10-AutoRework"}


def default_registry() -> ModeRegistry:
    """內建並註冊 6 大模式 Profile。"""
    reg = ModeRegistry()
    reg.register(_base(
        "motion_comic", "Motion Comic", ("l1_stub", "l2_image", "l3_motion", "l4_edit"),
        shot={"default": "panel_pan", "safe_frame": "16:9"},
        camera={"pan": "horizontal", "tilt": "vertical"},
        lighting={"flat": "comic_key"},
        assets={"character_ref": True, "storyboard": True},
        gen={"l5": "GATED NOT RUN"}, qa=dict(_QA_RULES),
        export={"formats": ("mp4",), "fps": 24},
        ui={"aspect": "16:9", "music_lock": False, "brand_lock": False}))
    reg.register(_base(
        "live_action_drama", "Live-Action Drama", ("l1_stub", "l2_image", "l3_video", "l4_edit"),
        shot={"default": "three_quarter", "safe_frame": "16:9"},
        camera={"dolly": "in_out", "rack_focus": "on"},
        lighting={"three_point": "key_fill_rim"},
        assets={"character_ref": True, "costume_ref": True, "audio": True},
        gen={"l5": "GATED NOT RUN"}, qa=dict(_QA_RULES),
        export={"formats": ("mp4",), "fps": 24},
        ui={"aspect": "16:9", "music_lock": False, "brand_lock": False}))
    reg.register(_base(
        "music_video", "Music Video", ("l1_stub", "l2_image", "l3_video", "l4_edit"),
        shot={"default": "beat_sync", "safe_frame": "16:9"},
        camera={"speed_ramp": "on"},
        lighting={"music_sync": "on"},
        assets={"audio": True, "character_ref": True},
        gen={"l5": "GATED NOT RUN"}, qa=dict(_QA_RULES),
        export={"formats": ("mp4",), "fps": 30},
        # music_lock 必為 True（原曲、BPM 速度、音高鎖定）。
        ui={"aspect": "16:9", "music_lock": True, "brand_lock": False}))
    reg.register(_base(
        "social_short", "Social Short", ("l1_stub", "l2_image", "l3_video", "l4_edit"),
        # 支援 9:16／1:1／16:9 安全框。
        shot={"default": "vertical", "safe_frame": ("9:16", "1:1", "16:9")},
        camera={"hook_cut": "first_3s"},
        lighting={"punchy": "on"},
        assets={"character_ref": True, "audio": True},
        gen={"l5": "GATED NOT RUN"}, qa=dict(_QA_RULES),
        export={"formats": ("mp4",), "fps": 30},
        ui={"aspect": "9:16", "safe_frames": ("9:16", "1:1", "16:9"),
            "music_lock": False, "brand_lock": False}))
    reg.register(_base(
        "talking_head", "Talking Head", ("l1_stub", "l2_image", "l3_lipsync", "l4_edit"),
        shot={"default": "medium_closeup", "safe_frame": "16:9"},
        camera={"static": "on"},
        lighting={"soft_key": "on"},
        assets={"character_ref": True, "voice": True},
        gen={"l5": "GATED NOT RUN"}, qa=dict(_QA_RULES),
        export={"formats": ("mp4",), "fps": 24},
        ui={"aspect": "16:9", "music_lock": False, "brand_lock": False}))
    reg.register(_base(
        "commercial", "Commercial", ("l1_stub", "l2_image", "l3_video", "l4_edit"),
        shot={"default": "product_hero", "safe_frame": "16:9"},
        camera={"macro": "on"},
        lighting={"studio": "on"},
        # 商品／品牌／Logo 資產需求。
        assets={"product_ref": True, "logo_brand": True, "audio": True},
        gen={"l5": "GATED NOT RUN"}, qa=dict(_QA_RULES),
        export={"formats": ("mp4",), "fps": 24},
        # brand_lock 必為 True（商品／品牌／Logo 鎖定）。
        ui={"aspect": "16:9", "music_lock": False, "brand_lock": True}))
    return reg


__all__ = ["WORKFLOW_STEPS", "REQUIRED_FIELDS", "MODE_IDS", "ModeProfileError",
           "ModeProfile", "ModeRegistry", "default_registry"]
