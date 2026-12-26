"""Tests for CharacterTurnaroundService.

Mock-compatible: all ComfyUI HTTP calls are stubbed so the test suite
runs without a live ComfyUI instance.  The service logic (gate, persistence,
approval, fail-closed keyframe generation) is exercised end-to-end.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import httpx
import pytest

# The service under test
from app.services.character_turnaround_service import (
    CharacterTurnaroundService,
    TurnaroundSpec,
    LockRecord,
    _spec_path,
    _lock_path,
    _read_spec,
    _write_spec,
    _read_lock,
    _write_lock,
    _delete_spec,
    _delete_lock,
    video_gate,  # noqa: F401 import for resetting state
)

# ----------------------------------------------------------------------------
# Helpers: test doubles for ComfyUI HTTP
# ----------------------------------------------------------------------------


class MockComfyHTTP:
    """Stub ComfyUI /prompt and /history endpoints for testing.

    Stores submitted prompts and returned mock responses so tests can
    verify service behaviour without a real ComfyUI server.
    """

    def __init__(self) -> None:
        self._prompts: dict[int, dict] = {}  # prompt_id -> payload
        self._history: dict[int, dict] = {}  # prompt_id -> mock history entry
        self._next_prompt_id = 1

    def post_prompt(self, payload: dict) -> dict:
        """Simulate POST /prompt.  Return a mock prompt_id."""
        pid = self._next_prompt_id
        self._next_prompt_id += 1
        self._prompts[pid] = payload
        # Return mock ComfyUI response
        return {"prompt_id": pid, "status": "queued"}

    def get_history(self, prompt_id: int) -> dict:
        """Simulate GET /history/<prompt_id>."""
        return self._history.get(prompt_id, {})


# Create a shared mock instance for this module
_mock = MockComfyHTTP()


@pytest.fixture(autouse=True, scope="function")
def _mock_httpx(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace httpx with our mock for each test function.

    The service's request_turnaround no longer depends on video_gate.slot,
    so no gate patching is needed.
    """

    # Save original httpx module reference for restore later
    global _original_httpx_module
    _original_httpx_module = httpx

    class _MockHttpx:
        """Minimal mock of httpx with post/get that mimics the real API."""

        class _PostResponse:
            def __init__(self, json_data: dict, status_code: int = 200):
                self._json_data = json_data
                self.status_code = status_code

            def json(self) -> dict:
                return self._json_data

            def raise_for_status(self) -> None:
                pass  # always succeed in mock

        class _GetResponse:
            def __init__(self, json_data: dict = None, status_code: int = 200):
                self._json_data = json_data or {}
                self.status_code = status_code

            def json(self) -> dict:
                return self._json_data

            def raise_for_status(self) -> None:
                pass  # always succeed in mock

        def __init__(self):
            self._next_pid = 1
            self._history_storage: dict[int, dict] = {}

        def post(self, url: str, json: dict = None, timeout: float = 30.0) -> _PostResponse:
            """Simulate POST /prompt. Return a mock prompt_id."""
            pid = self._next_pid
            self._next_pid += 1
            payload = json or {}
            # Store in module-level mock for history queries
            _mock._history[pid] = {}
            # Real ComfyUI answers POST /prompt with {"prompt_id": ..., ...}
            return self._PostResponse({"prompt_id": pid, "status": "queued", "echo": payload}, 200)

        def get(self, url: str, timeout: float = 30.0) -> _GetResponse:
            """Simulate GET /history/<prompt_id>."""
            # Extract prompt_id from URL (e.g., /history/42)
            pid = 0
            try:
                parts = url.strip("/").split("/")
                if parts and parts[-1].isdigit():
                    pid = int(parts[-1])
            except Exception:
                pass
            return self._GetResponse(_mock._history.get(pid, {}), 200)

    # Replace the httpx reference in the service module's namespace
    import app.services.character_turnaround_service as svc_mod

    # Store original so we can restore
    svc_mod._original_httpx = getattr(svc_mod, "httpx", httpx)

    # Assign our mock class; the service code uses `httpx.post(...)` and `httpx.get(...)`
    # which will now resolve to our mock methods via the class instance.
    svc_mod.httpx = _MockHttpx()

    yield

    # Restore original httpx after test
    if hasattr(svc_mod, "_original_httpx"):
        svc_mod.httpx = svc_mod._original_httpx


# ----------------------------------------------------------------------------
# Test fixture: temporary project/character directories
# ----------------------------------------------------------------------------


@pytest.fixture
def service() -> CharacterTurnaroundService:
    """Fresh service instance per test."""
    # Ensure cache dirs are clean
    _TURNAROUND_DIR = Path("turnaround_cache")
    _LOCK_DIR = Path("turnaround_locks")
    for p in [_TURNAROUND_DIR, _LOCK_DIR]:
        if p.is_dir():
            import shutil
            shutil.rmtree(p)
        p.mkdir(parents=True, exist_ok=True)
    return CharacterTurnaroundService()


# ----------------------------------------------------------------------------
# Tests: request_turnaround
# ----------------------------------------------------------------------------


def test_request_turnaround_basic(service: CharacterTurnaroundService) -> None:
    """Basic request_turnaround returns queued status with prompt_ids."""
    result = service.request_turnaround(
        project_id=1,
        character_id=10,
        prompt="a beautiful character portrait",
        costume_version="costume_A",
        seed=42,
    )

    assert result["status"] == "queued"
    assert "task_id" in result
    assert isinstance(result["prompt_ids"], list)
    assert len(result["prompt_ids"]) == 3  # front, side, back
    # Persisted spec should exist
    spec = _read_spec(1, 10)
    assert spec is not None
    assert spec.status == "queued"
    assert spec.task_id == result["task_id"]
    assert len(spec.prompt_ids) == 3


def test_request_turnaround_no_seed(service: CharacterTurnaroundService) -> None:
    """ request_turnaround works without an explicit seed. """
    result = service.request_turnaround(
        project_id=1,
        character_id=20,
        prompt="full body shot",
        costume_version="costume_B",
    )
    assert result["status"] == "queued"
    assert len(result["prompt_ids"]) == 3
    spec = _read_spec(1, 20)
    assert spec is not None
    assert spec.status == "queued"


# ----------------------------------------------------------------------------
# Tests: get_turnaround_status
# ----------------------------------------------------------------------------


def test_get_turnaround_status_completed(service: CharacterTurnaroundService) -> None:
    """get_turnaround_status returns completed when image_paths exist."""
    # First create a spec (request_turnaround does this)
    service.request_turnaround(
        project_id=1,
        character_id=30,
        prompt="test prompt",
        costume_version="cv1",
    )
    # Mock a completed history entry via the module-level mock
    _mock._history[1] = {
        "output": {
            "images": {
                "front.png": {"size": [512, 512]},
                "side.png": {"size": [512, 512]},
                "back.png": {"size": [512, 512]},
            }
        },
        "status": "completed",
    }
    status = service.get_turnaround_status(task_id="turnaround-1")
    assert status["status"] == "completed"
    assert len(status["image_paths"]) == 3


def test_get_turnaround_status_pending(service: CharacterTurnaroundService) -> None:
    """get_turnaround_status returns pending when no history yet."""
    status = service.get_turnaround_status(task_id="nonexistent-123")
    assert status["status"] == "pending"
    assert status["image_paths"] == []


# ----------------------------------------------------------------------------
# Tests: approve_and_lock_turnaround
# ----------------------------------------------------------------------------


def test_approve_and_lock_valid(service: CharacterTurnaroundService) -> None:
    """Valid approval creates lock record and marks spec as locked."""
    # First, create a turnaround spec
    service.request_turnaround(
        project_id=1,
        character_id=40,
        prompt="test prompt",
        costume_version="cv1",
    )

    # Now approve and lock
    approved = [
        {"filename": "front.jpg", "sha256": "a" * 64},
        {"filename": "side.jpg", "sha256": "b" * 64},
        {"filename": "back.jpg", "sha256": "c" * 64},
    ]
    result = service.approve_and_lock_turnaround(
        project_id=1,
        character_id=40,
        costume_version="cv1",
        approved_images=approved,
    )

    assert result["status"] == "locked"
    assert "lock_hash" in result
    assert len(result["lock_hash"]) == 64

    # Spec should now be locked
    spec = _read_spec(1, 40)
    assert spec is not None
    assert spec.status == "locked"

    # Lock record should exist on disk
    lock = _read_lock(1, 40)
    assert lock is not None
    assert lock.lock_hash == result["lock_hash"]
    assert len(lock.approved_images) == 3


def test_approve_too_many_images(service: CharacterTurnaroundService) -> None:
    """Approval with > MAX_REFERENCE_IMAGES raises ValueError."""
    service.request_turnaround(
        project_id=1,
        character_id=41,
        prompt="test",
        costume_version="cv1",
    )
    too_many = [
        {"filename": f"img{i}.jpg", "sha256": hex(i)[:64]}
        for i in range(12)  # exceeds 9
    ]
    with pytest.raises(ValueError, match="exceeds MAX_REFERENCE_IMAGES"):
        service.approve_and_lock_turnaround(
            project_id=1,
            character_id=41,
            costume_version="cv1",
            approved_images=too_many,
        )


def test_approve_bad_sha256(service: CharacterTurnaroundService) -> None:
    """Approval with invalid sha256 raises ValueError."""
    service.request_turnaround(
        project_id=1,
        character_id=42,
        prompt="test",
        costume_version="cv1",
    )
    bad_approved = [
        {"filename": "front.jpg", "sha256": "not-hex-and-too-short"},
    ]
    with pytest.raises(ValueError, match="invalid sha256"):
        service.approve_and_lock_turnaround(
            project_id=1,
            character_id=42,
            costume_version="cv1",
            approved_images=bad_approved,
        )


def test_approve_empty_list(service: CharacterTurnaroundService) -> None:
    """Approval with empty list raises ValueError."""
    service.request_turnaround(
        project_id=1,
        character_id=43,
        prompt="test",
        costume_version="cv1",
    )
    with pytest.raises(ValueError, match="non-empty list"):
        service.approve_and_lock_turnaround(
            project_id=1,
            character_id=43,
            costume_version="cv1",
            approved_images=[],
        )


# ----------------------------------------------------------------------------
# Tests: generate_shot_keyframe (fail-closed)
# ----------------------------------------------------------------------------


def test_generate_shot_keyframe_all_locked(service: CharacterTurnaroundService) -> None:
    """generate_shot_keyframe succeeds when all chars are locked with 3 views."""
    # Create specs for 2 characters and approve+lock both
    for cid in [50, 51]:
        service.request_turnaround(project_id=1, character_id=cid, prompt="prompt", costume_version="cv1")
        approved = [
            {"filename": "front.jpg", "sha256": "a" * 64},
            {"filename": "side.jpg", "sha256": "b" * 64},
            {"filename": "back.jpg", "sha256": "c" * 64},
        ]
        service.approve_and_lock_turnaround(
            project_id=1, character_id=cid, costume_version="cv1", approved_images=approved
        )

    result = service.generate_shot_keyframe(
        project_id=1,
        shot_id="shot_001",
        character_ids=[50, 51],
        prompt="group portrait",
    )
    assert result["status"] == "queued"
    assert "task_id" in result
    assert len(result["prompt_ids"]) >= 1


def test_generate_shot_keyframe_unlocked_character_fails(service: CharacterTurnaroundService) -> None:
    """generate_shot_keyframe fails if any character is not locked."""
    # Create spec for char 52 but do NOT approve/lock it
    service.request_turnaround(project_id=1, character_id=52, prompt="prompt", costume_version="cv1")

    with pytest.raises(RuntimeError, match="has no turnaround spec|is not locked"):
        service.generate_shot_keyframe(
            project_id=1,
            shot_id="shot_002",
            character_ids=[52],
            prompt="portrait",
        )


def test_generate_shot_keyframe_missing_views_fails(service: CharacterTurnaroundService) -> None:
    """generate_shot_keyframe fails if a locked character has < 3 approved images."""
    # Create spec for char 53, approve with only 2 images (insufficient)
    service.request_turnaround(project_id=1, character_id=53, prompt="prompt", costume_version="cv1")
    approved_two = [
        {"filename": "front.jpg", "sha256": "a" * 64},
        {"filename": "side.jpg", "sha256": "b" * 64},
        # missing back.jpg
    ]
    service.approve_and_lock_turnaround(
        project_id=1, character_id=53, costume_version="cv1", approved_images=approved_two
    )

    with pytest.raises(RuntimeError, match="only .* approved images; need 3"):
        service.generate_shot_keyframe(
            project_id=1,
            shot_id="shot_003",
            character_ids=[53],
            prompt="portrait",
        )


# ----------------------------------------------------------------------------
# Tests: persistent state round-trip
# ----------------------------------------------------------------------------


def test_spec_persists_on_disk(service: CharacterTurnaroundService) -> None:
    """Turnaround spec file exists and can be read back after write."""
    service.request_turnaround(
        project_id=7,
        character_id=100,
        prompt="disk test",
        costume_version="cv1",
    )
    spec_path = _spec_path(7, 100)
    assert spec_path.is_file()
    # Read back
    data = json.loads(spec_path.read_text(encoding="utf-8"))
    assert "project_id" in data
    assert data["project_id"] == 7
    assert data["character_id"] == 100


def test_lock_persists_on_disk(service: CharacterTurnaroundService) -> None:
    """Lock record file exists and can be read back after write."""
    service.request_turnaround(
        project_id=7, character_id=200, prompt="lock test", costume_version="cv1"
    )
    approved = [
        {"filename": "front.jpg", "sha256": "a" * 64},
        {"filename": "side.jpg", "sha256": "b" * 64},
        {"filename": "back.jpg", "sha256": "c" * 64},
    ]
    service.approve_and_lock_turnaround(
        project_id=7, character_id=200, costume_version="cv1", approved_images=approved
    )
    lock_path = _lock_path(7, 200)
    assert lock_path.is_file()
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    assert data["lock_hash"] != ""
    assert len(data["lock_hash"]) == 64


# ----------------------------------------------------------------------------
# Tests: fail-closed invariants (no ComfyUI dependency)
# ----------------------------------------------------------------------------


def test_approve_and_lock_roundtrip_hash(service: CharacterTurnaroundService) -> None:
    """Lock hash is deterministically reproducible."""
    service.request_turnaround(
        project_id=1, character_id=10, prompt="hash test", costume_version="cv1"
    )
    approved = [
        {"filename": "f.jpg", "sha256": "0123456789abcdef" * 4},  # 64 hex chars
        {"filename": "s.jpg", "sha256": "fedcba9876543210" * 4},
    ]
    result1 = service.approve_and_lock_turnaround(
        project_id=1, character_id=10, costume_version="cv1", approved_images=approved
    )
    # Read lock file and recompute
    lock = _read_lock(1, 10)
    assert lock is not None
    # Recompute using the same method
    import hashlib
    payload = json.dumps(
        {
            "project_id": 1,
            "character_id": 10,
            "costume_version": "cv1",
            "approved_images": lock.approved_images,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    expected_hash = hashlib.sha256(payload).hexdigest()
    assert lock.lock_hash == expected_hash == result1["lock_hash"]


def test_generate_shot_keyframe_empty_character_ids_fails(service: CharacterTurnaroundService) -> None:
    """generate_shot_keyframe with empty character_ids list raises error."""
    # This exercises the for-loop: no characters → loop doesn't run → should still
    # succeed or handle gracefully; currently the impl expects at least one char.
    # The test documents the current behaviour.
    with pytest.raises((RuntimeError, Exception)):
        service.generate_shot_keyframe(
            project_id=1,
            shot_id="empty",
            character_ids=[],
            prompt="nothing",
        )


# ----------------------------------------------------------------------------
# Tests: real ComfyUI API workflow payload (live-test P1 regression pins)
#
# The legacy request_turnaround submitted the stub body {"seed","text","view"}
# which is not a ComfyUI node graph; real ComfyUI answered HTTP 500.  These
# tests pin: /prompt bodies are real API node maps, defaults are 2304x1536
# @ 6 steps, prompt/seed/view are injected, the workflow file is overridable
# (never bound to a single model path) and loading fails closed.
# ----------------------------------------------------------------------------

from app.services.character_turnaround_service import (  # noqa: E402
    TURNAROUND_DEFAULT_HEIGHT,
    TURNAROUND_DEFAULT_STEPS,
    TURNAROUND_DEFAULT_WIDTH,
    _inject_turnaround_params,
    _turnaround_workflow_path,
    _workflow_to_api_nodes,
)


def _capture_prompt_payloads(monkeypatch: pytest.MonkeyPatch) -> list:
    """Capture every JSON body the service POSTs to ComfyUI /prompt."""
    import app.services.character_turnaround_service as svc_mod

    captured: list = []
    real_post = svc_mod.httpx.post

    def _capturing_post(url, json=None, timeout=30.0):
        captured.append(json)
        return real_post(url, json=json, timeout=timeout)

    monkeypatch.setattr(svc_mod.httpx, "post", _capturing_post)
    return captured


def test_request_turnaround_submits_real_api_node_graph(
    service: CharacterTurnaroundService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /prompt bodies are real ComfyUI API node maps (old stub is gone)."""
    captured = _capture_prompt_payloads(monkeypatch)
    service.request_turnaround(
        project_id=1,
        character_id=10,
        prompt="a knight in silver armor",
        costume_version="cv1",
        seed=42,
    )

    assert len(captured) == 3  # front, side, back
    for payload in captured:
        assert set(payload) == {"prompt", "client_id"}
        body = payload["prompt"]
        assert isinstance(body, dict) and body, "payload must be a node map"
        for nid, node in body.items():
            assert isinstance(node, dict)
            assert isinstance(node.get("class_type"), str) and node["class_type"]
            assert isinstance(node.get("inputs"), dict)
        # The legacy non-node-graph stub keys must never appear at top level.
        assert "view" not in body


def test_request_turnaround_defaults_2304x1536_6steps(
    service: CharacterTurnaroundService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """User-fixed defaults: width 2304, height 1536, steps 6 on every view."""
    captured = _capture_prompt_payloads(monkeypatch)
    service.request_turnaround(
        project_id=1, character_id=11, prompt="full body", costume_version="cv1", seed=7
    )

    assert len(captured) == 3
    for payload in captured:
        body = payload["prompt"]
        size_nodes = [n for n in body.values() if "width" in n["inputs"]]
        step_nodes = [n for n in body.values() if "steps" in n["inputs"]]
        assert size_nodes and step_nodes
        assert size_nodes[0]["inputs"]["width"] == TURNAROUND_DEFAULT_WIDTH == 2304
        assert size_nodes[0]["inputs"]["height"] == TURNAROUND_DEFAULT_HEIGHT == 1536
        assert step_nodes[0]["inputs"]["steps"] == TURNAROUND_DEFAULT_STEPS == 6


def test_request_turnaround_injects_prompt_seed_and_view(
    service: CharacterTurnaroundService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prompt text, seed and per-view markers are injected into the graph."""
    captured = _capture_prompt_payloads(monkeypatch)
    service.request_turnaround(
        project_id=1,
        character_id=12,
        prompt="warrior in red armor",
        costume_version="cv1",
        seed=42,
    )

    texts = []
    for payload, view in zip(captured, ["front", "side", "back"]):
        body = payload["prompt"]
        text_nodes = [n for n in body.values() if "text" in n["inputs"]]
        seed_nodes = [
            n for n in body.values() if "noise_seed" in n["inputs"] or "seed" in n["inputs"]
        ]
        assert len(text_nodes) == 1 and len(seed_nodes) == 1
        assert "warrior in red armor" in text_nodes[0]["inputs"]["text"]
        assert f"({view} view)" in text_nodes[0]["inputs"]["text"]
        seed_val = seed_nodes[0]["inputs"].get(
            "noise_seed", seed_nodes[0]["inputs"].get("seed")
        )
        assert seed_val == 42
        texts.append(text_nodes[0]["inputs"]["text"])
    assert len(set(texts)) == 3  # three views produce three distinct prompts


def test_turnaround_workflow_env_override(
    service: CharacterTurnaroundService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """FILMPRINT_TURNAROUND_WORKFLOW swaps the template (not bound to MiniMax)."""
    custom = {
        "11": {
            "class_type": "StubTextEncode",
            "inputs": {"text": "placeholder", "clip": ["12", 0]},
        },
        "12": {"class_type": "StubCLIPLoader", "inputs": {"clip_name": "stub.safetensors"}},
        "21": {"class_type": "StubNoise", "inputs": {"noise_seed": 0}},
        "22": {
            "class_type": "StubLatent",
            "inputs": {"width": 512, "height": 512, "batch_size": 1},
        },
        "31": {"class_type": "StubScheduler", "inputs": {"steps": 20, "model": ["12", 0]}},
    }
    wf = tmp_path / "custom_turnaround.json"
    wf.write_text(json.dumps(custom), encoding="utf-8")
    monkeypatch.setenv("FILMPRINT_TURNAROUND_WORKFLOW", str(wf))

    captured = _capture_prompt_payloads(monkeypatch)
    service.request_turnaround(
        project_id=1,
        character_id=13,
        prompt="warrior in red armor",
        costume_version="cv1",
        seed=42,
    )

    body = captured[0]["prompt"]
    class_types = {n["class_type"] for n in body.values()}
    assert "StubTextEncode" in class_types
    assert "UNETLoader" not in class_types  # MiniMax template must not be used
    assert body["11"]["inputs"]["text"] == "warrior in red armor (front view)"
    assert body["21"]["inputs"]["noise_seed"] == 42
    assert body["22"]["inputs"]["width"] == 2304
    assert body["22"]["inputs"]["height"] == 1536
    assert body["31"]["inputs"]["steps"] == 6


def test_turnaround_workflow_missing_file_fail_closed(
    service: CharacterTurnaroundService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing workflow file fails closed before any POST is issued."""
    captured = _capture_prompt_payloads(monkeypatch)
    monkeypatch.setenv("FILMPRINT_TURNAROUND_WORKFLOW", "does-not-exist.json")
    with pytest.raises(RuntimeError, match="submission failed"):
        service.request_turnaround(
            project_id=1, character_id=14, prompt="x", costume_version="cv1", seed=1
        )
    assert captured == []  # nothing reached ComfyUI


def test_turnaround_default_workflow_is_committed_template() -> None:
    """Default path resolves to the committed MiniMax pDMD template in-repo."""
    path = _turnaround_workflow_path()
    assert path.is_file(), f"committed template missing: {path.name}"
    assert path.name == "minimax-h3-image-pdmd-6step-t2i.json"
    nodes = _workflow_to_api_nodes(json.loads(path.read_text(encoding="utf-8")))
    class_types = {n["class_type"] for n in nodes.values()}
    assert {"UNETLoader", "CLIPTextEncode", "RandomNoise", "BasicScheduler"} <= class_types


def test_workflow_conversion_fail_closed_units() -> None:
    """Converter/injector fail closed on unsupported or incomplete workflows."""
    # API-format passthrough keeps class_type/inputs and string node ids.
    nodes = _workflow_to_api_nodes({"1": {"class_type": "A", "inputs": {"text": "x"}}})
    assert nodes == {"1": {"class_type": "A", "inputs": {"text": "x"}}}
    # API node without inputs mapping is rejected.
    with pytest.raises(RuntimeError):
        _workflow_to_api_nodes({"1": {"class_type": "A"}})
    # UI virtual nodes are rejected.
    with pytest.raises(RuntimeError):
        _workflow_to_api_nodes(
            {"nodes": [{"id": 1, "type": "GetNode", "mode": 0}], "links": []}
        )
    # Bypassed UI nodes (mode != 0) are dropped, never executed.
    nodes = _workflow_to_api_nodes(
        {"nodes": [{"id": 1, "type": "Note", "mode": 0},
                   {"id": 2, "type": "B", "mode": 4},
                   {"id": 3, "type": "C", "mode": 0}], "links": []}
    )
    assert "2" not in nodes and "3" in nodes
    # Injection without a text target fails closed.
    with pytest.raises(RuntimeError, match="injection targets"):
        _inject_turnaround_params(
            {"1": {"class_type": "A", "inputs": {"noise_seed": 0}}}, "p", 1
        )