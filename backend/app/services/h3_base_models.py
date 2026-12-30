"""4 顆新 H3 主模型（ref2va 同圖、僅換 UNET 檔）的單一事實來源：專案選單、邏輯模型種子、檔案檢查。

模型檔置於本機 base 目錄（部署路徑例：E:\\FILMPRINT\\models\\base\\，由 ComfyUI extra_model_paths 讀取；
實際根目錄執行時參數化）。template 在 comfyui/templates/<model_id>.r2v.json，檔名寫死於 UNETLoader.unet_name，
不符即 MISSING_MODEL。導演台不綁單一模型：每顆各自 served_model_id，可自由替換、複選。
W4254 M1：ensure_base_models_seeded() 於啟動流程冪等寫入邏輯模型並啟用渠道。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from app.schemas_routing import LogicalModel, LogicalModelBinding
from app.services.engine_channels import LOCAL_COMFYUI_IMAGE_CHANNEL_ID, LOCAL_COMFYUI_VIDEO_CHANNEL_ID

LOCAL_VIDEO_CHANNEL = LOCAL_COMFYUI_VIDEO_CHANNEL_ID
LOCAL_IMAGE_CHANNEL = LOCAL_COMFYUI_IMAGE_CHANNEL_ID  # W4264：圖片三視圖底模渠道


@dataclass(frozen=True)
class BaseModel3:
    model_id: str
    label: str
    filename: str
    note: str
    # W4254 M3：已知完整檔時給出精確位元組數，下載中／截檔（大小不符）一律報缺；
    # None＝只檢查存在性（下載未完成、尚未驗證完整大小者）。
    expected_bytes: int | None = None


BASE_MODELS: tuple[BaseModel3, ...] = (
    BaseModel3("h3-singularity-v3-ref2va", "H3 SingularityV3（真實風 Ref2VA）",
               "Minimax-h3_SingularityV3_x_10ErosMaxRaw_ref2va_pruned_int8_convrot.safetensors", "int8，真實風",
               expected_bytes=21054892664),
    BaseModel3("h3-handtie-v2-turbo", "H3 Handtie V2 Turbo（8 步）",
               "handtie_v2_core_turbo_int8_minmaxxed.safetensors", "int8，8 步 turbo",
               expected_bytes=22983236904),
    BaseModel3("h3-sakura-hybrid", "H3 Sakura Hybrid（2D 動漫）",
               "Sakura_H3_Hybrid_Corrected.safetensors", "bf16，2D 動漫風"),
    BaseModel3("h3-redmix-a2a-nsfw", "RedCraft H3 A2A-RED (NSFW)",
               "REDMix-MiniMaxH3-A2Ab1-pruned-int8-convrot-ComfyMCP.safetensors", "int8，8 步 Lightning8",
               expected_bytes=20970384488),
)


# W4264：圖片三視圖底模（local-comfyui-image 渠道）；template 在
# comfyui/templates/<model_id>.t2i.json 與 <model_id>.edit.json（edit 供參考圖編輯）。
IMAGE_BASE_MODELS: tuple[BaseModel3, ...] = (
    BaseModel3("fineview-h3i-v2", "FineView H3I v2.0（寫實三視圖）",
               "FineView-MMh3image-v2-int8-pruned-Comfy.safetensors", "int8，寫實三視圖主力",
               expected_bytes=22520711912),
    BaseModel3("aisha-qwen-21-nsfw", "Aisha Qwen 2.1（動漫／NSFW）",
               "Aisha_qwen_image_2.1_turbo_int8_convrot.safetensors", "int8，動漫／NSFW 三視圖主力"),
)


def _missing_files(models: tuple[BaseModel3, ...], base_dir: str | Path) -> list[str]:
    """回傳 base_dir 下缺檔或截檔的檔名。

    W4254 M3：有 expected_bytes 者大小必完全相符（下載中截檔即報缺，避免誤報已存在）；
    無 expected_bytes 者仍只檢查存在性。
    """
    root = Path(base_dir)
    out: list[str] = []
    for m in models:
        path = root / m.filename
        if not path.is_file():
            out.append(m.filename)
        elif m.expected_bytes is not None and path.stat().st_size != m.expected_bytes:
            out.append(m.filename)
    return out


def missing_model_files(base_dir: str | Path) -> list[str]:
    """影片底模缺檔檢查（W4254 M3 語義不變）。"""
    return _missing_files(BASE_MODELS, base_dir)


def missing_image_model_files(base_dir: str | Path) -> list[str]:
    """W4264：圖片底模缺檔檢查（同一語義）。"""
    return _missing_files(IMAGE_BASE_MODELS, base_dir)


def merge_logical_models(existing: Iterable[LogicalModel]) -> list[LogicalModel]:
    """冪等併入 4 顆 video 邏輯模型（綁 local-comfyui-video）；同 id 已存在者不覆寫（保留管理員調整）。

    W4254 M4：binding id 用 `channel:model`（與 effective_compute.py、
    model_routing_config.synchronize_logical_models_with_channels 慣例一致）。
    """
    out = [m.model_copy(deep=True) for m in existing]
    have = {m.id for m in out}
    for m in BASE_MODELS:
        if m.model_id in have:
            continue
        out.append(LogicalModel(
            id=m.model_id, name=m.label, capability="video", enabled=True,
            bindings=[LogicalModelBinding(id=f"{LOCAL_VIDEO_CHANNEL}:{m.model_id}", channel_id=LOCAL_VIDEO_CHANNEL,
                                          upstream_model=m.model_id)]))
    return out


def merge_image_logical_models(existing: Iterable[LogicalModel]) -> list[LogicalModel]:
    """冪等併入圖片三視圖底模邏輯模型（綁 local-comfyui-image，capability=image）；同 id 已存在者不覆寫。

    W4264：binding id 慣例同 merge_logical_models（`channel:model`）。
    """
    out = [m.model_copy(deep=True) for m in existing]
    have = {m.id for m in out}
    for m in IMAGE_BASE_MODELS:
        if m.model_id in have:
            continue
        out.append(LogicalModel(
            id=m.model_id, name=m.label, capability="image", enabled=True,
            bindings=[LogicalModelBinding(id=f"{LOCAL_IMAGE_CHANNEL}:{m.model_id}", channel_id=LOCAL_IMAGE_CHANNEL,
                                          upstream_model=m.model_id)]))
    return out


async def ensure_base_models_seeded(db) -> dict[str, object]:
    """W4254 M1＋W4264：啟動／管理端冪等種子——啟用 local-comfyui-video 與 local-comfyui-image 渠道，
    併入 4 顆 video＋2 顆 image 邏輯模型。

    回傳 {"channel_changed", "added", "total", "image_channel_changed", "image_added"}；重複呼叫不收斂出差異。
    渠道已存在時只補齊 enabled／models／能力映射，不改操作員已設的名稱與 base_url。
    """
    from app.models_settings import AppSettings, SystemModelChannelRow
    from app.schemas_routing import LogicalModel
    from app.services.model_settings import _get_or_create_app_row, load_model_settings_cache

    ids = [m.model_id for m in BASE_MODELS]
    row = await db.get(SystemModelChannelRow, LOCAL_VIDEO_CHANNEL)
    channel_changed = False
    if row is None:
        row = SystemModelChannelRow(
            id=LOCAL_VIDEO_CHANNEL, name="本機 ComfyUI 影片（H3 主模型）", base_url="http://127.0.0.1:8188",
            protocol="comfyui", api_format="comfyui", models=list(ids), enabled=True, sort_order=50,
            advanced_config={"protocol": "comfyui", "supported_capabilities": ["video"],
                            "model_capabilities": {i: "video" for i in ids}},
        )
        db.add(row)
        channel_changed = True
    else:
        if not bool(row.enabled):
            row.enabled = True
            channel_changed = True
        models = [str(x) for x in (row.models or [])]
        missing = [i for i in ids if i not in models]
        if missing:
            row.models = models + missing
            channel_changed = True
        adv = dict(row.advanced_config or {})
        caps = dict(adv.get("model_capabilities") or {})
        add = {i: "video" for i in ids if caps.get(i) != "video"}
        if add:
            caps.update(add)
            adv["model_capabilities"] = caps
            adv.setdefault("supported_capabilities", ["video"])
            adv.setdefault("protocol", "comfyui")
            row.advanced_config = adv
            channel_changed = True
        db.add(row)

    # W4264：image 渠道（冪等；操作員已設的名稱與 base_url 不覆寫）
    img_ids = [m.model_id for m in IMAGE_BASE_MODELS]
    row_img = await db.get(SystemModelChannelRow, LOCAL_IMAGE_CHANNEL)
    image_channel_changed = False
    if row_img is None:
        row_img = SystemModelChannelRow(
            id=LOCAL_IMAGE_CHANNEL, name="本機 ComfyUI 圖片（H3 三視圖底模）", base_url="http://127.0.0.1:8188",
            protocol="comfyui", api_format="comfyui", models=list(img_ids), enabled=True, sort_order=51,
            advanced_config={"protocol": "comfyui", "supported_capabilities": ["image"],
                            "model_capabilities": {i: "image" for i in img_ids}},
        )
        db.add(row_img)
        image_channel_changed = True
    else:
        if not bool(row_img.enabled):
            row_img.enabled = True
            image_channel_changed = True
        models_img = [str(x) for x in (row_img.models or [])]
        missing_img = [i for i in img_ids if i not in models_img]
        if missing_img:
            row_img.models = models_img + missing_img
            image_channel_changed = True
        adv_img = dict(row_img.advanced_config or {})
        caps_img = dict(adv_img.get("model_capabilities") or {})
        add_img = {i: "image" for i in img_ids if caps_img.get(i) != "image"}
        if add_img:
            caps_img.update(add_img)
            adv_img["model_capabilities"] = caps_img
            adv_img.setdefault("supported_capabilities", ["image"])
            adv_img.setdefault("protocol", "comfyui")
            row_img.advanced_config = adv_img
            image_channel_changed = True
        db.add(row_img)

    app_row = await _get_or_create_app_row(db)
    config = dict(app_row.config_json or {})
    existing = [LogicalModel.model_validate(item) for item in config.get("logical_models") or []]
    have = {m.id for m in existing}
    merged = merge_image_logical_models(merge_logical_models(existing))
    added = [m.id for m in merged if m.id not in have and m.capability == "video"]
    image_added = [m.id for m in merged if m.id not in have and m.capability == "image"]
    config["logical_models"] = [m.model_dump() for m in merged]
    app_row.config_json = config
    await db.commit()
    await load_model_settings_cache(db)
    return {"channel_changed": channel_changed, "added": added, "total": len(merged),
            "image_channel_changed": image_channel_changed, "image_added": image_added}
