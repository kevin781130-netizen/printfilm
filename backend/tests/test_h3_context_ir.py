# Ported from E:\ShuZhidaoyan\DONORS\tests\test_h3_context_ir.py (#W852, base
# c64e250); only the import path was adapted to app.services.engines.
"""Portable H3 Context-IR prompt composition regressions."""
from __future__ import annotations

from app.services.engines.h3_context_ir import (
    BODY_FIELD,
    MUSIC_FIELD,
    REF_BODY_FIELD,
    compile_shot_prompt,
)


def test_plain_prompt_gets_h3_floor_and_preserves_sound_dialogue_music():
    compiled = compile_shot_prompt({
        "prompt": "A carpenter closes a wooden cabinet door.",
        "h3_mode": "t2va",
        "duration": 5,
        "sound": "soft wooden latch click",
        "dialogue": "Stay here.",
        "music": "restrained piano",
    })

    assert f"{BODY_FIELD}: [Shot 1] A carpenter closes a wooden cabinet door." in compiled
    assert "overall_soundscape: soft wooden latch click Dialogue: Stay here." in compiled
    assert f"{MUSIC_FIELD}: restrained piano" in compiled


def test_absent_music_is_explicitly_marked_as_not_requested():
    compiled = compile_shot_prompt({
        "prompt": "A carpenter closes a wooden cabinet door.",
        "h3_mode": "t2va",
    })

    assert f"{MUSIC_FIELD}: N/A" in compiled


def test_ref2va_derives_reference_role_and_retention_sections():
    compiled = compile_shot_prompt({
        "prompt": "The carpenter looks toward the camera.",
        "h3_mode": "auto",
        "references": [{
            "kind": "image",
            "takes": "person",
            "path": "hero.png",
            "description": "lead carpenter identity",
        }],
    })

    assert "subject_definitions:" in compiled
    assert "<Picture 1> is a person reference" in compiled
    assert "summary:" in compiled
    assert "retention_analysis:" in compiled
    assert "<Picture 1>: fully_preserved" in compiled
    assert f"{REF_BODY_FIELD}: [Shot 1]" in compiled
    assert "lead carpenter identity" in compiled


def test_existing_sectioned_prompt_is_not_wrapped_or_duplicated():
    prompt = (
        "integrated_multimodal_description: [Shot 1] Keep this exact direction.\n\n"
        "overall_soundscape: existing room tone.\n\n"
        "non_diegetic_music: N/A"
    )

    compiled = compile_shot_prompt({
        "prompt": prompt,
        "h3_mode": "t2va",
        "sound": "must not overwrite existing soundscape",
        "music": "must not overwrite existing music",
    })

    assert compiled == prompt


def test_fl2va_alignment_uses_two_ordered_picture_references_and_duration():
    compiled = compile_shot_prompt({
        "prompt": "[Shot 1] Opening frame. [Shot 2] Closing frame.",
        "h3_mode": "fl2va",
        "duration": 8,
        "references": [
            {"kind": "image", "takes": "full", "path": "first.png"},
            {"kind": "image", "takes": "full", "path": "last.png"},
        ],
    })

    assert compiled.startswith(
        "How the reference pictures align with the target video — Picture 1 "
        "(from Shot 1) aligns with the 0.00-second mark of the target video; "
        "Picture 2 (from Shot 2) aligns with the 8.00-second mark of the target video."
    )
    assert "<Picture 1>" in compiled
    assert "<Picture 2>" in compiled
