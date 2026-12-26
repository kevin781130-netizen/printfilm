from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

MAX_REF_IMAGES = 9
_SUBJECT_TOKEN_RE = re.compile(r"<Subject\s*(\d+)\s*>")


@dataclass(frozen=True)
class SubjectRef:
    character_id: str
    name: str
    image_path: str


@dataclass(frozen=True)
class ShotIdentityResult:
    refs: list[SubjectRef]
    missing_character_ids: list[str]
    bound_subjects: list[str]


def _subject_text(shot: dict[str, Any]) -> str:
    return " ".join(
        str(shot.get(k) or "")
        for k in ("narration", "title", "static_prompt", "video_prompt")
    )


def _split_aliases(value: Any) -> list[str]:
    text = str(value or "")
    for sep in ("，", "、", "；", ";", "/", "|", "｜"):
        text = text.replace(sep, ",")
    return [item.strip() for item in text.split(",") if item.strip() and len(item) <= 12]


def _library(project: dict[str, Any]) -> list[dict[str, Any]]:
    lib = project.get("character_library") or {}
    out: list[dict[str, Any]] = []
    if isinstance(lib, dict):
        for cid, item in lib.items():
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            image = str(item.get("image_path") or item.get("image") or "").strip()
            if name:
                out.append({
                    "character_id": str(cid),
                    "name": name,
                    "image_path": image,
                    "aliases": _split_aliases(item.get("aliases")),
                })
    return out


def _match_names(text: str, lib: list[dict[str, Any]]) -> list[str]:
    matched: list[str] = []
    for entry in lib:
        name = entry["name"]
        terms = ([name] if len(name) >= 2 else []) + list(entry["aliases"])
        for term in terms:
            if term and term in text and name not in matched:
                matched.append(name)
                break
    return matched


class ShotIdentityService:
    def __init__(self, max_ref_images: int = MAX_REF_IMAGES) -> None:
        self.max_ref_images = max_ref_images

    def resolve(self, project: dict[str, Any], shot: dict[str, Any]) -> ShotIdentityResult:
        lib = _library(project)
        text = _subject_text(shot)

        seen: set[str] = set()
        subject_ids: list[str] = []

        # 1. <Subject N> 顯式指定（按角色庫順序索引）
        for m in _SUBJECT_TOKEN_RE.finditer(text):
            n = int(m.group(1))
            if 1 <= n <= len(lib):
                cid = lib[n - 1]["character_id"]
                if cid not in seen:
                    seen.add(cid)
                    subject_ids.append(cid)

        # 2. 逐字/別名自動歸因
        for name in _match_names(text, lib):
            for entry in lib:
                if entry["name"] == name and entry["character_id"] not in seen:
                    seen.add(entry["character_id"])
                    subject_ids.append(entry["character_id"])
                    break

        # 3. 建立 refs，嚴守 max_ref_images，缺圖回報
        refs: list[SubjectRef] = []
        missing: list[str] = []
        bound: list[str] = []
        by_id = {e["character_id"]: e for e in lib}
        for cid in subject_ids:
            entry = by_id.get(cid)
            if entry is None:
                missing.append(cid)
                continue
            if entry["image_path"]:
                if len(refs) < self.max_ref_images:
                    refs.append(SubjectRef(cid, entry["name"], entry["image_path"]))
                    bound.append(entry["name"])
            else:
                missing.append(cid)

        return ShotIdentityResult(refs=refs, missing_character_ids=missing, bound_subjects=bound)
