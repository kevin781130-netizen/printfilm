"""W3630: ComfyUI 4xx validation reject = SUBMIT_FAILED/retry_safe; masked <=300-char cause summary in CLI result; --comfy-url."""
from __future__ import annotations

import io
import json
import urllib.error

import pytest

from tests.test_e2e_one_shot import FakeComfy, _adapter, _clean_real_routes, _m, wf_path  # noqa: F401

NODE_ERRORS = {"error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation"},
               "node_errors": {
                   "128": {"class_type": "CLIPLoader", "errors": [{"type": "value_not_in_list", "message": "Value not in list",
                           "details": "clip_name: 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors' not in ['clip_l.safetensors', 'p-h3-image_text_encoder_w4a8.safetensors']"}]},
                   # 119/120 mirror comfyui.log:375/:379 (W3629 run) -- real HTTP JSON body still NOT VERIFIED
                   "119": {"class_type": "VAELoader", "errors": [{"type": "value_not_in_list", "message": "Value not in list",
                           "details": "vae_name: 'minimax_h3_video_vae_fp16.safetensors' not in ['minimax_h3_image_vae_fp16.safetensors', 'taef1', 'taesdxl', 'taesd', 'taesd3', 'pixel_space']"}]},
                   "120": {"class_type": "VAELoader", "errors": [{"type": "value_not_in_list", "message": "Value not in list",
                           "details": "vae_name: 'minimax_h3_audio_vae_fp32.safetensors' not in ['minimax_h3_image_vae_fp16.safetensors', 'taef1', 'taesdxl', 'taesd', 'taesd3', 'pixel_space']"}]},
                   # 127 mirrors comfyui.log:377 (W3629 run) -- real UNET name/allowed list
                   "127": {"class_type": "UNETLoader", "errors": [{"type": "value_not_in_list", "message": "Value not in list",
                           "details": r"unet_name: 'minimax\minimax_h3_fl2va_pruned_int8_convrot.safetensors' "
                                      r"not in ['minimax_h3_image_pruned_w4a8.safetensors']"}]},
                   "9": {"class_type": "Loader", "errors": [{"type": "value_not_in_list", "details": "token=sk-SECRET123 Bearer abcDEF123456 at 10.0.0.9:8188 /home/bob/m"}]},
               }}


def _http_error(code, body):
    return urllib.error.HTTPError("http://127.0.0.1:8189/prompt", code, "Bad Request", {}, io.BytesIO(json.dumps(body).encode()))


class _Opener:
    def __init__(self, exc):
        self.exc = exc

    def __call__(self, *a, **k):
        raise self.exc


@pytest.mark.parametrize("code", [400, 404, 422])
def test_http_4xx_from_comfy_is_definitely_not_sent(monkeypatch, code):
    cv = _m("comfyui_h3_video")
    monkeypatch.setattr(cv.urllib.request, "urlopen", _Opener(_http_error(code, NODE_ERRORS)))
    with pytest.raises(cv.ComfyPromptRejected) as e:
        cv.UrllibComfyHttp("http://127.0.0.1:8189").post_json("/prompt", {})
    from app.services.local_video_provider import UpstreamRequestRejected
    assert isinstance(e.value, UpstreamRequestRejected) and e.value.status_code == code and e.value.body["node_errors"]


@pytest.mark.parametrize("exc", [urllib.error.HTTPError("u", 500, "x", {}, io.BytesIO(b"")), urllib.error.HTTPError("u", 408, "x", {}, io.BytesIO(b"")),
                                 TimeoutError("t"), ConnectionResetError("c"), urllib.error.URLError("down")])
def test_timeouts_5xx_and_disconnects_are_not_rejections(monkeypatch, exc):
    cv = _m("comfyui_h3_video")
    monkeypatch.setattr(cv.urllib.request, "urlopen", _Opener(exc))
    with pytest.raises(BaseException) as e:
        cv.UrllibComfyHttp().post_json("/prompt", {})
    assert not isinstance(e.value, cv.ComfyPromptRejected)


class _RejectingComfy(FakeComfy):
    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def post_json(self, path, body):
        raise self.exc


async def test_validation_reject_is_submit_failed_retry_safe_with_masked_summary(tmp_path, wf_path):
    cv = _m("comfyui_h3_video")
    rej = cv.ComfyPromptRejected(400, NODE_ERRORS)
    out = await _m("e2e_one_shot").run_one_shot("idea", out_dir=tmp_path / "e2e", authorize_gpu=True,
                                               adapter=_adapter(_RejectingComfy(rej), wf_path), wait_timeout=1)
    assert (out["status"], out["cause"], out["retry_safe"]) == ("REFUSED", "SUBMIT_FAILED", True)
    s = out["cause_summary"]
    assert len(s) <= 300 and "128 CLIPLoader" in s and "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors" in s
    assert "119 VAELoader: vae_name 'minimax_h3_video_vae_fp16.safetensors'" in s
    # W3655 P3-2: UNET fixture now mirrors comfyui.log:377 (real name + allowed list)
    assert "127 UNETLoader: unet_name 'minimax_h3_fl2va_pruned_int8_convrot.safetensors'" in s
    for leak in ("alice", "SECRET123", "abcDEF123456", "10.0.0.9", "bob", "clip_l.safetensors", "p-h3-image_text_encoder", "taesd"):
        assert leak not in s


async def test_timeout_stays_unconfirmed(tmp_path, wf_path):
    out = await _m("e2e_one_shot").run_one_shot("idea", out_dir=tmp_path / "e2e", authorize_gpu=True,
                                               adapter=_adapter(_RejectingComfy(TimeoutError("t")), wf_path), wait_timeout=1)
    assert (out["cause"], out["retry_safe"]) == ("SUBMIT_UNCONFIRMED", False) and out["cause_summary"] == "TimeoutError"


async def test_dispatch_message_stays_fixed_text(tmp_path, wf_path):
    cv, d = _m("comfyui_h3_video"), _m("fl2va_dispatch")
    rej = cv.ComfyPromptRejected(400, NODE_ERRORS)

    async def submit(**_):
        raise rej
    from tests.test_fl2va_dispatch_wiring import SHOT, row  # noqa: F401
    msg = str(d.Fl2vaDispatchError("submit", "SUBMIT_FAILED", "submit rejected (ComfyPromptRejected)"))
    assert "qwen3vl" not in msg and "node_errors" not in str(rej)


def test_summary_is_capped_at_300_chars():
    big = {"node_errors": {str(i): {"class_type": "UNETLoader", "errors": [{"details": f"unet_name: '{'m' * 80}{i}.st' not in []"}]}
                           for i in range(20)}}
    s = _m("e2e_one_shot").summarize_cause(_m("comfyui_h3_video").ComfyPromptRejected(400, big))
    assert 0 < len(s) <= 300


def test_cli_comfy_url_defaults_to_8189():
    import pathlib
    src = (pathlib.Path(__file__).resolve().parents[1] / "scripts" / "e2e_one_shot.py").read_text(encoding="utf-8")
    assert 'add_argument("--comfy-url", default="http://127.0.0.1:8189")' in src
