"""W3635 (GPT6.2 review of 19eb4ad, probes W3633): only a ComfyUI-shaped 4xx is a definite reject; malformed 2xx is
unconfirmed; whitelist-only cause summary; malformed node_errors degrade to the type name; masked raw body dump."""
from __future__ import annotations

import io
import json
import urllib.error

import pytest

from tests.test_e2e_one_shot import FakeComfy, _adapter, _clean_real_routes, _m, wf_path  # noqa: F401

VALIDATION = {"error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation"},
              "node_errors": {"128": {"class_type": "CLIPLoader", "dependent_outputs": ["92"], "errors": [
                  {"type": "value_not_in_list", "message": "Value not in list",
                   "details": "clip_name: 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors' not in ['clip_l.safetensors', "
                              "'p-h3-image_text_encoder_w4a8.safetensors']"}]}}}


def _http(code, raw: bytes):
    return urllib.error.HTTPError("http://127.0.0.1:8189/prompt", code, "x", {}, io.BytesIO(raw))


class _Opener:
    def __init__(self, exc=None, ok=None):
        self.exc, self.ok = exc, ok

    def __call__(self, *a, **k):
        if self.exc:
            raise self.exc
        return io.BytesIO(self.ok)


def _post(monkeypatch, **kw):
    cv = _m("comfyui_h3_video")
    monkeypatch.setattr(cv.urllib.request, "urlopen", _Opener(**kw))
    return cv, cv.UrllibComfyHttp("http://127.0.0.1:8189")


# P2-1: unknown-origin 4xx stays unconfirmed --------------------------------------------------------------
@pytest.mark.parametrize("code", [409, 429, 499, 400, 404])
@pytest.mark.parametrize("raw", [b"<html>busy</html>", b"", b'{"detail": "rate limited"}', b"[1,2]", b'{"error": "x"}'])
def test_4xx_without_comfy_validation_shape_is_unconfirmed(monkeypatch, code, raw):
    cv, http = _post(monkeypatch, exc=_http(code, raw))
    with pytest.raises(cv.ComfyResponseUnknown) as e:
        http.post_json("/prompt", {})
    assert not isinstance(e.value, (ValueError, cv.ComfyPromptRejected)) and e.value.raw_body == raw


# W3655 P2-1: the definite-reject set shrank to real ComfyUI validation shapes.
# The former weak cases (arbitrary error.type, empty/structureless node_errors)
# moved to test_w3655_unknown_origin_json_4xx_is_unconfirmed.
# W3669: only the full shape (known type AND node_errors structure) is a definite reject; partial shapes are
# covered as UNCONFIRMED in test_e2e_p2_fix2.py::test_partial_comfy_shape_is_unconfirmed.
@pytest.mark.parametrize("body", [VALIDATION])
def test_comfy_shaped_4xx_is_a_definite_reject(monkeypatch, body):
    cv, http = _post(monkeypatch, exc=_http(400, json.dumps(body).encode()))
    with pytest.raises(cv.ComfyPromptRejected):
        http.post_json("/prompt", {})


# P2-2: truncated / unparsable 2xx is unconfirmed -----------------------------------------------------------
@pytest.mark.parametrize("ok", [b'{"prompt_id": "ab', b"not json", b"\xff\xfe"])
def test_malformed_2xx_is_unconfirmed(monkeypatch, ok):
    cv, http = _post(monkeypatch, ok=ok)
    with pytest.raises(cv.ComfyResponseUnknown) as e:
        http.post_json("/prompt", {})
    assert not isinstance(e.value, ValueError)


class _Raising(FakeComfy):
    def __init__(self, exc):
        super().__init__()
        self.exc = exc

    def post_json(self, path, body):
        raise self.exc


async def _run(tmp_path, wf_path, exc):
    return await _m("e2e_one_shot").run_one_shot("idea", out_dir=tmp_path / "e2e", authorize_gpu=True,
                                                adapter=_adapter(_Raising(exc), wf_path), wait_timeout=1)


async def test_malformed_2xx_end_to_end_is_unconfirmed_not_retry_safe(tmp_path, wf_path):
    cv = _m("comfyui_h3_video")
    out = await _run(tmp_path, wf_path, cv.ComfyResponseUnknown(200, b'{"prompt_id": "ab'))
    assert (out["cause"], out["retry_safe"]) == ("SUBMIT_UNCONFIRMED", False)


# P2-3: whitelist summary ------------------------------------------------------------------------------------
LEAKS = [r"D:\Profiles\FakePerson\private.dat", r"\\fake-host\share\FakePerson\private.dat",
         "https://demo-user:demo-pass@example.invalid/a", "/srv/FakePerson/x", "10.1.2.3:8188", "token=sk-ABC", "a@b.example"]


@pytest.mark.parametrize("leak", LEAKS)
@pytest.mark.parametrize("quoted", [True, False])
def test_summary_never_echoes_paths_urls_or_secrets(leak, quoted):
    details = f"unet_name: '{leak}' not in []" if quoted else f"{leak} broke"
    body = {"node_errors": {"4": {"class_type": "Loader", "errors": [{"details": details}]}}}
    s = _m("e2e_one_shot").summarize_cause(_m("comfyui_h3_video").ComfyPromptRejected(400, body))
    for frag in ("FakePerson", "fake-host", "demo-user", "demo-pass", "example.invalid", "Profiles", "srv", "10.1.2.3", "ABC",
                 "b.example"):
        assert frag not in s
    assert s.startswith("4 Loader")


def test_summary_keeps_model_basename_node_id_and_class_only():
    s = _m("e2e_one_shot").summarize_cause(_m("comfyui_h3_video").ComfyPromptRejected(400, VALIDATION))
    assert s == "128 CLIPLoader: clip_name 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors'"


def test_summary_basename_from_a_path_value():
    body = {"node_errors": {"127": {"class_type": "UNETLoader",
                                    "errors": [{"details": r"unet_name: 'E:\models\minimax\h3.safetensors' not in []"}]}}}
    s = _m("e2e_one_shot").summarize_cause(_m("comfyui_h3_video").ComfyPromptRejected(400, body))
    assert s == "127 UNETLoader: unet_name 'h3.safetensors'"


@pytest.mark.parametrize("node_id, cls", [("../x", "CLIPLoader"), ("128", "C:\\evil\\Cls"), ("128", "<script>")])
def test_unsafe_node_id_or_class_is_not_echoed(node_id, cls):
    body = {"node_errors": {node_id: {"class_type": cls, "errors": [{"details": "x"}]}}}
    s = _m("e2e_one_shot").summarize_cause(_m("comfyui_h3_video").ComfyPromptRejected(400, body))
    assert "evil" not in s and "../" not in s and "<script>" not in s


# P3-1: malformed node_errors never raise ---------------------------------------------------------------------
@pytest.mark.parametrize("ne", [{"1": {"errors": ["oops"]}}, {"1": "x"}, {"1": {"errors": "x"}}, {"1": {"errors": [None, 3]}},
                                [1, 2], {"1": {"class_type": 5, "errors": [{"details": 7}]}}])
def test_malformed_node_errors_fall_back_to_type_name(ne):
    s = _m("e2e_one_shot").summarize_cause(_m("comfyui_h3_video").ComfyPromptRejected(400, {"node_errors": ne}))
    assert isinstance(s, str) and 0 < len(s) <= 300


# (5) masked raw body dump -------------------------------------------------------------------------------------
async def test_failure_dumps_masked_raw_body(tmp_path, wf_path):
    cv = _m("comfyui_h3_video")
    raw = json.dumps({"node_errors": {"9": {"class_type": "L", "errors": [{"details": " ".join(LEAKS)}]}},
                      "error": {"type": "t"}}).encode()
    out = await _run(tmp_path, wf_path, cv.ComfyPromptRejected(400, json.loads(raw), raw_body=raw))
    dump = tmp_path / "e2e" / out["http_body"].replace("\\", "/").rsplit("/", 1)[-1]
    text = dump.read_text("utf-8")
    assert "node_errors" in text
    for frag in ("FakePerson", "fake-host", "demo-user", "demo-pass", "10.1.2.3", "sk-ABC", "a@b.example", "Profiles"):
        assert frag not in text


async def test_no_raw_body_means_no_dump(tmp_path, wf_path):
    out = await _run(tmp_path, wf_path, TimeoutError("t"))
    assert "http_body" not in out and not list((tmp_path / "e2e").glob("http_body*"))


def test_error_type_alone_unknown_is_unconfirmed(monkeypatch):
    # W3655 P2-1 flip: an arbitrary error.type alone is NOT a ComfyUI validation
    # shape anymore; the known type alone IS (covered in the w3655 section).
    cv, http = _post(monkeypatch, exc=_http(400, json.dumps({"error": {"type": "invalid_prompt", "message": "m"}}).encode()))
    with pytest.raises(cv.ComfyResponseUnknown):
        http.post_json("/prompt", {})


def test_malformed_entries_do_not_drop_valid_nodes():
    ne = {"1": {"errors": ["oops", None, 3]}, "2": "x", **VALIDATION["node_errors"]}
    s = _m("e2e_one_shot").summarize_cause(_m("comfyui_h3_video").ComfyPromptRejected(400, {"node_errors": ne}))
    assert "128 CLIPLoader: clip_name 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors'" in s


class _ExplodingBody(dict):
    def get(self, *a, **k):
        raise RuntimeError("boom")


def test_body_access_that_raises_falls_back_to_type_name():
    class Weird(Exception):
        body = _ExplodingBody()
    assert _m("e2e_one_shot").summarize_cause(Weird()) == "Weird"


# ── W3655: tightened ComfyUI 4xx contract + dump masking/size ───────────────────────────────────────────

@pytest.mark.parametrize("code,body", [
    (409, {"error": {"type": "whatever_from_unknown_origin", "message": "m"}}),
    (429, {"error": {"type": "rate_limited", "message": "m"}, "node_errors": {}}),
    (400, {"node_errors": {"1": {}}}),                      # dict but no node-error structure
    (400, {"error": {"type": "", "message": "m"}}),         # empty type
    (429, {"error": "rate limited"}),                        # error is a string, not dict
])
def test_w3655_unknown_origin_json_4xx_is_unconfirmed(monkeypatch, code, body):
    cv, http = _post(monkeypatch, exc=_http(code, json.dumps(body).encode()))
    with pytest.raises(cv.ComfyResponseUnknown) as e:
        http.post_json("/prompt", {})
    assert e.value.status_code == code and not isinstance(e.value, cv.ComfyPromptRejected)


def test_w3655_known_validation_type_alone_is_unconfirmed(monkeypatch):    # W3669 flip: partial shape
    body = {"error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation"}}
    cv, http = _post(monkeypatch, exc=_http(400, json.dumps(body).encode()))
    with pytest.raises(cv.ComfyResponseUnknown):
        http.post_json("/prompt", {})


def test_w3655_node_errors_structure_alone_is_unconfirmed(monkeypatch):    # W3669 flip: partial shape
    body = {"node_errors": {"3": {"class_type": "KSampler",
                                  "errors": [{"type": "value_not_in_list", "message": "m"}]}}}
    cv, http = _post(monkeypatch, exc=_http(400, json.dumps(body).encode()))
    with pytest.raises(cv.ComfyResponseUnknown):
        http.post_json("/prompt", {})


def test_w3655_json_password_value_masked_across_field_quote():
    raw = json.dumps({"password": "hunter2secret", "note": "ok"}).encode()
    text = _m("e2e_one_shot").mask_body(raw)
    assert "hunter2secret" not in text and "[secret]" in text


def test_w3655_spaced_windows_path_fully_masked():
    text = _m("e2e_one_shot").mask_body(rb'{"p": "C:\Users\Test User\Documents\model.safetensors"}')
    for frag in ("Test User", "Documents", "model.safetensors"):
        assert frag not in text, f"path residue: {text}"


def test_w3655_mask_body_caps_output_at_64kib():
    mb = _m("e2e_one_shot")
    assert len(mb.mask_body(b"A" * (mb.BODY_DUMP_MAX + 1)).encode("utf-8")) <= mb.BODY_DUMP_MAX
    assert len(mb.mask_body(b"\xff\xfe" * 100000).encode("utf-8")) <= mb.BODY_DUMP_MAX


@pytest.mark.parametrize("raw", [
    pytest.param(b"A" * 65537, id="ascii-65537"),
    pytest.param(b"\xff\xfe" * 98305, id="invalid-utf8"),
])
async def test_w3655_dump_file_at_most_64kib(tmp_path, wf_path, raw):
    cv = _m("comfyui_h3_video")
    out = await _run(tmp_path, wf_path, cv.ComfyPromptRejected(400, {}, raw_body=raw))
    dump = tmp_path / "e2e" / out["http_body"].replace("\\", "/").rsplit("/", 1)[-1]
    assert dump.stat().st_size <= 64 * 1024
