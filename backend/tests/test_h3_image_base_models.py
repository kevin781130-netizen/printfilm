"""W4264：兩顆新圖片三視圖底模（FineView H3I v2.0、Aisha Qwen 2.1 NSFW）接線＋6 顆 LoRA——無 GPU、無真 DB（seed 用 tmp SQLite）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "services" / "comfyui" / "templates"
FRONTEND_MODEL_OPTIONS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "modelOptions.ts"

VIDEO_LORAS = ["mvmt_h3_lora_v1_500.safetensors", "MMH3-Realism-V2-HyperFlow-ref2va.safetensors",
               "H3_Cinematic_V2.0.safetensors", "Motion_Repair_V2.safetensors"]
IMAGE_LORAS = ["H3_Image_Fidelity_E10.safetensors", "superdetail_h3_v2.safetensors"]


def test_image_base_models_listed():
    from app.services.h3_base_models import IMAGE_BASE_MODELS
    ids = {m.model_id: m for m in IMAGE_BASE_MODELS}
    assert set(ids) == {"fineview-h3i-v2", "aisha-qwen-21-nsfw"}
    assert ids["fineview-h3i-v2"].label == "FineView H3I v2.0（寫實三視圖）"
    assert ids["fineview-h3i-v2"].filename == "FineView-MMh3image-v2-int8-pruned-Comfy.safetensors"
    assert ids["fineview-h3i-v2"].expected_bytes == 22520711912
    assert ids["aisha-qwen-21-nsfw"].label == "Aisha Qwen 2.1（動漫／NSFW）"
    assert ids["aisha-qwen-21-nsfw"].filename == "Aisha_qwen_image_2.1_turbo_int8_convrot.safetensors"


def test_fineview_templates_load_with_own_unet():
    from app.services.comfyui.workflow_registry import get_workflow_registry
    reg = get_workflow_registry()
    t2i = reg.select("fineview-h3i-v2", output_type="image", has_reference=False)
    assert t2i.workflow_id == "fineview-h3i-v2.t2i"
    assert t2i.model_name({"node": "1", "input": "unet_name"}) == "FineView-MMh3image-v2-int8-pruned-Comfy.safetensors"
    assert t2i.served_model_ids == ["fineview-h3i-v2"]
    edit = reg.select("fineview-h3i-v2", output_type="image", has_reference=True)
    assert edit.workflow_id == "fineview-h3i-v2.edit"


def test_aisha_template_nodes():
    from app.services.comfyui.workflow_registry import get_workflow_registry
    t = get_workflow_registry().select("aisha-qwen-21-nsfw", output_type="image", has_reference=False)
    assert t.workflow_id == "aisha-qwen-21-nsfw.t2i"
    prompt = t.data["prompt"]
    unet = next(n for n in prompt.values() if n["class_type"] == "UNETLoader")
    clip = next(n for n in prompt.values() if n["class_type"] == "CLIPLoader")
    vae = next(n for n in prompt.values() if n["class_type"] == "VAELoader")
    assert unet["inputs"]["unet_name"] == "Aisha_qwen_image_2.1_turbo_int8_convrot.safetensors"
    assert clip["inputs"]["clip_name"] == "qwen3.5_9b_int8_convrot.safetensors"
    assert clip["inputs"]["type"] == "qwen_image"
    assert vae["inputs"]["vae_name"] == "qwen_image_2.1_vae_bf16.safetensors"
    # Qwen 2.1 精準文字編碼節點（object_info 8188 實測存在）
    assert any(n["class_type"] == "TextEncodeQwenImage21" for n in prompt.values())
    assert t.data["parameters"]["steps"]["default"] == 8


def test_missing_image_model_files(tmp_path, monkeypatch):
    from dataclasses import replace

    from app.services import h3_base_models as hbm
    from app.services.h3_base_models import missing_image_model_files

    # 真實清單：空目錄 → 全報缺（不寫任何檔）
    assert {m.filename for m in hbm.IMAGE_BASE_MODELS} == set(missing_image_model_files(tmp_path))
    # 小假 Entry（expected_bytes=64）驗證存在性＋截斷偵測——W4264 教訓：絕不在測試寫 GB 級真實檔
    small = tuple(replace(m, expected_bytes=64) for m in hbm.IMAGE_BASE_MODELS)
    monkeypatch.setattr(hbm, "IMAGE_BASE_MODELS", small)
    (tmp_path / small[0].filename).write_bytes(b"x" * 64)
    assert small[0].filename not in missing_image_model_files(tmp_path)
    (tmp_path / small[1].filename).write_bytes(b"x" * 32)  # 截斷 → 大小不符仍報缺
    assert small[1].filename in missing_image_model_files(tmp_path)


def test_merge_image_logical_models_idempotent():
    from app.schemas_routing import LogicalModel
    from app.services.h3_base_models import LOCAL_IMAGE_CHANNEL, IMAGE_BASE_MODELS, merge_image_logical_models
    existing = [LogicalModel(id="keep-me", name="x", capability="text")]
    once = merge_image_logical_models(existing)
    twice = merge_image_logical_models(once)
    assert [m.id for m in twice] == [m.id for m in once]
    assert existing[0].id == "keep-me" and len(existing) == 1
    for m in IMAGE_BASE_MODELS:
        lm = next(x for x in once if x.id == m.model_id)
        assert lm.capability == "image" and lm.enabled
        assert [(b.channel_id, b.upstream_model) for b in lm.bindings] == [(LOCAL_IMAGE_CHANNEL, m.model_id)]


async def test_seed_includes_image_channel_and_models(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.database import Base
    from app.models_engines import EngineComputeSelectionRow
    from app.models_settings import AppSettings, SystemModelChannelRow
    from app.services.h3_base_models import (IMAGE_BASE_MODELS, LOCAL_IMAGE_CHANNEL,
                                             ensure_base_models_seeded)
    from app.services.model_settings import get_routing_snapshot

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'seed_img.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all,
                            tables=[AppSettings.__table__, SystemModelChannelRow.__table__,
                                    EngineComputeSelectionRow.__table__])
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        first = await ensure_base_models_seeded(db)
        assert sorted(first["image_added"]) == sorted(m.model_id for m in IMAGE_BASE_MODELS)
        assert first["image_channel_changed"] is True
        second = await ensure_base_models_seeded(db)
        assert second["image_added"] == [] and second["image_channel_changed"] is False
        row = await db.get(SystemModelChannelRow, LOCAL_IMAGE_CHANNEL)
        assert row is not None and bool(row.enabled)
        assert {m.model_id for m in IMAGE_BASE_MODELS} <= set(row.models or [])
        caps = (row.advanced_config or {}).get("model_capabilities") or {}
        assert all(caps.get(m.model_id) == "image" for m in IMAGE_BASE_MODELS)
        app_row = await db.get(AppSettings, "default")
        stored = (app_row.config_json or {}).get("logical_models") or []
        assert {item["id"] for item in stored} >= {m.model_id for m in IMAGE_BASE_MODELS}
        snap = get_routing_snapshot()
        for m in IMAGE_BASE_MODELS:
            lm = next((x for x in snap.logical_models if x.id == m.model_id), None)
            assert lm is not None and lm.capability == "image" and lm.enabled
            assert any(b.channel_id == LOCAL_IMAGE_CHANNEL for b in lm.bindings)
    await engine.dispose()


def test_frontend_image_menu_matches_backend():
    from app.services.model_options import ModelCatalog
    text = FRONTEND_MODEL_OPTIONS.read_text(encoding="utf-8")
    backend = {o["id"]: o["name"] for o in ModelCatalog().list_options("image")}
    assert {"fineview-h3i-v2", "aisha-qwen-21-nsfw"} <= set(backend)
    for model_id in ("fineview-h3i-v2", "aisha-qwen-21-nsfw"):
        line = next((ln for ln in text.splitlines() if f"id: '{model_id}'" in ln), "")
        assert line, f"前端缺少 image 模型 {model_id}"
        assert backend[model_id] in line, f"前端 {model_id} 名稱與後端不一致"


def test_video_templates_have_lora_policy():
    for fname in ("minimax-h3-ref2va.r2v.json", "h3-singularity-v3-ref2va.r2v.json",
                  "h3-handtie-v2-turbo.r2v.json", "h3-sakura-hybrid.r2v.json",
                  "h3-redmix-a2a-nsfw.r2v.json"):
        data = json.loads((TEMPLATES / fname).read_text(encoding="utf-8"))
        loras = (data.get("lora_policy") or {}).get("compatible_loras") or []
        assert set(VIDEO_LORAS) <= set(loras), fname


def test_image_templates_lora_coverage():
    for fname in ("minimax-h3-image.t2i.json", "minimax-h3-image.edit.json",
                  "fineview-h3i-v2.t2i.json", "fineview-h3i-v2.edit.json"):
        data = json.loads((TEMPLATES / fname).read_text(encoding="utf-8"))
        loras = (data.get("lora_policy") or {}).get("compatible_loras") or []
        assert set(IMAGE_LORAS) <= set(loras), fname
        assert "minimax_h3_pdmd_2nfe_comfyui.safetensors" in loras, f"{fname} 遺失原有 LoRA"


def test_model_options_image_list_covers_new_models():
    from app.services.model_options import ModelCatalog
    ids = {o["id"] for o in ModelCatalog().list_options("image")}
    assert {"fineview-h3i-v2", "aisha-qwen-21-nsfw"} <= ids