"""W3669 (takes over unfinished W3655): edge gaps found on top of the W3655 draft."""
from __future__ import annotations

import json

import pytest

from tests.test_e2e_one_shot import _clean_real_routes, _m, wf_path  # noqa: F401
from tests.test_e2e_p2_fix import VALIDATION, _http, _post, _run


# (1) partial ComfyUI shape is not a definite reject: needs known error.type AND real node_errors
@pytest.mark.parametrize("body", [
    {"error": {"type": "prompt_outputs_failed_validation", "message": "m"}},                       # type only
    {"error": {"type": "prompt_outputs_failed_validation", "message": "m"}, "node_errors": {}},    # empty node_errors
    {"node_errors": VALIDATION["node_errors"]},                                                    # node_errors only
    {"error": {"type": "other", "message": "m"}, "node_errors": VALIDATION["node_errors"]},       # unknown type
    {"error": {"type": "prompt_outputs_failed_validation"}, "node_errors": {"1": {"errors": []}}},  # empty errors list
    {"error": {"type": "prompt_outputs_failed_validation"}, "node_errors": {"1": {"errors": ["x"]}}},  # non-dict error
])
def test_partial_comfy_shape_is_unconfirmed(monkeypatch, body):
    cv, http = _post(monkeypatch, exc=_http(400, json.dumps(body).encode()))
    with pytest.raises(cv.ComfyResponseUnknown):
        http.post_json("/prompt", {})


def test_full_comfy_validation_shape_is_definite_reject(monkeypatch):
    cv, http = _post(monkeypatch, exc=_http(400, json.dumps(VALIDATION).encode()))
    with pytest.raises(cv.ComfyPromptRejected):
        http.post_json("/prompt", {})


# (2) secrets in JSON: spaced / escaped values and common key names
@pytest.mark.parametrize("key", ["password", "passwd", "pwd", "authorization", "access_token", "client_secret", "api_key",
                                 "Cookie", "session_token", "X-Api-Key"])
@pytest.mark.parametrize("value", ["hunter2 secret value", 'hun\\"ter2 secret', "hunter2"])
def test_json_secret_values_masked(key, value):
    raw = ('{"%s": "%s", "note": "ok"}' % (key, value)).encode()
    text = _m("e2e_one_shot").mask_body(raw)
    assert "hunter2" not in text and "secret value" not in text and '"note": "ok"' in text


def test_bearer_header_masked():
    text = _m("e2e_one_shot").mask_body(b"Authorization: Bearer abc.DEF-123_xyz\nnext line")
    assert "abc.DEF" not in text and "next line" in text


# (3) spaced POSIX and UNC paths fully masked
@pytest.mark.parametrize("path", ["/home/Test User/Documents/model.safetensors", r"\\\\fake host\\share name\\Test User\\m.bin",
                                  "/srv/Test User/x y/m.bin"])
def test_spaced_posix_and_unc_paths_masked(path):
    text = _m("e2e_one_shot").mask_body(json.dumps({"p": path}).encode())
    for frag in ("Test User", "Documents", "share name", "fake host", "x y", "m.bin", "model.safetensors"):
        assert frag not in text


# (4) dump file <= 64 KiB on disk even with newline translation
@pytest.mark.parametrize("raw", [b"\n" * 70000, b"a\n" * 40000, b'{"password": "x"}\n' * 5000], ids=["nl", "a-nl", "pw-nl"])
async def test_dump_file_on_disk_at_most_64kib(tmp_path, wf_path, raw):
    cv = _m("comfyui_h3_video")
    out = await _run(tmp_path, wf_path, cv.ComfyPromptRejected(400, {}, raw_body=raw))
    dump = tmp_path / "e2e" / out["http_body"].replace("\\", "/").rsplit("/", 1)[-1]
    assert dump.stat().st_size <= 64 * 1024 and b"\r\n" not in dump.read_bytes()


# W3669: masking must stay linear-ish on adversarial 64 KiB bodies (no catastrophic backtracking)
ADVERSARIAL = {"A": b"A" * 65537, "password-rep": b"password" * 8000, "word-dash": b"a-" * 32000, "dots": b"a." * 32000,
               "posix-spaced": b"/a" + b" b" * 30000, "unc-spaced": b"\\\\h" + b" x" * 30000, "email-ish": b"a@" * 30000,
               "url-ish": b"a+" * 32000, "open-quote": b'"password": "' + b"a" * 60000}


@pytest.mark.parametrize("name", sorted(ADVERSARIAL))
def test_mask_body_has_no_catastrophic_backtracking(name):
    import time
    t = time.perf_counter()
    _m("e2e_one_shot").mask_body(ADVERSARIAL[name])
    assert time.perf_counter() - t < 1.0


@pytest.mark.parametrize("key", ["X-" + "very-long-vendor-prefix-" * 3 + "password", "my_db_password", "x-auth-token"])
def test_long_or_prefixed_secret_keys_masked(key):
    text = _m("e2e_one_shot").mask_body(json.dumps({key: "hunter2 value"}).encode())
    assert "hunter2" not in text
