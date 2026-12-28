"""W3683: close the two P2 + one P3 found by the W3674/W3675 double review of 9856878."""
from __future__ import annotations

import json
import time

import pytest

from tests.test_e2e_one_shot import _m
from tests.test_e2e_p2_fix import VALIDATION
from tests.test_e2e_p2_fix2 import ADVERSARIAL

GOOD = {"errors": [{"type": "value_not_in_list", "message": "m"}], "class_type": "X"}


def _body(node_errors):
    return {"error": {"type": "prompt_outputs_failed_validation"}, "node_errors": node_errors}


# P2-1: EVERY node must carry a non-empty list of error dicts for a definite reject
@pytest.mark.parametrize("node_errors", [
    {"1": GOOD, "2": {"errors": []}},                    # 1 good + 1 empty
    {"1": GOOD, "2": {"errors": ["junk"]}},              # 1 good + non-dict error
    {"1": GOOD, "2": {"errors": [{"type": 5}]}},         # 1 good + non-str type
    {"1": GOOD, "2": "junk"},                            # 1 good + non-dict node
    {"1": GOOD, "2": {}},                                # 1 good + no errors key
    {"1": {"errors": [{"type": "a"}, "junk"]}},          # one node, mixed errors
])
def test_mixed_node_errors_are_not_definite_reject(node_errors):
    assert _m("comfyui_h3_video").is_comfy_validation_body(_body(node_errors)) is False


def test_all_good_nodes_are_definite_reject():
    cv = _m("comfyui_h3_video")
    assert cv.is_comfy_validation_body(_body({"1": GOOD, "2": GOOD})) is True
    assert cv.is_comfy_validation_body(VALIDATION) is True
    assert cv.is_comfy_validation_body(_body({})) is False


def _mask(text: str) -> str:
    return _m("e2e_one_shot").mask_body(text.encode())


# P2-2: whole Authorization / Proxy-Authorization credential is masked for every scheme
@pytest.mark.parametrize("header", ["Authorization", "authorization", "Proxy-Authorization", "X-Amz-Authorization"])
@pytest.mark.parametrize("value", [
    "Basic QWxhZGRpbjpvcGVuU2VzYW1l",
    "Digest username=\"Mufasa\", realm=\"r\", nonce=\"abc123nonce\", response=\"6629fae49393a05397450978507c4ef1\"",
    "Token abc123tokenvalue",
    "AWS4-HMAC-SHA256 Credential=KEYIDFAKE0000EXAMPLE/20260101/us-east-1/s3/aws4_request, SignedHeaders=host, Signature=fe5f80f77d5fa3beca038a248ff027d0",
    "Negotiate YIIB0gYGKwYBBQUCoIIBxjCCAcKgDTALBgkqhkiG9w0BCQ",
])
def test_authorization_schemes_fully_masked(header, value):
    text = _mask(f"GET /x\n{header}: {value}\nnext: line")
    assert "QWxhZG" not in text and "abc123" not in text and "KEYIDFAKE" not in text and "fe5f80f7" not in text
    assert "Mufasa" not in text and "YIIB0g" not in text and "6629fae4" not in text
    assert "next: line" in text and "GET /x" in text


def test_authorization_in_json_masked_whole_value():
    text = _mask(json.dumps({"Authorization": "Basic QWxhZGRpbjpvcGVu", "note": "ok"}))
    assert "QWxhZG" not in text and '"note": "ok"' in text


# P3-1: long (60-128 char) prefixed/suffixed secret key names are masked
@pytest.mark.parametrize("n", [41, 60, 100, 128, 300])
@pytest.mark.parametrize("shape", ["prefix", "suffix", "both"])
def test_long_key_names_masked(n, shape):
    pad = "v" * n
    key = {"prefix": pad + "_password", "suffix": "api_key_" + pad, "both": pad + "_token_" + pad}[shape]
    for raw in (json.dumps({key: "hunter2 value"}), f"{key}=hunter2", f"{key}: hunter2"):
        assert "hunter2" not in _mask(raw)


def test_non_secret_keys_untouched():
    text = _mask('{"prompt": "a cat", "width": 480, "k" : 1}')
    assert '"prompt": "a cat"' in text and '"width": 480' in text


# zero ReDoS: the long-key path stays linear on adversarial 64 KiB bodies
LONG = {"long-key-colon": b"a" * 60000 + b":", "long-hyphen-key": b"a-" * 32000 + b"password: x",
        "many-seps": b":" * 65000, "many-eq-words": b"a=" * 32000, "ws-then-sep": b" " * 60000 + b":",
        "auth-long": b"authorization: " + b"x" * 60000, "quote-colon": b'":' * 32000,
        "pw-pairs": b"password=a " * 6000, "auth-pairs": b"auth:\n" * 12000}


@pytest.mark.parametrize("name", sorted({**ADVERSARIAL, **LONG}))
def test_mask_body_linear_on_adversarial_inputs(name):
    raw = {**ADVERSARIAL, **LONG}[name]
    t = time.perf_counter()
    _m("e2e_one_shot").mask_body(raw)
    assert time.perf_counter() - t < 1.0
