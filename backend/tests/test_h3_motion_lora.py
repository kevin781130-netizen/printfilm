"""H3-P0-A2 tests: camera move -> H3 video LoRA resolver (fail-closed)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.services.h3_motion_lora import (
    CAMERA_MOVES,
    DEFAULT_CAMERA_MOVE_BINDINGS,
    MotionLoraError,
    load_video_loras,
    resolve_camera_move,
)

REAL_INDEX = Path(os.environ.get("FILMPRINT_MODELS_INDEX", "models_index.json"))


def _entry(slot, rel, caps="['fl2va', 'i2v']", note="manifest 槽"):
    return {"slot_id": slot, "relative_path": rel, "capability": caps, "manifest_entry": note}


@pytest.fixture
def lib(tmp_path: Path):
    (tmp_path / "lora").mkdir()
    for name in ("a.safetensors", "dm.safetensors", "nsfw.safetensors"):
        (tmp_path / "lora" / name).write_bytes(b"x")
    idx = {"collected": [
        _entry("h3-video-lora-swap", "lora/a.safetensors"),
        _entry("h3-video-lora-dmad", "lora/dm.safetensors"),
        _entry("h3-video-lora-nsfw-a", "lora/nsfw.safetensors", note="NSFW 用户裁决"),
        _entry("h3-image-lora-swap", "lora/img.safetensors", caps="['t2i']"),
        _entry("h3-video-lora-ghost", "lora/missing.safetensors"),
    ]}
    p = tmp_path / "models_index.json"
    p.write_text(json.dumps(idx), encoding="utf-8")
    return p


def code_of(fn, *a, **kw):
    with pytest.raises(MotionLoraError) as ei:
        fn(*a, **kw)
    return ei.value.code


def test_default_bindings_are_prompt_only(lib):
    assert set(DEFAULT_CAMERA_MOVE_BINDINGS) == set(CAMERA_MOVES)
    for m in CAMERA_MOVES:
        assert resolve_camera_move(m, lib) == {"move": m, "mode": "prompt_only", "slot_id": None, "path": None}


def test_load_filters_video_slots_and_classifies(lib):
    loras = load_video_loras(lib)
    assert set(loras) == {"h3-video-lora-swap", "h3-video-lora-dmad", "h3-video-lora-nsfw-a", "h3-video-lora-ghost"}
    assert loras["h3-video-lora-dmad"]["kind"] == "distill"
    assert loras["h3-video-lora-swap"]["kind"] == "motion"
    assert loras["h3-video-lora-nsfw-a"]["restricted"] is True
    assert loras["h3-video-lora-swap"]["restricted"] is False


def test_explicit_binding_resolves_to_existing_file(lib):
    r = resolve_camera_move("orbit", lib, bindings={"orbit": "h3-video-lora-swap"})
    assert r["mode"] == "lora" and r["slot_id"] == "h3-video-lora-swap"
    assert Path(r["path"]).name == "a.safetensors" and Path(r["path"]).is_file()


def test_restricted_slot_needs_explicit_allow(lib):
    b = {"handheld": "h3-video-lora-nsfw-a"}
    assert code_of(resolve_camera_move, "handheld", lib, bindings=b) == "LORA_RESTRICTED"
    assert resolve_camera_move("handheld", lib, bindings=b, allow_restricted=True)["mode"] == "lora"


def test_missing_file_unknown_slot_and_wrong_capability_fail_closed(lib):
    assert code_of(resolve_camera_move, "pan", lib, bindings={"pan": "h3-video-lora-ghost"}) == "LORA_FILE_MISSING"
    assert code_of(resolve_camera_move, "pan", lib, bindings={"pan": "h3-video-lora-nope"}) == "LORA_SLOT_UNKNOWN"
    assert code_of(resolve_camera_move, "pan", lib, bindings={"pan": "h3-image-lora-swap"}) == "LORA_SLOT_UNKNOWN"


def test_unknown_move_and_bad_bindings_rejected(lib):
    assert code_of(resolve_camera_move, "zoom_blast", lib) == "UNKNOWN_CAMERA_MOVE"
    assert code_of(resolve_camera_move, None, lib) == "UNKNOWN_CAMERA_MOVE"
    assert code_of(resolve_camera_move, "pan", lib, bindings={"bogus": "x"}) == "UNKNOWN_CAMERA_MOVE"
    assert code_of(resolve_camera_move, "pan", lib, bindings=["x"]) == "INVALID_BINDINGS"


def test_path_escape_in_index_rejected(tmp_path: Path):
    (tmp_path / "outside.bin").write_bytes(b"x")
    root = tmp_path / "models"
    root.mkdir()
    for rel in ("../outside.bin", str(tmp_path / "outside.bin")):
        idx = {"collected": [_entry("h3-video-lora-evil", rel)]}
        p = root / "models_index.json"
        p.write_text(json.dumps(idx), encoding="utf-8")
        assert code_of(resolve_camera_move, "pan", p, bindings={"pan": "h3-video-lora-evil"}) == "PATH_FORBIDDEN"


def test_index_errors(tmp_path: Path):
    assert code_of(load_video_loras, tmp_path / "nope.json") == "INDEX_MISSING"
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert code_of(load_video_loras, bad) == "INDEX_UNREADABLE"
    bad.write_text(json.dumps({"collected": "x"}), encoding="utf-8")
    assert code_of(load_video_loras, bad) == "INDEX_MALFORMED"
    bad.write_text(json.dumps({"collected": [{"slot_id": "other"}]}), encoding="utf-8")
    assert code_of(load_video_loras, bad) == "NO_VIDEO_LORAS"
    dup = {"collected": [_entry("h3-video-lora-a", "lora/x"), _entry("h3-video-lora-a", "lora/y")]}
    bad.write_text(json.dumps(dup), encoding="utf-8")
    assert code_of(load_video_loras, bad) == "INDEX_MALFORMED"
    nocap = {"collected": [_entry("h3-video-lora-a", "lora/x", caps="['t2i']")]}
    bad.write_text(json.dumps(nocap), encoding="utf-8")
    assert code_of(load_video_loras, bad) == "INDEX_MALFORMED"


@pytest.mark.skipif(not REAL_INDEX.is_file(), reason="real models index not present")
def test_real_index_has_six_motion_and_one_distill_lora_files_present():
    loras = load_video_loras(REAL_INDEX)
    motion = [s for s, i in loras.items() if i["kind"] == "motion"]
    assert len(motion) == 6 and len(loras) == 7
    for slot in loras:
        # resolving with an explicit allow proves each slot's file exists on disk
        assert resolve_camera_move("static", REAL_INDEX, bindings={"static": slot}, allow_restricted=True)["mode"] == "lora"
    assert sum(1 for i in loras.values() if i["restricted"]) == 6
    assert loras["h3-video-lora-dmad"]["restricted"] is False
