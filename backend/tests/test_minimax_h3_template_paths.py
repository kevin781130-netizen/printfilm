"""minimax-h3-image 工作流模板的模型目錄契約（純靜態讀 JSON，不碰磁碟上的模型、不需 GPU）。

folder 是 ComfyUI 的邏輯目錄：diffusion_models（實體 models/base）、text_encoders（實體 models/te）、vae（實體 models/vae）。
VAE 檔放在 vae/，不是 base/；模板若把 VAE 寫成 base 會讓 VAELoader 找不到檔案。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "services" / "comfyui" / "templates"
FILES = ["minimax-h3-image.t2i.json", "minimax-h3-image.edit.json"]
EXPECT = {  # role -> (logical folder, loader node class, weights file)
    "diffusion_model": ("diffusion_models", "UNETLoader", "minimax_h3_image_pruned_w4a8.safetensors"),
    "text_encoder": ("text_encoders", "CLIPLoader", "p-h3-image_text_encoder_w4a8.safetensors"),
    "image_vae": ("vae", "VAELoader", "minimax_h3_image_vae_fp16.safetensors"),
}


def _load(name: str) -> dict:
    return json.loads((TEMPLATES / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", FILES)
def test_template_is_valid_json_with_required_models_and_prompt(name):
    t = _load(name)
    assert isinstance(t["required_models"], list) and len(t["required_models"]) == 3
    assert isinstance(t["prompt"], dict)
    assert sorted(m["role"] for m in t["required_models"]) == sorted(EXPECT)


@pytest.mark.parametrize("name", FILES)
def test_vae_folder_is_vae_never_base(name):
    vae = [m for m in _load(name)["required_models"] if m["role"] == "image_vae"]
    assert len(vae) == 1 and vae[0]["folder"] == "vae" and vae[0]["input"] == "vae_name"


@pytest.mark.parametrize("name", FILES)
def test_no_required_model_points_at_the_physical_base_folder(name):
    assert all(m["folder"] != "base" for m in _load(name)["required_models"])


@pytest.mark.parametrize("name", FILES)
def test_core_models_point_at_the_expected_folders_nodes_and_files(name):
    t = _load(name)
    for m in t["required_models"]:
        folder, cls, weights = EXPECT[m["role"]]
        node = t["prompt"][m["node"]]
        assert m["folder"] == folder, m
        assert node["class_type"] == cls, m
        assert node["inputs"][m["input"]] == weights, m
