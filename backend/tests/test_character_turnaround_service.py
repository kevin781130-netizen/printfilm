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
            return self._PostResponse(payload, 200)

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

    # Restore original slot method
    video_gate.slot = original_slot  # type: ignore[attr-defined]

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
            return self._PostResponse(payload, 200)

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