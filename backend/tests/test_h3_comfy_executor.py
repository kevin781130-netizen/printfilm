"""H3 ComfyExecutor 單元測試：mock HTTP 驗證節點欄位、首段必存 latent、斷鏈拒發、retake、video_gate 互斥。"""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from app.services.h3_comfy_executor import H3ComfyExecutor, DEFAULT_TEMPLATE
from app.services.video_gate import AdaptiveGate, GateProfile


def _make_gate():
    return AdaptiveGate("test_gate", GateProfile(initial=1, maximum=1, minimum=1, grow_by=1, grow_every=1))


class _FakeResp:
    def __init__(self, body=b'{"prompt_id":"p1"}'):
        self._body = body
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def read(self):
        return self._body


def test_template_p03_fields():
    """P0-3: node 201 含 vae 且 latent=["154",1]；202 含 images/audio/fps；203 含 latent=["125",0]。"""
    t = DEFAULT_TEMPLATE
    assert t["201"]["inputs"]["latent"] == ["154", 1]
    assert "vae" in t["201"]["inputs"]
    for k in ("images", "audio", "fps"):
        assert k in t["202"]["inputs"], k
    assert t["203"]["inputs"]["latent"] == ["125", 0]


def test_first_segment_has_node203():
    """首段也必須掛載 node 203 儲存 latent，供第 2 段接力。"""
    assert "203" in DEFAULT_TEMPLATE
    assert DEFAULT_TEMPLATE["203"]["inputs"]["latent"] == ["125", 0]


def test_dispatch_injects_subject_and_add_source():
    gate = _make_gate()
    ex = H3ComfyExecutor(gate=gate)
    with patch("urllib.request.urlopen", return_value=_FakeResp()) as m:
        ex.dispatch_segment("proj1", 1, 1, "hello",
                            subject_definitions={"s1": {"label": "男主"}},
                            add_source_as_reference={"drama": False, "action": True})
        payload = json.loads(m.call_args.args[0].data)["prompt"]
        assert payload["subject_definitions"] == {"s1": {"label": "男主"}}
        assert payload["add_source_as_reference"] == {"drama": False, "action": True}


def test_dispatch_segment_status_tracking():
    gate = _make_gate()
    ex = H3ComfyExecutor(gate=gate)
    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        ex.dispatch_segment("proj1", 1, 1, "hello")
    s = ex.get_segment_status("proj1", 1, 1)
    assert s["status"] == "dispatched"
    assert s["prompt_id"] == "p1"


def test_chain_segment_requires_previous_context():
    gate = _make_gate()
    ex = H3ComfyExecutor(gate=gate)
    with pytest.raises(Exception):
        ex.dispatch_segment("proj1", 1, 2, "hello")
    assert ex.get_segment_status("proj1", 1, 2)["status"] == "failed"


def test_retake_segment():
    gate = _make_gate()
    ex = H3ComfyExecutor(gate=gate)
    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        ex.dispatch_segment("proj1", 1, 1, "hello")
    assert ex.retake_segment("proj1", 1, 1)["status"] == "pending"
    assert ex.get_segment_status("proj1", 1, 1)["status"] == "pending"


def test_video_gate_mutex():
    gate = _make_gate()
    ex = H3ComfyExecutor(gate=gate)
    # gate 空閒時 dispatch 應成功（互斥行為已由 video_gate 測試覆蓋，此處僅確認 executor 能正常使用 gate）
    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        r = ex.dispatch_segment("proj1", 1, 1, "hello")
    assert r["status"] == "dispatched"
    assert ex.get_segment_status("proj1", 1, 1)["status"] == "dispatched"
