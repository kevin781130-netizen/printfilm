# Ported into FILMPRINT (K08 Continuity context IR) from
# E:\ShuZhidaoyan\DONORS\backend\h3_context_ir.py — task #W852, base c64e250.
# Third-party MIT code (roadmaus/ComfyUI-Continuity@63af376): the MIT notice in
# the module docstring below is retained verbatim per DONORS\THIRD_PARTY_NOTICES.md.
"""MiniMax H3 Context-IR prompt helpers.

Directly adapted from roadmaus/ComfyUI-Continuity
`creator/families/h3/contextir.py`, MIT License, tree
63af376150a2d9874e7aea038fcc4383cca06d01.

Copyright (c) 2026 roadmaus
MIT permission notice is retained in THIRD_PARTY_NOTICES.md.

Only the portable prompt-IR floor and reference-label/retention logic are
carried here. ComfyUI node code, vendored components and optional third-party
packs are intentionally not copied.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

BODY_FIELD = "integrated_multimodal_description"
SOUNDSCAPE_FIELD = "overall_soundscape"
MUSIC_FIELD = "non_diegetic_music"
REF_BODY_FIELD = "detailed_description"
BODY_FIELDS = (BODY_FIELD, REF_BODY_FIELD)
REF_SECTIONS = ("subject_definitions", "summary", "retention_analysis")
SHOT_RE = re.compile(r"\[Shot\s+\d+\]")
NO_MUSIC = "N/A"

# Portable subset of ComfyUI-Continuity's H3 reference-role vocabulary. The
# sentence and retention distinction are execution facts derived from the
# reference chip; an LLM is not asked to invent them.
_DEFINE: dict[tuple[str, str], str] = {
    ("image", "full"): "%s is a reference picture. What the target video takes from it is what the picture actually shows.",
    ("image", "person"): "%s is a person reference: the face, hair, skin, build and clothing in it are retained, and its background, palette, lighting, pose and action are not.",
    ("image", "object"): "%s is an object reference: the object itself is retained, and the picture's surroundings, lighting and arrangement are not.",
    ("image", "scene"): "%s is a scene reference: its environment, surfaces and light are retained, and any people or passing objects in it, and its framing, are not.",
    ("image", "style"): "%s is a style reference: its medium, palette, light and rendering are retained, and its subjects, layout and content are not.",
    ("image", "motion"): "%s is a motion reference: the action and pose in it are carried onto the target video's own subject, and nobody and nothing visible in the picture appears in the target video.",
    ("video", "full"): "%s is a reference video.",
    ("video", "person"): "%s is a person reference: the face, hair, build and clothing of the person in it are retained, and the clip's setting, camera work, cuts and action are not.",
    ("video", "object"): "%s is an object reference: the object itself is retained, and the clip's surroundings, camera work and action are not.",
    ("video", "scene"): "%s is a scene reference: its environment, surfaces and light are retained, and anyone in it, its framing and its camera work are not.",
    ("video", "style"): "%s is a style reference: its medium, palette, light and rendering are retained, and its subjects, action and camera work are not.",
    ("video", "motion"): "%s is a motion reference: the movement in it — its path, its timing and its weight — is carried onto the target video's own subject, and nobody and nothing visible in the clip appears in the target video.",
    ("video", "camera"): "%s is a camera reference: its camera movement, its shot changes and its pacing are followed, and nobody and nothing visible in the clip appears in the target video.",
    ("video", "edit"): "%s is a source video for the target video edit.",
    ("video", "continue"): "%s is the source video the target video continues from.",
    ("audio", "full"): "%s is a reference audio clip.",
    ("audio", "voice"): "%s is a voice reference: the target speaker follows its timbre and delivery, and its words and its background sound are not copied.",
    ("audio", "music"): "%s is a music-style reference: its genre, instrumentation and mood guide the target video's score, and the recording itself is not reused.",
    ("audio", "ambience"): "%s is an ambience reference: its room tone and sound texture guide the target video's background sound, and the recording itself is not reused.",
    ("audio", "copy"): "%s is reused directly: its signal is the target video's own audio.",
}

_RETENTION: dict[tuple[str, str], tuple[str, str]] = {
    ("image", "full"): ("fully_preserved", "what the picture shows is carried into the target video"),
    ("image", "person"): ("fully_preserved", "the likeness is carried onto the target video's own subject and the picture's setting, light and pose are not"),
    ("image", "object"): ("fully_preserved", "the object is carried into the target video and the setting it was photographed in is not"),
    ("image", "scene"): ("fully_preserved", "the place, its surfaces and its light are carried into the target video and whoever stood in it is not"),
    ("image", "style"): ("fully_preserved", "the medium, palette, light and rendering are carried into the target video and the source's own subject is not"),
    ("image", "motion"): ("attribute_transfer", "the action and pose are carried onto the target video's own subject, and nobody visible in the picture appears in it"),
    ("video", "full"): ("fully_preserved", "what the clip shows is carried into the target video"),
    ("video", "person"): ("fully_preserved", "the likeness is carried onto the target video's own subject and the clip's setting, camera work and action are not"),
    ("video", "object"): ("fully_preserved", "the object is carried into the target video and the clip's surroundings and action are not"),
    ("video", "scene"): ("fully_preserved", "the place, its surfaces and its light are carried into the target video and anyone in the clip is not"),
    ("video", "style"): ("fully_preserved", "the medium, palette, light and rendering are carried into the target video and the clip's own subject and action are not"),
    ("video", "motion"): ("attribute_transfer", "the movement, its timing and its weight are carried onto the target video's own subject, and nobody visible in the clip appears in it"),
    ("video", "camera"): ("weak_reference", "the camera move, the shot changes and the pacing are followed, and nothing visible in the clip appears in the target video"),
    ("video", "edit"): ("partially_preserved", "everything this description does not change stays as it is in the source video"),
    ("video", "continue"): ("partially_preserved", "the clip's closing subjects, framing and light carry into the opening of the new footage"),
    ("audio", "full"): ("reference", "the clip guides the target video's sound without being copied"),
    ("audio", "voice"): ("reference", "its timbre and delivery guide the target speaker, and its words and background sound are not copied"),
    ("audio", "music"): ("reference", "its genre, instrumentation and mood guide the score, and the recording itself is not reused"),
    ("audio", "ambience"): ("reference", "its room tone and texture guide the background sound, and the recording itself is not reused"),
    ("audio", "copy"): ("fully_copy", "its signal is the target video's own audio"),
}

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
_VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
_AUDIO_SUFFIXES = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg"}


def has_field(text: str, name: str) -> bool:
    return re.search(rf"^[ \t]*{re.escape(name)}[ \t]*:", text or "", re.MULTILINE) is not None


def _has_instruction(text: str) -> bool:
    head = (text or "").lstrip()
    return head.startswith("For the target video,") or head.startswith("How the reference pictures align")


def count_shots(body: str) -> int:
    return len(SHOT_RE.findall(body or ""))


def instruction(mode: str, seconds: float, shots: int = 1) -> str | None:
    """Portable copy of the H3 keyframe-alignment instruction logic."""
    mode = str(mode or "").upper()
    end = f"{float(seconds):.2f}"
    last = max(1, int(shots))
    if mode == "I2VA":
        return (
            "For the target video, at 0.00 seconds into the target video, "
            "<Picture 1> (from [Shot 1]) is fully referenced."
        )
    if mode == "FL2VA":
        return (
            "How the reference pictures align with the target video — Picture 1 "
            "(from Shot 1) aligns with the 0.00-second mark of the target video; "
            f"Picture 2 (from Shot {last}) aligns with the {end}-second mark of the target video."
        )
    if mode == "L2VA":
        return (
            "How the reference pictures align with the target video — <Picture 1> "
            f"(from [Shot {last}]) aligns with the {end}-second mark of the target video."
        )
    return None


def _reference_path(ref: Any) -> str:
    if isinstance(ref, str):
        return ref
    if not isinstance(ref, dict):
        return ""
    for key in ("path", "filename", "file", "value", "source"):
        value = ref.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _reference_kind(ref: Any) -> str:
    if isinstance(ref, dict):
        raw = str(ref.get("kind") or ref.get("type") or ref.get("media_type") or "").lower()
        if raw.startswith("image") or raw in {"picture", "still"}:
            return "image"
        if raw.startswith("video") or raw in {"clip", "movie"}:
            return "video"
        if raw.startswith("audio") or raw in {"sound", "voice", "music"}:
            return "audio"
    suffix = Path(_reference_path(ref)).suffix.lower()
    if suffix in _VIDEO_SUFFIXES:
        return "video"
    if suffix in _AUDIO_SUFFIXES:
        return "audio"
    return "image" if suffix in _IMAGE_SUFFIXES else "image"


def _reference_takes(ref: Any, kind: str) -> str:
    if not isinstance(ref, dict):
        return "full"
    raw = str(ref.get("takes") or ref.get("scope") or ref.get("reference_type") or "full").lower().strip()
    aliases = {
        "character": "person",
        "identity": "person",
        "environment": "scene",
        "look": "style",
        "movement": "motion",
        "camera_motion": "camera",
        "continuation": "continue",
        "reuse": "copy",
    }
    raw = aliases.get(raw, raw)
    allowed = {takes for ref_kind, takes in _DEFINE if ref_kind == kind}
    return raw if raw in allowed else "full"


def _reference_records(refs: list[Any]) -> list[dict[str, str]]:
    counters = {"image": 0, "video": 0, "audio": 0}
    records: list[dict[str, str]] = []
    prefix = {"image": "Picture", "video": "Video", "audio": "Audio"}
    for ref in refs:
        kind = _reference_kind(ref)
        counters[kind] += 1
        label = f"<{prefix[kind]} {counters[kind]}>"
        takes = _reference_takes(ref, kind)
        path = _reference_path(ref)
        name = ""
        if isinstance(ref, dict):
            name = str(ref.get("name") or ref.get("description") or ref.get("text") or "").strip()
        records.append({"kind": kind, "takes": takes, "label": label, "path": path, "name": name})
    return records


def derive_reference_sections(refs: list[Any], shots: int = 1) -> dict[str, str]:
    """Derive H3 reference-form sections from ordered reference chips.

    The same ordered list also feeds provider logical bindings, so `<Picture 1>` /
    `<Video 1>` and `reference_1` refer to the same source ordering without an LLM
    or UI re-deriving ordinal math.
    """
    records = _reference_records(refs)
    if not records:
        return {}

    definitions: list[str] = []
    retention: list[str] = []
    task_types: list[str] = []
    for record in records:
        key = (record["kind"], record["takes"])
        define = _DEFINE.get(key) or _DEFINE[(record["kind"], "full")]
        line = define % record["label"]
        if record["name"]:
            line += f" Source note: {record['name']}."
        definitions.append(line)
        marker, becomes = _RETENTION.get(key) or _RETENTION[(record["kind"], "full")]
        retention.append(f"{record['label']}: {marker} - {becomes}.")

        if record["kind"] == "video" and record["takes"] == "edit":
            task_types.append("video editing")
        elif record["kind"] == "video" and record["takes"] == "continue":
            task_types.append("video continuation")
        elif record["kind"] == "audio":
            task_types.append("audio reuse" if record["takes"] == "copy" else "audio reference")
        else:
            task_types.append("reference generation")

    ordered_types = [name for name in ("video editing", "video continuation", "reference generation", "audio reuse", "audio reference") if name in task_types]
    labels = ", ".join(record["label"] for record in records)
    count = max(1, int(shots))
    summary = f"[{' + '.join(ordered_types)}] The target video runs {count} {'shot' if count == 1 else 'shots'} and uses {labels} according to the declared reference roles."
    return {
        "subject_definitions": " ".join(definitions),
        "summary": summary,
        "retention_analysis": " ".join(retention),
    }


def compose(
    mode: str,
    body: str,
    soundscape: str = "",
    music: str = "",
    seconds: float = 0.0,
    preamble: str = "",
    shots: int = 1,
    sections: dict[str, str] | None = None,
) -> str:
    """Wrap plain prose in H3's sectioned prompt shape without rewriting it.

    This deliberately follows the upstream floor-not-filter rule: already
    sectioned prompts are preserved rather than rewritten.
    """
    body = (body or "").strip()
    soundscape = (soundscape or "").strip()
    music = (music or "").strip()
    sections = sections or {}
    out: list[str] = []

    line = instruction(mode, seconds, shots)
    if line and not _has_instruction(body):
        out.append(line)

    preamble = (preamble or "").strip()
    if preamble:
        out.append(preamble)

    reference_form = any(str(sections.get(name) or "").strip() for name in REF_SECTIONS)
    for name in (REF_SECTIONS if reference_form else ()):
        value = str(sections.get(name) or "").strip()
        if value and not has_field(body, name):
            out.append(f"{name}: {value}")

    if body:
        field = REF_BODY_FIELD if reference_form else BODY_FIELD
        if not any(has_field(body, f) for f in BODY_FIELDS):
            if not SHOT_RE.search(body):
                body = f"[Shot 1] {body}"
            body = f"{field}: {body}"
        out.append(body)

    if soundscape and not has_field(body, SOUNDSCAPE_FIELD):
        out.append(f"{SOUNDSCAPE_FIELD}: {soundscape}")
    if (music or body) and not has_field(body, MUSIC_FIELD):
        out.append(f"{MUSIC_FIELD}: {music or NO_MUSIC}")

    return "\n\n".join(out)


def compile_shot_prompt(shot: dict[str, Any]) -> str:
    """Compile one H3 Director shot into the portable Context-IR floor."""
    body = str(shot.get("prompt", "") or "").strip()
    mode = str(shot.get("h3_mode") or "auto").upper()
    refs = shot.get("references", []) if isinstance(shot.get("references"), list) else []
    if mode == "AUTO":
        mode = "REF2VA" if refs else "T2VA"

    sound_parts: list[str] = []
    sound = str(shot.get("sound", "") or "").strip()
    dialogue = str(shot.get("dialogue", "") or "").strip()
    if sound:
        sound_parts.append(sound)
    if dialogue:
        sound_parts.append(f"Dialogue: {dialogue}")

    shots = max(1, count_shots(body))
    sections = derive_reference_sections(refs, shots) if refs else {}
    explicit = shot.get("reference_sections") if isinstance(shot.get("reference_sections"), dict) else {}
    for name in REF_SECTIONS:
        value = str(explicit.get(name) or "").strip()
        if value:
            sections[name] = value

    return compose(
        mode=mode,
        body=body,
        soundscape=" ".join(sound_parts),
        music=str(shot.get("music", "") or ""),
        seconds=float(shot.get("duration", 5) or 5),
        shots=shots,
        sections=sections,
    )
