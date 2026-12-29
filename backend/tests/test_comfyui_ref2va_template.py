"""minimax-h3-ref2va.r2v：ComfyUI 原生節點 Ref2VA Template（video）——路由、槽位修剪、duration→length、節點驗證、提交契約。

不啟動 ComfyUI、不連資料庫（httpx.MockTransport）。
"""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

import httpx
import pytest

from app.services.comfyui.graph import WorkflowError, apply_template, validate_prompt_against_object_info
from app.services.comfyui.provider import ComfyUIProviderAdapter, length_from_duration, register_comfyui_adapter
from app.services.comfyui.workflow_registry import get_workflow_registry
from app.services.provider_adapters import ProviderConnection, ProviderRequest, resolve_provider_request
from tests.test_comfyui_provider import _FakeComfy, _png

MODEL = "minimax-h3-ref2va"
UNET = "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors"
CLIP = "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"
VVAE = "minimax_h3_video_vae_int8_convrot.safetensors"
AVAE = "minimax_h3_audio_vae_fp32.safetensors"


def _conn() -> ProviderConnection:
    return ProviderConnection(provider_id="local-comfyui-video", protocol="comfyui", api_format="comfyui",
                              base_url="http://127.0.0.1:8188", upstream_model=MODEL)


def _template() -> dict:
    return get_workflow_registry().select(MODEL, output_type="video", has_reference=True).data


def _info() -> dict:
    """ComfyUI 0.45 /object_info 中此 Template 用到的節點（檔名取自實機 object_info）。"""
    c = lambda *o: ["COMBO", {"options": list(o)}]  # noqa: E731
    t = lambda n: [n, {}]  # noqa: E731
    info = {
        "UNETLoader": {"input": {"required": {"unet_name": [[UNET], {}], "weight_dtype": c("default")}}},
        "CLIPLoader": {"input": {"required": {"clip_name": [[CLIP], {}], "type": c("minimax")}, "optional": {"device": c("default")}}},
        "VAELoader": {"input": {"required": {"vae_name": [[VVAE, AVAE], {}]}}},
        "LoadImage": {"input": {"required": {"image": [[], {"image_upload": True}]}}},
        "MiniMaxH3ReferenceToVideo": {"input": {
            "required": {"clip": t("CLIP"), "prompt": t("STRING"), "width": t("INT"), "height": t("INT"), "length": t("INT"),
                         "ref_image_size": c("match", "max")},
            "optional": {"vae": t("VAE"), "audio_vae": t("VAE"), "ref_images": ["COMFY_AUTOGROW_V3", {}]}}},
        "RandomNoise": {"input": {"required": {"noise_seed": t("INT")}}},
        "KSamplerSelect": {"input": {"required": {"sampler_name": c("euler", "res_multistep")}}},
        "BasicScheduler": {"input": {"required": {"model": t("MODEL"), "scheduler": c("simple"), "steps": t("INT"), "denoise": t("FLOAT")}}},
        "BasicGuider": {"input": {"required": {"model": t("MODEL"), "conditioning": t("CONDITIONING")}}},
        "SamplerCustomAdvanced": {"input": {"required": {"noise": t("NOISE"), "guider": t("GUIDER"), "sampler": t("SAMPLER"),
                                                         "sigmas": t("SIGMAS"), "latent_image": t("LATENT")}}},
        "VAEDecode": {"input": {"required": {"samples": t("LATENT"), "vae": t("VAE")}}},
        "VAEDecodeAudio": {"input": {"required": {"samples": t("LATENT"), "vae": t("VAE")}}},
        "VHS_VideoCombine": {"input": {"required": {"images": ["IMAGE"], "frame_rate": t("FLOAT"), "loop_count": t("INT"),
                                                     "filename_prefix": t("STRING"), "format": [["video/h264-mp4"]]},
                                       "optional": {"audio": ["AUDIO"]}}},
    }
    outs = {"UNETLoader": ["MODEL"], "CLIPLoader": ["CLIP"], "VAELoader": ["VAE"], "LoadImage": ["IMAGE", "MASK"],
            "MiniMaxH3ReferenceToVideo": ["CONDITIONING", "LATENT"], "RandomNoise": ["NOISE"], "KSamplerSelect": ["SAMPLER"],
            "BasicScheduler": ["SIGMAS"], "BasicGuider": ["GUIDER"], "SamplerCustomAdvanced": ["LATENT", "LATENT"],
            "VAEDecode": ["IMAGE"], "VAEDecodeAudio": ["AUDIO"], "VHS_VideoCombine": []}
    for name, value in info.items():
        value["output"] = outs[name]
    return info


def test_resolve_comfyui_video_for_ref2va_model_finds_trusted_adapter():
    register_comfyui_adapter()  # ark.py 匯入時註冊；此處明確呼叫以隔離測試
    request = ProviderRequest(operation_id="op", capability="video", model_id=MODEL, parameters={"prompt": "x"})
    adapter, features = resolve_provider_request(_conn(), request)
    assert "video" in features.supported_capabilities and adapter.adapter_id == "comfyui.workflow.v1"


def test_template_uses_only_native_nodes_and_local_model_files():
    data = _template()
    classes = {n["class_type"] for n in data["prompt"].values()}
    assert not any(c.startswith("FeiHou") for c in classes)
    assert "MiniMaxH3ReferenceToVideo" in classes and "VHS_VideoCombine" in classes and "VAEDecodeAudio" in classes
    assert data["prompt"]["1"]["inputs"]["unet_name"] == UNET and data["prompt"]["2"]["inputs"]["clip_name"] == CLIP
    assert data["prompt"]["3"]["inputs"]["vae_name"] == VVAE and data["prompt"]["4"]["inputs"]["vae_name"] == AVAE
    assert data["outputs"] == [{"node": "28", "kind": "video"}]


def test_template_validates_against_object_info_with_one_and_four_references():
    data = _template()
    for refs in (["a.png"], ["a.png", "b.png", "c.png", "d.png"]):
        applied = apply_template(data, {"prompt": "夜景", "length": 124}, reference_names=refs)
        assert list(validate_prompt_against_object_info(applied.prompt, _info())) == []


def test_unused_reference_slots_are_pruned_with_their_links():
    data = _template()
    applied = apply_template(data, {"prompt": "x"}, reference_names=["a.png", "b.png"])
    prompt = applied.prompt
    assert [k for k in prompt if prompt[k]["class_type"] == "LoadImage"] == ["11", "12"]
    keys = sorted(k for k in prompt["20"]["inputs"] if k.startswith("ref_images."))
    assert keys == ["ref_images.ref_image_1", "ref_images.ref_image_2"]
    assert prompt["11"]["inputs"]["image"] == "a.png"
    with pytest.raises(WorkflowError):
        apply_template(data, {"prompt": "x"}, reference_names=[])  # 第 1 張必填


@pytest.mark.parametrize("seconds,length", [(5, 124), (10, 243), (3, 73), (0, 5), (None, 124), ("bad", 124), (60, 362)])
def test_length_from_duration_follows_official_expression(seconds, length):
    assert length_from_duration(seconds) == length


async def test_submit_video_passes_duration_as_length_and_prunes_extra_slots(tmp_path):
    class Fake(_FakeComfy):
        def handler(self, request):
            if request.url.path == "/object_info":
                return httpx.Response(200, json=_info())
            return super().handler(request)

    fake = Fake()
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)
    (tmp_path / "generated").mkdir()
    (tmp_path / "generated" / "r.png").write_bytes(_png())
    request = ProviderRequest(operation_id="v1", capability="video", model_id=MODEL, idempotency_key="v1",
                              parameters={"prompt": "走進霧中", "duration": 10, "reference_images": ["/static/generated/r.png"]})
    with patch("app.services.storage.STATIC_ROOT", tmp_path):
        result = await adapter.submit(_conn(), request)
    assert result.status == "queued"
    sent = fake.submitted[0]["prompt"]
    assert sent["20"]["inputs"]["length"] == 243 and sent["20"]["inputs"]["prompt"] == "走進霧中"
    assert [k for k in sent if sent[k]["class_type"] == "LoadImage"] == ["11"]
    assert "ref_images.ref_image_2" not in sent["20"]["inputs"]
    assert result.metadata["workflow"] == "minimax-h3-ref2va.r2v@1.0.0"


def _slots(**params):
    return ComfyUIProviderAdapter._slot_references(get_workflow_registry().select(MODEL, output_type="video", has_reference=True), params)


def test_first_frame_alone_fills_first_reference_slot():
    assert _slots(first_frame="/static/a.png") == ["/static/a.png"]


def test_first_frame_precedes_reference_media_and_last_frame_follows():
    got = _slots(first_frame="/static/f.png", reference_images=["/static/r1.png", "/static/r2.png"], last_frame="/static/l.png")
    assert got == ["/static/f.png", "/static/r1.png", "/static/r2.png", "/static/l.png"]


def test_too_many_frames_still_rejected_not_silently_dropped():
    with pytest.raises(WorkflowError) as exc:
        _slots(first_frame="/s/f.png", reference_images=["/s/1.png", "/s/2.png", "/s/3.png"], last_frame="/s/l.png")
    assert exc.value.code == "REFERENCE_UNSUPPORTED"


async def test_submit_with_first_frame_and_reference_media_builds_valid_prompt(tmp_path):
    class Fake(_FakeComfy):
        def handler(self, request):
            if request.url.path == "/object_info":
                return httpx.Response(200, json=_info())
            return super().handler(request)

    fake = Fake()
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)
    (tmp_path / "generated").mkdir()
    for n in ("f", "r"):
        (tmp_path / "generated" / f"{n}.png").write_bytes(_png() + n.encode())
    request = ProviderRequest(operation_id="v2", capability="video", model_id=MODEL, idempotency_key="v2",
                              parameters={"prompt": "走", "first_frame": "/static/generated/f.png",
                                          "reference_images": ["/static/generated/r.png"]})
    with patch("app.services.storage.STATIC_ROOT", tmp_path):
        result = await adapter.submit(_conn(), request)
    assert result.status == "queued"
    sent = fake.submitted[0]["prompt"]
    assert sorted(k for k in sent if sent[k]["class_type"] == "LoadImage") == ["11", "12"]
    assert validate_prompt_against_object_info(sent, _info()) == []

@pytest.mark.parametrize(("ratio", "resolution", "explicit", "expected"), [
    ("9:16", "480p", {}, (480, 864)),
    ("9:16", "720p", {}, (720, 1280)),
    ("16:9", "480p", {}, (864, 480)),
    ("16:9", "720p", {}, (1280, 720)),
    ("1:1", "480p", {}, (640, 640)),
    ("1:1", "720p", {}, (960, 960)),
    ("3:4", "480p", {}, (480, 640)),
    ("4:3", "720p", {}, (960, 720)),
    ("9:16", "720p", {"width": 512, "height": 768}, (512, 768)),
])
async def test_submit_ref2va_size_reaches_all_dimension_nodes(tmp_path, ratio, resolution, explicit, expected):
    registry = get_workflow_registry()
    selected = registry.select(MODEL, output_type="video", has_reference=True)
    data = deepcopy(selected.data)
    info = _info()
    # The built-in workflow has no separate latent node; also cover a template variant with one.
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
    request = ProviderRequest(operation_id="size", capability="video", model_id=MODEL, idempotency_key="size",
                              parameters={"prompt": "shot", "reference_images": ["/static/generated/r.png"],
                                          "aspect_ratio": ratio, "resolution": resolution, **explicit})
    with patch("app.services.storage.STATIC_ROOT", tmp_path), patch.object(
        registry, "select", return_value=replace(selected, data=data),
    ):
        await adapter.submit(_conn(), request)

    submitted = fake.submitted[0]["prompt"]
    for node in ("20", "850"):
        values = submitted[node]["inputs"]
        assert (values["width"], values["height"]) == expected
