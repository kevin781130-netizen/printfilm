"""H3 S3-2｜FL2VA manifest 註冊：註冊時核對 manifest 內每個 LoRA 的分級與政策表／操作員決策檔（fail-closed）。

規格 V3 檢查點②：manifest 條目只列 ``lora_refs[].id/sha256/content_rating``；``requires_restricted_ack`` 由政策表推導，
手填值若與推導值不符一律拒絕；分級缺漏、與政策表不同、restricted 項目在決策檔沒有 confirmer=user 且分級相符的紀錄，
全部回 ``MANIFEST_RATING_MISMATCH``，整個條目不註冊。純記憶體登記簿：不連線、不碰 GPU、不寫決策檔、不改 dispatch。
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Mapping

from app.services import h3_lora_adapter as adapter

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ENTRY_KEYS = {"manifest_id", "lora_refs", "requires_restricted_ack"}
_REF_KEYS = {"id", "sha256", "content_rating"}
MISMATCH = "MANIFEST_RATING_MISMATCH"


class Fl2vaManifestError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _read_decisions(path: Path | str | None) -> list[dict[str, Any]]:
    raw = os.environ.get(adapter.RATING_DECISIONS_ENV) if path is None else str(path)
    if not raw or not raw.strip():
        raise Fl2vaManifestError(MISMATCH, "restricted LoRA needs the operator decision file (path not set)")
    try:
        text = Path(raw).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise Fl2vaManifestError(MISMATCH, "the operator decision file is unreadable") from None
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            rows.append(rec)
    return rows


def _normalise_sha(value: Any) -> str:
    sha = value.strip().lower() if isinstance(value, str) else None
    if not (sha and _SHA256.match(sha)):
        raise Fl2vaManifestError("LORA_SHA256_INVALID", "sha256 must be 64 hex characters")
    return sha


class Fl2vaManifestRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._loras: dict[str, dict[str, Any]] = {}

    # ---- read side (always copies)
    def get(self, manifest_id: str) -> dict[str, Any] | None:
        entry = self._entries.get(manifest_id)
        return copy.deepcopy(entry) if entry is not None else None

    def entries(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._entries)

    def loras(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self._loras)

    # ---- write side
    def register(self, entry: Any, *, policy: Mapping[str, Mapping[str, Any]] | None = None,
                 decisions_path: Path | str | None = None, inventory_path: Path | str | None = None) -> dict[str, Any]:
        if not (isinstance(entry, dict) and {"manifest_id", "lora_refs"} <= set(entry) <= _ENTRY_KEYS):
            raise Fl2vaManifestError("MANIFEST_INVALID", "entry must be {manifest_id, lora_refs[, requires_restricted_ack]}")
        manifest_id, refs = entry["manifest_id"], entry["lora_refs"]
        if not (isinstance(manifest_id, str) and manifest_id.strip() and manifest_id == manifest_id.strip()):
            raise Fl2vaManifestError("MANIFEST_INVALID", "manifest_id must be a non-empty trimmed string")
        if not isinstance(refs, list):
            raise Fl2vaManifestError("MANIFEST_INVALID", "lora_refs must be a list")
        for ref in refs:
            if not (isinstance(ref, dict) and {"id", "sha256"} <= set(ref) <= _REF_KEYS and isinstance(ref["id"], str)):
                raise Fl2vaManifestError("MANIFEST_INVALID", "each lora ref must be {id, sha256, content_rating}")
        if len(refs) > adapter.MAX_ACTIVE_LORAS:
            raise Fl2vaManifestError("LORA_TOO_MANY", f"at most {adapter.MAX_ACTIVE_LORAS} LoRAs")
        shas = [_normalise_sha(ref["sha256"]) for ref in refs]
        if len({ref["id"] for ref in refs}) != len(refs):
            raise Fl2vaManifestError("LORA_DUPLICATE", "a LoRA id is listed twice")
        if len(set(shas)) != len(shas):
            raise Fl2vaManifestError("LORA_SHA_DUPLICATE", "a LoRA sha256 is listed twice")

        resolved: list[dict[str, Any]] = []
        for ref, sha in zip(refs, shas):
            try:
                info = adapter.resolve_h3_lora({"id": ref["id"], "sha256": sha}, allow_restricted=True,
                                               policy=policy, inventory_path=inventory_path)
            except adapter.LoraAdapterError as exc:
                raise Fl2vaManifestError(MISMATCH if exc.code == "LORA_RATING_MISSING" else exc.code, str(exc)) from None
            claimed = ref.get("content_rating")
            if not (isinstance(claimed, str) and claimed == info["content_rating"]):
                raise Fl2vaManifestError(MISMATCH, f"{ref['id']} manifest rating differs from the policy table")
            resolved.append(info)

        derived = any(info["restricted"] for info in resolved)
        if "requires_restricted_ack" in entry and entry["requires_restricted_ack"] is not derived:
            raise Fl2vaManifestError(MISMATCH, "requires_restricted_ack is derived from the policy and cannot be hand-set differently")

        restricted = [info for info in resolved if info["restricted"]]
        if restricted:
            rows = _read_decisions(decisions_path)
            for info in restricted:
                mine = [r for r in rows if r.get("id") == info["id"]]
                if not mine or not all(r.get("confirmer") == "user" and r.get("sha256") == info["sha256"]
                                       and r.get("content_rating") == info["content_rating"] for r in mine):
                    raise Fl2vaManifestError(MISMATCH, f"{info['id']} has no matching operator decision record")

        stored = {"manifest_id": manifest_id, "requires_restricted_ack": derived,
                  "lora_refs": [{"id": i["id"], "sha256": i["sha256"], "content_rating": i["content_rating"]} for i in resolved]}
        with self._lock:
            if manifest_id in self._entries:
                raise Fl2vaManifestError("MANIFEST_DUPLICATE", f"{manifest_id} is already registered")
            self._entries[manifest_id] = stored
            for info in resolved:
                self._loras.setdefault(info["sha256"], {"id": info["id"], "sha256": info["sha256"],
                                                        "content_rating": info["content_rating"], "restricted": info["restricted"]})
        return copy.deepcopy(stored)
