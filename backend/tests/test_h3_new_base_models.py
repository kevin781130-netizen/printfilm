"""W4252：4 顆新 H3 主模型接線（template／專案選單／邏輯模型）——無 GPU、無 DB。"""
from __future__ import annotations

import copy

import pytest

from app.services.comfyui.provider import ComfyUIProviderAdapter
from app.services.comfyui.workflow_registry import compatibility, get_workflow_registry
from app.services.h3_base_models import (BASE_MODELS, LOCAL_VIDEO_CHANNEL, merge_logical_models,
                                         missing_model_files)
from app.services.model_options import ModelCatalog
from app.services.provider_adapters import ProviderConnection, ProviderRequest
from tests.test_comfyui_ref2va_template import _info


@pytest.fixture(autouse=True)
def _isolate_settings_overlay():
    """W4254：種子測試會經 load_model_settings_cache 寫入全域 overlay 與路由快照；此處還原避免污染其他檔案。"""
    from app import config as config_module
    from app.services import model_settings

    saved_overlay = dict(model_settings._overlay)
    saved_snapshot = model_settings._routing_snapshot
    yield
    model_settings._overlay.clear()
    model_settings._overlay.update(saved_overlay)
    model_settings._routing_snapshot = saved_snapshot
    config_module.get_settings.cache_clear()


def _info_with(unets: list[str]) -> dict:
    info = _info()
    info["UNETLoader"]["input"]["required"]["unet_name"] = [unets, {}]
    return info


@pytest.mark.parametrize("m", BASE_MODELS, ids=lambda m: m.model_id)
def test_template_resolves_to_own_unet_file(m):
    t = get_workflow_registry().select(m.model_id, output_type="video", has_reference=True)
    assert t.model_name({"node": "1", "input": "unet_name"}) == m.filename
    assert compatibility(t, _info_with([m.filename]))["status"] == "COMPATIBLE"


@pytest.mark.parametrize("m", BASE_MODELS, ids=lambda m: m.model_id)
def test_missing_file_reports_missing_model(m):
    t = get_workflow_registry().select(m.model_id, output_type="video", has_reference=True)
    res = compatibility(t, _info_with(["other.safetensors"]))
    assert any(p["code"] == "MISSING_MODEL" for p in res["problems"])


def test_models_are_interchangeable_not_bound_to_one():
    reg = get_workflow_registry()
    ids = {reg.select(m.model_id, output_type="video", has_reference=True).workflow_id for m in BASE_MODELS}
    assert len(ids) == len(BASE_MODELS)
    assert reg.select("minimax-h3-ref2va", output_type="video", has_reference=True).model_name(
        {"node": "1", "input": "unet_name"}) == "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors"


def test_turbo_defaults_to_8_steps():
    t = get_workflow_registry().select("h3-handtie-v2-turbo", output_type="video", has_reference=True)
    assert t.data["parameters"]["steps"]["default"] == 8


def test_project_model_options_list_and_validate():
    cat = ModelCatalog()
    ids = {o["id"] for o in cat.list_options("video")}
    for m in BASE_MODELS:
        assert m.model_id in ids and cat.validate_choice("video", m.model_id) == m.model_id
    assert {"minimax-h3-ref2va", "minimax-h3-fl2va"} <= ids


def test_merge_logical_models_idempotent_and_keeps_existing():
    from app.schemas_routing import LogicalModel
    existing = [LogicalModel(id="keep-me", name="x", capability="text")]
    once = merge_logical_models(existing)
    twice = merge_logical_models(once)
    assert [m.id for m in twice] == [m.id for m in once]
    assert existing[0].id == "keep-me" and once[0].id == "keep-me" and len(existing) == 1
    for m in BASE_MODELS:
        lm = next(x for x in once if x.id == m.model_id)
        assert lm.capability == "video" and lm.enabled
        assert [(b.channel_id, b.upstream_model) for b in lm.bindings] == [(LOCAL_VIDEO_CHANNEL, m.model_id)]
        assert [b.id for b in lm.bindings] == [f"{LOCAL_VIDEO_CHANNEL}:{m.model_id}"]


def test_merge_does_not_overwrite_operator_changes():
    from app.schemas_routing import LogicalModel
    mine = LogicalModel(id=BASE_MODELS[0].model_id, name="自訂", capability="video", enabled=False)
    out = merge_logical_models([mine])
    got = [x for x in out if x.id == mine.id]
    assert len(got) == 1 and got[0].name == "自訂" and got[0].enabled is False


def test_missing_model_files(tmp_path, monkeypatch):
    from dataclasses import replace

    from app.services import h3_base_models as hbm

    small = tuple(replace(m, expected_bytes=64) for m in hbm.BASE_MODELS)
    monkeypatch.setattr(hbm, "BASE_MODELS", small)
    assert {m.filename for m in small} == set(missing_model_files(tmp_path))
    (tmp_path / small[0].filename).write_bytes(b"x" * 64)
    assert small[0].filename not in missing_model_files(tmp_path)


# ---- W4254 M3：截檔偵測（大小不符即報缺） ----

def test_missing_model_files_detects_truncated_download(tmp_path, monkeypatch):
    from dataclasses import replace

    from app.services import h3_base_models as hbm

    # 只有 expected_bytes 有值的模型（singularity/handtie/redmix）驗截檔
    sized = [m for m in hbm.BASE_MODELS if m.expected_bytes is not None]
    small = tuple(replace(m, expected_bytes=1024) for m in sized)
    monkeypatch.setattr(hbm, "BASE_MODELS", small)
    sing = small[0]
    assert sing.expected_bytes == 1024
    full = tmp_path / sing.filename
    full.write_bytes(b"x" * 1024)
    assert sing.filename not in missing_model_files(tmp_path)
    full.write_bytes(b"x" * 1023)  # 下載中截檔少 1 byte
    assert sing.filename in missing_model_files(tmp_path)


# ---- W4254 M1：啟動種子寫入 DB（sqlite）＋渠道啟用＋執行期快照可見 ----

async def _seed_engine(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.database import Base
    from app.models_engines import EngineComputeSelectionRow
    from app.models_settings import AppSettings, SystemModelChannelRow

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'seed_test.db').as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all,
                            tables=[AppSettings.__table__, SystemModelChannelRow.__table__,
                                    EngineComputeSelectionRow.__table__])
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def test_startup_seed_writes_models_and_enables_channel(tmp_path):
    """M1①③：種子冪等寫入 logical_models；DB 查詢證實 4 顆出現、渠道啟用；快照可見。"""
    from app.models_settings import AppSettings, SystemModelChannelRow
    from app.services.h3_base_models import LOCAL_VIDEO_CHANNEL, ensure_base_models_seeded
    from app.services.model_settings import get_routing_snapshot

    engine, Session = await _seed_engine(tmp_path)
    async with Session() as db:
        first = await ensure_base_models_seeded(db)
        assert sorted(first["added"]) == sorted(m.model_id for m in BASE_MODELS)
        assert first["channel_changed"] is True
        second = await ensure_base_models_seeded(db)
        assert second["added"] == [] and second["channel_changed"] is False, "第二次種子必須無變化"

        # DB 查詢證實：渠道已啟用、模型清單含 4 顆、能力映射 video
        row = await db.get(SystemModelChannelRow, LOCAL_VIDEO_CHANNEL)
        assert row is not None and bool(row.enabled)
        assert {m.model_id for m in BASE_MODELS} <= set(row.models or [])
        assert row.protocol == "comfyui"
        caps = (row.advanced_config or {}).get("model_capabilities") or {}
        assert all(caps.get(m.model_id) == "video" for m in BASE_MODELS)
        # DB 查詢證實：4 顆邏輯模型寫入 config_json
        app_row = await db.get(AppSettings, "default")
        stored = (app_row.config_json or {}).get("logical_models") or []
        assert {item["id"] for item in stored} >= {m.model_id for m in BASE_MODELS}
        # 執行期路由快照（導演台／composer 入口）看得見且可路由
        snap = get_routing_snapshot()
        for m in BASE_MODELS:
            lm = next((x for x in snap.logical_models if x.id == m.model_id), None)
            assert lm is not None, f"快照缺 {m.model_id}"
            assert lm.capability == "video" and lm.enabled
            assert any(b.channel_id == LOCAL_VIDEO_CHANNEL and b.upstream_model == m.model_id
                       for b in lm.bindings)
    await engine.dispose()


async def test_seed_enables_existing_disabled_channel_without_overwriting_operator(tmp_path):
    """M1②：既有渠道預設關閉→種子啟用；管理員已設的名稱/base_url/其他模型不被覆寫。"""
    from app.models_settings import SystemModelChannelRow
    from app.services.h3_base_models import LOCAL_VIDEO_CHANNEL, ensure_base_models_seeded

    engine, Session = await _seed_engine(tmp_path)
    async with Session() as db:
        db.add(SystemModelChannelRow(id=LOCAL_VIDEO_CHANNEL, name="管理員自設", base_url="http://127.0.0.1:9000",
                                     protocol="comfyui", api_format="comfyui", models=["custom-model"],
                                     enabled=False, sort_order=7))
        await db.commit()
        out = await ensure_base_models_seeded(db)
        assert out["channel_changed"] is True
        row = await db.get(SystemModelChannelRow, LOCAL_VIDEO_CHANNEL)
        assert bool(row.enabled)
        assert row.name == "管理員自設" and row.base_url == "http://127.0.0.1:9000"
        assert "custom-model" in (row.models or [])
        assert {m.model_id for m in BASE_MODELS} <= set(row.models or [])
        # 再種一次：無變化
        again = await ensure_base_models_seeded(db)
        assert again["channel_changed"] is False and again["added"] == []
    await engine.dispose()


# ---- W4254 M2：provider model_family 分支（新 ref2va 吃得到解析度；image 不受影響） ----

from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

import httpx

from app.services.comfyui.provider import _ref2va_dimensions
from tests.test_comfyui_provider import _FakeComfy, _png

_UNET_BY_MODEL = {m.model_id: m.filename for m in BASE_MODELS}


@pytest.mark.parametrize("model_id", [m.model_id for m in BASE_MODELS], ids=lambda x: x)
@pytest.mark.parametrize(("ratio", "resolution", "expected"), [
    ("16:9", "720p", (1280, 720)),
    ("9:16", "480p", (480, 864)),
])
async def test_new_ref2va_templates_receive_resolution_via_family(tmp_path, model_id, ratio, resolution, expected):
    """新 template 經 provider.py:409 的 model_family 分支吃到解析度（真 submit 路徑）。"""
    registry = get_workflow_registry()
    selected = registry.select(model_id, output_type="video", has_reference=True)
    data = deepcopy(selected.data)
    assert data.get("model_family") == "minimax-h3-ref2va", "新 template 必須帶 ref2va family"
    info = _info_with([_UNET_BY_MODEL[model_id]])
    data["prompt"]["850"] = {"class_type": "EmptyMiniMaxH3LatentAV", "inputs": {"width": 864, "height": 480}}
    info["EmptyMiniMaxH3LatentAV"] = {"input": {"required": {"width": ["INT", {}], "height": ["INT", {}]}}}

    class Fake(_FakeComfy):
        def handler(self, request):
            if request.url.path == "/object_info":
                return httpx.Response(200, json=info)
            return super().handler(request)

    fake = Fake()
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)
    (tmp_path / "generated").mkdir()
    (tmp_path / "generated" / "r.png").write_bytes(_png())
    request = ProviderRequest(operation_id="size", capability="video", model_id=model_id, idempotency_key="size",
                              parameters={"prompt": "shot", "reference_images": ["/static/generated/r.png"],
                                          "aspect_ratio": ratio, "resolution": resolution})
    conn = ProviderConnection(provider_id=LOCAL_VIDEO_CHANNEL, protocol="comfyui", api_format="comfyui",
                              base_url="http://127.0.0.1:8188", upstream_model=model_id)
    with patch("app.services.storage.STATIC_ROOT", tmp_path), patch.object(
            registry, "select", return_value=replace(selected, data=data)):
        await adapter.submit(conn, request)

    submitted = fake.submitted[0]["prompt"]
    for node in ("20", "850"):
        values = submitted[node]["inputs"]
        assert (values["width"], values["height"]) == expected, f"{model_id} 節點 {node}"


def test_image_templates_not_matched_by_ref2va_family_branch():
    """image template 的 family 不是 ref2va→:409 分支不套用，解析度行為不受影響。"""
    registry = get_workflow_registry()
    ref2va_ids = {t.workflow_id for t in registry.templates()
                  if (t.data or {}).get("model_family") == "minimax-h3-ref2va"}
    assert ref2va_ids == {"minimax-h3-ref2va.r2v", "h3-singularity-v3-ref2va.r2v",
                          "h3-handtie-v2-turbo.r2v", "h3-sakura-hybrid.r2v",
                          "h3-redmix-a2a-nsfw.r2v"}
    for workflow_id in ("minimax-h3-image.t2i", "minimax-h3-image.edit"):
        t = registry.get(workflow_id)
        assert (t.data or {}).get("model_family") == "minimax-h3-image"
        assert workflow_id not in ref2va_ids


def test_original_ref2va_template_behavior_unchanged():
    """原 template：family 與 workflow_id 不變，_ref2va_dimensions 照常套用（行為不因改動而變）。"""
    data = get_workflow_registry().select("minimax-h3-ref2va", output_type="video", has_reference=True).data
    assert data["workflow_id"] == "minimax-h3-ref2va.r2v"
    assert data.get("model_family") == "minimax-h3-ref2va"
    out = _ref2va_dimensions(deepcopy(data), {"resolution": "720p", "aspect_ratio": "16:9"}, {})
    targets = [list(t) for t in out["parameters"]["width"]["targets"]]
    assert ["20", "width"] in targets and ["20", "height"] in [list(t) for t in out["parameters"]["height"]["targets"]]


# ---- W4256：第 4 顆 RedCraft H3 A2A-RED (NSFW) ----
def test_redmix_is_listed_with_expected_filename():
    m = next((x for x in BASE_MODELS if x.model_id == "h3-redmix-a2a-nsfw"), None)
    assert m is not None, "h3-redmix-a2a-nsfw 未列入 BASE_MODELS"
    assert m.label == "RedCraft H3 A2A-RED (NSFW)"
    assert m.filename == "REDMix-MiniMaxH3-A2Ab1-pruned-int8-convrot-ComfyMCP.safetensors"


def test_redmix_defaults_to_8_steps_and_serves_own_id():
    t = get_workflow_registry().select("h3-redmix-a2a-nsfw", output_type="video", has_reference=True)
    assert t.data["parameters"]["steps"]["default"] == 8  # Lightning8
    assert t.data["served_model_ids"] == ["h3-redmix-a2a-nsfw"]


def test_frontend_video_menu_matches_backend():
    """前端 DEFAULT_MODEL_OVERVIEW 的 video 清單與後端 ModelCatalog 一致（id 與 label）。"""
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "modelOptions.ts"
    text = src.read_text(encoding="utf-8")
    cat = ModelCatalog()
    backend = {o["id"]: o["name"] for o in cat.list_options("video")}
    for m in BASE_MODELS:
        line = next((ln for ln in text.splitlines() if f"id: '{m.model_id}'" in ln), "")
        assert line, f"前端缺少 {m.model_id}"
        assert m.label in line, f"前端 {m.model_id} 名稱與後端不一致"
    assert "h3-redmix-a2a-nsfw" in backend  # 後端清單含第 4 顆
