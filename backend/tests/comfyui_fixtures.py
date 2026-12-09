"""ComfyUI 測試共用 fixture：與 ComfyUI 0.45 格式相同的最小 object_info（只含兩份 H3 Template 用到的節點）。"""
from __future__ import annotations

PDMD = "minimax_h3_pdmd_2nfe_comfyui.safetensors"
SWAP = "h3_character_swap_v1.5.safetensors"


def _object_info() -> dict:
    """足以驗證兩份 H3 Template 的最小 object_info（格式與 ComfyUI 0.45 相同）。"""
    model, clip, vae, cond, latent, image = ("MODEL", {}), ("CLIP", {}), ("VAE", {}), ("CONDITIONING", {}), ("LATENT", {}), ("IMAGE", {})
    combo = lambda *opts: ["COMBO", {"options": list(opts)}]  # noqa: E731
    return {
        "UNETLoader": {"input": {"required": {"unet_name": [["minimax_h3_image_pruned_w4a8.safetensors"], {}], "weight_dtype": combo("default")}}, "output": ["MODEL"]},
        "CLIPLoader": {"input": {"required": {"clip_name": [["p-h3-image_text_encoder_w4a8.safetensors"], {}], "type": combo("minimax")},
                                 "optional": {"device": combo("default", "cpu")}}, "output": ["CLIP"]},
        "VAELoader": {"input": {"required": {"vae_name": [["minimax_h3_image_vae_fp16.safetensors"], {}]}}, "output": ["VAE"]},
        "MiniMaxH3ImageConditioning": {"input": {"required": {"clip": list(clip), "prompt": ["STRING", {}], "width": ["INT", {}], "height": ["INT", {}]},
                                                 "optional": {"vae": list(vae), "images": ["COMFY_AUTOGROW_V3", {}]}}, "output": ["CONDITIONING", "LATENT"]},
        "ConditioningZeroOut": {"input": {"required": {"conditioning": list(cond)}}, "output": ["CONDITIONING"]},
        "KSampler": {"input": {"required": {"model": list(model), "seed": ["INT", {}], "steps": ["INT", {}], "cfg": ["FLOAT", {}],
                                            "sampler_name": [["euler"], {}], "scheduler": [["simple"], {}], "positive": list(cond),
                                            "negative": list(cond), "latent_image": list(latent), "denoise": ["FLOAT", {}]}}, "output": ["LATENT"]},
        "VAEDecode": {"input": {"required": {"samples": list(latent), "vae": list(vae)}}, "output": ["IMAGE"]},
        "SaveImage": {"input": {"required": {"images": list(image), "filename_prefix": ["STRING", {}]}}, "output": []},
        "LoadImage": {"input": {"required": {"image": [[], {"image_upload": True}]}}, "output": ["IMAGE", "MASK"]},
        "ImageScaleToTotalPixels": {"input": {"required": {"image": list(image), "upscale_method": combo("area"), "megapixels": ["FLOAT", {}],
                                                           "resolution_steps": ["INT", {}]}}, "output": ["IMAGE"]},
        "LoraLoaderModelOnly": {"input": {"required": {"model": list(model), "lora_name": [[PDMD, SWAP], {}], "strength_model": ["FLOAT", {}]}}, "output": ["MODEL"]},
    }
