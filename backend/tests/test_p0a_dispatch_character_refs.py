"""Tests for FILMPRINT-P0A-DISPATCH-CHAR-REFS-R2: dispatch character reference extraction.

Tests the production_dispatch.py resolve_character_references function and the
longstory_pipeline.py context_slot/builder_ref_slots integration.
"""

from __future__ import annotations

import pytest

from app.printfilm_studio.production_dispatch import (
    ProductionDispatchError,
    resolve_character_references,
    extract_character_reference_images,
    shot_requires_character_consistency,
)
from app.services.media_ref_limits import MAX_REFERENCE_IMAGES

from app.services.longstory_pipeline import (
    context_slot,
    build_ref_slots,
    plan_reference_inputs,
    resolve_segment_mode,
    require_previous_context,
    build_chain_graph,
    select_task_type,
    prompt_has_dialogue,
    strip_audio_refs,
    build_subject_bindings_from_refs,
)


# ----------------------------------------------------------------------------
# Tests: extract_character_reference_images
# ----------------------------------------------------------------------------


def test_extract_refs_with_reference_slots():
    """extract_character_reference_images extracts URLs from asset reference_slots."""
    assets = {
        "asset-1": {
            "reference_slots": ["http://ref1.example.com", "http://ref2.example.com"],
            "media_url": "http://media.example.com/fallback.jpg",
            "character_id": "char-1",
        }
    }
    shot = {"shot_id": "shot-test", "prompt": "a test portrait", "asset_revisions": {"asset-1": "rev1"}}
    urls = extract_character_reference_images(shot, assets)
    assert len(urls) == 2  # ref1 + ref2 from slots
    assert "http://ref1.example.com" in urls
    assert "http://ref2.example.com" in urls


def test_extract_refs_falls_back_to_media_url():
    """extract_character_reference_images falls back to media_url when no reference_slots."""
    assets = {
        "asset-1": {
            "media_url": "http://media.example.com/fallback.jpg",
            "character_id": "char-1",
        }
    }
    shot = {"shot_id": "shot-test", "prompt": "a test portrait", "asset_revisions": {"asset-1": "rev1"}}
    urls = extract_character_reference_images(shot, assets)
    assert len(urls) == 1
    assert urls[0] == "http://media.example.com/fallback.jpg"


def test_extract_refs_caps_to_limit():
    """extract_character_reference_images caps URLs to MAX_REFERENCE_IMAGES (9)."""
    assets = {
        "asset-1": {
            "reference_slots": [f"http://ref{i}.example.com" for i in range(15)],
        }
    }
    shot = {"shot_id": "shot-test", "prompt": "a test portrait", "asset_revisions": {"asset-1": "rev1"}}
    urls = extract_character_reference_images(shot, assets)
    assert len(urls) <= MAX_REFERENCE_IMAGES


# ----------------------------------------------------------------------------
# Tests: shot_requires_character_consistency
# ----------------------------------------------------------------------------


def test_shot_requires_character_consistency_true():
    """shot_requires_character_consistency returns True when flag set."""
    shot = {"requires_character_consistency": True}
    assert shot_requires_character_consistency(shot) is True


def test_shot_requires_character_consistency_false():
    """shot_requires_character_consistency returns False when flag not set."""
    shot = {"prompt": "a test"}
    assert shot_requires_character_consistency(shot) is False


def test_shot_requires_character_consistency_with_characters():
    """shot_requires_character_consistency returns True when characters list set."""
    shot = {"characters": ["char-1", "char-2"]}
    assert shot_requires_character_consistency(shot) is True


# ----------------------------------------------------------------------------
# Tests: resolve_character_references (happy path with registered model)
# ----------------------------------------------------------------------------


def test_resolve_refs_happy_path():
    """resolve_character_references returns all three expected keys with registered model."""
    from app.services.media_models import get_strategy

    # Ensure model is registered
    strategy = get_strategy("minimax-h3")
    max_ref = int(getattr(strategy, "max_reference_images", 0) or 0)

    doc = {
        "production": {
            "shots": {
                "shot-test": {
                    "prompt": "a test portrait",
                    "asset_revisions": {"asset-1": "rev1"},
                    "revision": 1,
                }
            },
            "assets": {
                "asset-1": {
                    "character_id": "char-1",
                    "name": "Test Asset",
                    "media_url": "http://example.com/real.jpg",
                    "kind": "character",
                }
            },
        }
    }
    shot = doc["production"]["shots"]["shot-test"]

    result = resolve_character_references(doc, shot, {"parameters": {}}, "minimax-h3")
    assert "reference_images" in result
    assert "subject_bindings" in result
    assert "attached_reference_images" in result
    # attached_reference_images should match reference_images
    assert result["attached_reference_images"] == result["reference_images"]
    # Should be capped at max_ref or default 9
    assert len(result["reference_images"]) <= (max_ref if max_ref > 0 else MAX_REFERENCE_IMAGES)


def test_resolve_refs_merged_with_base():
    """resolve_character_references merges existing reference_images with new refs."""
    from app.services.media_models import get_strategy

    doc = {
        "production": {
            "shots": {
                "shot-test": {
                    "prompt": "a test portrait",
                    "asset_revisions": {"asset-1": "rev1"},
                    "revision": 1,
                }
            },
            "assets": {
                "asset-1": {
                    "character_id": "char-1",
                    "name": "Test Asset",
                    "media_url": "http://example.com/real.jpg",
                    "kind": "character",
                }
            },
        }
    }
    shot = doc["production"]["shots"]["shot-test"]

    # When there are existing reference_images in parameters
    plan_with_refs = {"parameters": {"reference_images": ["http://base.example.com/img.jpg"]}}
    result = resolve_character_references(doc, shot, plan_with_refs, "minimax-h3")
    # Merged list should include both base and new refs, capped at limit
    assert len(result["reference_images"]) >= 1


# ----------------------------------------------------------------------------
# Tests: context_slot (longstory_pipeline)
# ----------------------------------------------------------------------------


def test_context_slot_path_contract():
    """context_slot produces correct path contract."""
    path1 = context_slot("proj1", 1)
    assert path1 == "h3_context/longstory/proj1/clip_00001.safetensors"

    path2 = context_slot("A_b-C9", 42)
    assert path2 == "h3_context/longstory/A_b-C9/clip_00042.safetensors"


def test_context_slot_rejects_bad_project_id():
    """context_slot rejects invalid project_id."""
    from app.services.longstory_pipeline import ContextSlotError

    for bad in ["", "a/b", "a\\b", "a b", "a.b", None, 5]:
        try:
            context_slot(bad, 1)
            assert False, f"Should have raised ContextSlotError for project_id={bad!r}"
        except ContextSlotError:
            pass


def test_context_slot_rejects_bad_index():
    """context_slot rejects invalid index."""
    from app.services.longstory_pipeline import ContextSlotError

    for bad in [0, -1, None, 1.5, True, "1"]:
        try:
            context_slot("proj1", bad)
            assert False, f"Should have raised ContextSlotError for index={bad!r}"
        except ContextSlotError:
            pass


def test_context_slot_episode_no_backward_compat():
    """context_slot with episode_no=None preserves old path (34-test compatibility)."""
    path_none = context_slot("proj1", 1, episode_no=None)
    path_default = context_slot("proj1", 1)
    assert path_none == path_default


def test_context_slot_with_episode_no():
    """context_slot with episode_no produces episode-specific path."""
    path = context_slot("proj1", 1, episode_no=5)
    assert path == "h3_context/longstory/proj1/ep005/clip_00001.safetensors"


# ----------------------------------------------------------------------------
# Tests: segment mode
# ----------------------------------------------------------------------------


def test_resolve_segment_mode():
    """resolve_segment_mode produces correct mode."""
    assert resolve_segment_mode(index=1, has_previous=False) == "multi_reference"
    assert resolve_segment_mode(index=2, has_previous=True) == "chain"
    assert resolve_segment_mode(index=3, has_previous=True, tail_first=True) == "tail_first"
    from app.services.longstory_pipeline import ContextSlotError

    try:
        resolve_segment_mode(index=0, has_previous=False)
        assert False, "Should have raised ContextSlotError"
    except ContextSlotError:
        pass


# ----------------------------------------------------------------------------
# Tests: chain relay
# ----------------------------------------------------------------------------


def test_require_previous_context_basic():
    """require_previous_context basic contract with explicit previous record."""
    from app.services.longstory_pipeline import RelayChainError, SegmentRecord

    # Create the file at the expected path and get its actual mtime
    import tempfile, os
    target_dir = "/tmp/h3_context/longstory/proj1"
    os.makedirs(target_dir, exist_ok=True)
    target_file = os.path.join(target_dir, "clip_00002.safetensors")
    with open(target_file, 'w') as f:
        f.write("latent")
    mtime = os.stat(target_file).st_mtime_ns

    # Create project with segment index 2 matching the slot
    slot = context_slot("proj1", 2)
    project = {"id": "proj1", "segments": [{"index": 2, "mode": "chain", "video_path": None, "context_path": slot, "context_mtime_ns": mtime}]}
    # Use explicit previous record with matching context mtime
    previous = SegmentRecord(
        index=2, mode="chain", video_path=None,
        context_path=slot, context_mtime_ns=mtime
    )
    # Use index 3 with explicit previous record
    result = require_previous_context(project, 3, "/tmp", previous=previous)
    # With explicit previous record matching, should return the expected slot
    assert result == slot


def test_require_previous_context_fails_closed_missing():
    """require_previous_context fails closed when previous segment missing (index >= 2)."""
    from app.services.longstory_pipeline import RelayChainError

    project = {"id": "proj1", "segments": []}
    try:
        require_previous_context(project, 2, "/tmp")  # index must be >= 2
        assert False, "Should have raised RelayChainError"
    except RelayChainError:
        pass


def test_require_previous_context_first_segment_needs_no_gate():
    """require_previous_context first segment (index<2) not applicable for gate check."""
    import builtins

    project = {"id": "proj1", "segments": []}
    try:
        require_previous_context(project, 1, "/tmp")
        assert False, "Should have raised ValueError"
    except builtins.ValueError:
        pass


# ----------------------------------------------------------------------------
# Tests: build_ref_slots
# ----------------------------------------------------------------------------


def test_build_ref_slots_within_limit_and_ordered():
    """build_ref_slots returns slots within limit and ordered by slot number."""
    refs = [_ref(f"/tmp/r{i}.png", i) for i in range(MAX_REFERENCE_IMAGES)]
    slots = build_ref_slots(refs)
    assert [s["slot"] for s in slots if s["kind"] == "image"] == list(range(9))
    assert [s["name"] for s in slots][0] == "r0.png"


def test_build_ref_slots_reject_over_limit():
    """build_ref_slots rejects over limit."""
    refs = [_ref(f"/tmp/r{i}.png", i) for i in range(MAX_REFERENCE_IMAGES + 1)]
    with pytest.raises(ValueError, match="參考图最多 9 张"):
        build_ref_slots(refs)


def test_build_ref_slots_reject_bad_ext_and_duplicate_slot():
    """build_ref_slots rejects bad extension and duplicate slot."""
    # Bad image extension
    try:
        build_ref_slots([_ref("/tmp/a.gif", 0)])
        assert False, "Should have raised ValueError"
    except ValueError as e:
        assert "不支援的參考圖副檔名" in str(e)

    # Bad audio extension
    try:
        build_ref_slots([{"kind": "audio", "slot": 0, "path": "/tmp/a.txt"}])
        assert False, "Should have raised ValueError"
    except ValueError as e:
        assert "不支援的音色副檔名" in str(e)

    # Duplicate image slot
    try:
        build_ref_slots([_ref("/tmp/a.png", 0), _ref("/tmp/b.png", 0)])
        assert False, "Should have raised ValueError"
    except ValueError as e:
        assert "重複" in str(e)

    # Illegal slot
    try:
        build_ref_slots([_ref("/tmp/a.png", -1)])
        assert False, "Should have raised ValueError"
    except ValueError as e:
        assert "slot 非法" in str(e)

    # Non-dict entry
    try:
        build_ref_slots(["not-a-dict"])
        assert False, "Should have raised TypeError"
    except TypeError:
        pass


def test_build_ref_slots_different_characters_same_path():
    """build_ref_slots: different characters sharing same file both preserve entry (no dedupe)."""
    refs = [
        {"kind": "image", "slot": 0, "path": "/img1.png", "character_id": "char-1"},
        {"kind": "image", "slot": 1, "path": "/img1.png", "character_id": "char-2"},
    ]
    result = build_ref_slots(refs)
    assert len(result) == 2


def test_build_ref_slots_dedupe_same_char_same_path():
    """build_ref_slots dedupe: same character same path, second silently dropped."""
    refs = [
        {"kind": "image", "slot": 0, "path": "/img1.png", "character_id": "char-1"},
        {"kind": "image", "slot": 1, "path": "/img1.png", "character_id": "char-1"},  # duplicate
    ]
    result = build_ref_slots(refs, dedupe=True)
    assert len(result) == 1  # only first preserved


def test_build_ref_slots_character_id_preserved():
    """build_ref_slots preserves character_id in output entries."""
    refs = [
        {"kind": "image", "slot": 0, "path": "/img1.png", "character_id": "char-1"},
        {"kind": "image", "slot": 1, "path": "/img2.png", "character_id": "char-2"},
    ]
    result = build_ref_slots(refs)
    assert result[0].get("character_id") == "char-1"
    assert result[1].get("character_id") == "char-2"


def test_build_ref_slots_dedupe_different_characters_same_path_preserve_both():
    """build_ref_slots dedupe: same path, different characters both preserved."""
    refs = [
        {"kind": "image", "slot": 0, "path": "/img1.png", "character_id": "char-1"},
        {"kind": "image", "slot": 1, "path": "/img1.png", "character_id": "char-2"},
    ]
    result = build_ref_slots(refs, dedupe=True)
    assert len(result) == 2


# ----------------------------------------------------------------------------
# Tests: plan_reference_inputs
# ----------------------------------------------------------------------------


def test_plan_reference_inputs_slot_mapping():
    """plan_reference_inputs correctly maps slots to nodes."""
    images = [_ref(f"/tmp/r{i}.png", i) for i in range(5)]
    audios = [_ref(f"/tmp/v{i}.wav", i, kind="audio") for i in range(2)]
    plan = plan_reference_inputs(images + audios, prompt="<d>[zh] 台詞</d>")
    # slot 0-2 → nodes 137/142/143；position 3,4 → 自建 LoadImage 893/894。
    assert plan["nodes"]["137"]["image"] == "/tmp/r0.png"
    assert plan["nodes"]["142"]["image"] == "/tmp/r1.png"
    assert plan["nodes"]["143"]["image"] == "/tmp/r2.png"
    assert plan["nodes"]["893"]["image"] == "/tmp/r3.png"
    assert plan["nodes"]["894"]["image"] == "/tmp/r4.png"
    assert plan["nodes"]["880"]["audio"] == "/tmp/v0.wav"
    assert plan["nodes"]["881"]["audio"] == "/tmp/v1.wav"
    assert plan["task_type"] == "Ref2VA"
    assert plan["ref_images"]["ref_images.ref_image_4"] == "/tmp/r4.png"
    assert plan["dropped_nodes"] == []
    assert plan["first_frame"] is None


def test_plan_reference_inputs_drops_unused_fixed_slots():
    """plan_reference_inputs drops unused fixed slots."""
    plan = plan_reference_inputs([_ref("/tmp/only.png", 0)], prompt="無台詞")
    assert plan["task_type"] == "Ref2VA"
    assert plan["dropped_nodes"] == [142, 143]
    assert "880" not in plan["nodes"] and plan["ref_audios"] == {}


def test_plan_reference_inputs_t2va_without_refs():
    """plan_reference_inputs returns T2VA when no refs."""
    plan = plan_reference_inputs([], prompt="純文字")
    assert plan["task_type"] == "T2VA" and plan["ref_images"] == {} and plan["nodes"] == {}


def test_plan_reference_inputs_tail_first_clears_everything():
    """plan_reference_inputs with tail_first clears everything."""
    refs = [_ref("/tmp/r0.png", 0), _ref("/tmp/v0.wav", 0, kind="audio")]
    plan = plan_reference_inputs(refs, prompt="<d>[zh] 台詞</d>", tail_first=True)
    assert plan["task_type"] == "I2VA"
    assert plan["ref_images"] == {} and plan["ref_audios"] == {} and plan["nodes"] == {}
    assert plan["first_frame"] == ["939", 0]


# ----------------------------------------------------------------------------
# Tests: task type and dialogue helpers
# ----------------------------------------------------------------------------


def test_task_type_and_dialogue_helpers():
    """task_type and dialogue helpers work correctly."""
    from app.services.longstory_pipeline import select_task_type

    assert select_task_type(has_images=False, has_audios=False) == "T2VA"
    assert select_task_type(has_images=True, has_audios=False) == "Ref2VA"
    assert select_task_type(has_images=False, has_audios=True) == "Ref2VA"
    from app.services.longstory_pipeline import prompt_has_dialogue, strip_audio_refs

    assert prompt_has_dialogue("<d>[zh] 嗨</d>") is True
    assert prompt_has_dialogue("沒有台詞") is False
    assert strip_audio_refs("前<audio_ref id=1/>後") == "前後"
    assert strip_audio_refs("a<audio_ref>x</audio_ref>b") == "ab"


# ----------------------------------------------------------------------------
# Tests: tail frame command
# ----------------------------------------------------------------------------


def test_tail_frame_command_contract():
    """tail frame command contract."""
    from app.services.longstory_pipeline import build_tail_frame_command

    argv = build_tail_frame_command("in.mp4", "out.png")
    assert argv[:6] == ["ffmpeg", "-y", "-v", "error", "-sseof", "-0.20"]
    assert "-frames:v" in argv and argv[-3:] == ["-q:v", "2", "out.png"]

    try:
        build_tail_frame_command("", "out.png")
        assert False, "Should have raised ValueError"
    except ValueError:  # built-in ValueError
        pass


# ----------------------------------------------------------------------------
# Tests: gate wrappers
# ----------------------------------------------------------------------------


class _GoodGate:
    def __init__(self):
        self.idle = True
        self.acquired = 0
        self.released = 0

    def acquire(self, timeout=None):
        if not self.idle:
            return False
        self.idle = False
        self.acquired += 1
        return True

    def release(self):
        self.idle = True
        self.released += 1


def test_gate_wrappers_with_healthy_gate():
    from app.services.longstory_pipeline import gate_acquire, gate_is_busy, gate_release

    gate = _GoodGate()
    assert gate_acquire(gate) is True
    assert gate_is_busy(gate) is True
    assert gate_acquire(gate) is False  # 單卡互斥
    gate_release(gate)
    assert gate_is_busy(gate) is False and gate.released == 1


def test_gate_wrappers_with_broken_gate_do_not_leak():
    from app.services.longstory_pipeline import gate_acquire, gate_is_busy, gate_release

    class _BrokenGate:
        """Simulates a gate whose release() raises AttributeError (missing _queue)."""

        def __init__(self):
            self.idle = True
            self.acquired = 0

        def acquire(self, timeout=None):
            if not self.idle:
                return False
            self.idle = False
            self.acquired += 1
            return True

        def release(self):
            raise AttributeError("_queue")  # simulate broken reference

    gate = _BrokenGate()
    assert gate_acquire(gate) is True
    # Gate is acquired; _state not set – gate_is_busy should fall back to gate.idle
    assert gate_is_busy(gate) is True  # idle=False after acquire
    # Set _state so gate_release wrapper can reset it
    gate._state = type("S", (), {"idle": False, "active_task": None, "queue": []})()
    # Release should not raise; the wrapper catches and resets state
    gate_release(gate)
    # After release, gate should be idle
    assert gate_is_busy(gate) is False


def test_gate_acquire_fails_closed_on_defect():
    from app.services.longstory_pipeline import gate_acquire, gate_release

    class _Exploding:
        def acquire(self, timeout=None):
            raise RuntimeError("acquire broken")

        def release(self):
            raise RuntimeError("release broken")

    exploding = _Exploding()
    assert gate_acquire(exploding) is False
    gate_release(exploding)  # 不得拋例外


# Helper: create a ref dict
def _ref(path, slot, kind="image"):
    return {"kind": kind, "slot": slot, "label": f"ref{slot}", "path": path, "name": path.split("/")[-1]}

