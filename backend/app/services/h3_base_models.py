"""4 顆新 H3 主模型（ref2va 同圖、僅換 UNET 檔）的單一事實來源：專案選單、邏輯模型種子、檔案檢查。

模型檔放 E:\\FILMPRINT\\models\\base\\（由 ComfyUI extra_model_paths 讀取）；template 在
comfyui/templates/<model_id>.r2v.json，檔名寫死於 UNETLoader.unet_name，不符即 MISSING_MODEL。
導演台不綁單一模型：每顆各自 served_model_id，可自由替換、複選。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from app.schemas_routing import LogicalModel, LogicalModelBinding
from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID

LOCAL_VIDEO_CHANNEL = LOCAL_COMFYUI_VIDEO_CHANNEL_ID


@dataclass(frozen=True)
class BaseModel3:
    model_id: str
    label: str
    filename: str
    note: str


BASE_MODELS: tuple[BaseModel3, ...] = (
    BaseModel3("h3-singularity-v3-ref2va", "H3 SingularityV3（真實風 Ref2VA）",
               "Minimax-h3_SingularityV3_x_10ErosMaxRaw_ref2va_pruned_int8_convrot.safetensors", "int8，真實風"),
    BaseModel3("h3-handtie-v2-turbo", "H3 Handtie V2 Turbo（8 步）",
               "handtie_v2_core_turbo_int8_minmaxxed.safetensors", "int8，8 步 turbo"),
    BaseModel3("h3-sakura-hybrid", "H3 Sakura Hybrid（2D 動漫）",
               "Sakura_H3_Hybrid_Corrected.safetensors", "bf16，2D 動漫風"),
    BaseModel3("h3-redmix-a2a-nsfw", "RedCraft H3 A2A-RED (NSFW)",
               "REDMix-MiniMaxH3-A2Ab1-pruned-int8-convrot-ComfyMCP.safetensors", "int8，8 步 Lightning8"),
)


def missing_model_files(base_dir: str | Path) -> list[str]:
    """回傳 base_dir 下找不到的檔名（純檔案存在性，不讀內容）。"""
    root = Path(base_dir)
    return [m.filename for m in BASE_MODELS if not (root / m.filename).is_file()]


def merge_logical_models(existing: Iterable[LogicalModel]) -> list[LogicalModel]:
    """冪等併入 4 顆 video 邏輯模型（綁 local-comfyui-video）；同 id 已存在者不覆寫（保留管理員調整）。"""
    out = [m.model_copy(deep=True) for m in existing]
    have = {m.id for m in out}
    for m in BASE_MODELS:
        if m.model_id in have:
            continue
        out.append(LogicalModel(
            id=m.model_id, name=m.label, capability="video", enabled=True,
            bindings=[LogicalModelBinding(id=f"{m.model_id}@{LOCAL_VIDEO_CHANNEL}", channel_id=LOCAL_VIDEO_CHANNEL,
                                          upstream_model=m.model_id)]))
    return out
