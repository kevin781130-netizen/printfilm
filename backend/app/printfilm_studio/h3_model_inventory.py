"""H3 S1 model inventory catalog (read-only data, no model files are touched).

``h3_model_inventory.json`` records the files found by the H3 S1 scan (name, size,
sha256). The loader is fail-closed: any deviation from the schema raises
``InventoryError``. The public view omits every filesystem path. The allowed kinds and their
directories are data (``h3_model_kinds.json``), so adding a kind needs no code change.
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_PATH = Path(__file__).with_name("h3_model_inventory.json")
_ROOT_KEYS = {"schema_version", "entry_count", "unique_sha256_count", "entries"}
_ENTRY_KEYS = {"id", "source", "rel_path", "name", "kind", "size_bytes", "sha256", "duplicate_of"}
_PUBLIC_KEYS = ("id", "source", "name", "kind", "size_bytes", "sha256", "duplicate_of")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"h3s1-\d{3}\Z")
_SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")

DEFAULT_KINDS_PATH = Path(__file__).with_name("h3_model_kinds.json")
_KINDS_KEYS = {"schema_version", "model_roots", "kinds", "special_kind_roots"}
_KIND_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")


class InventoryError(ValueError):
    """The inventory data is missing, malformed or inconsistent."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise InventoryError(message)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InventoryError("duplicate inventory JSON key")
        result[key] = value
    return result


def _segments(value: Any, what: str) -> tuple[str, ...]:
    _require(
        isinstance(value, list) and value and all(type(p) is str and _SEGMENT.match(p) and p not in (".", "..") for p in value),
        f"kind table {what} must be a non-empty list of clean path segments",
    )
    return tuple(value)


def load_kind_table(path: Path | str | None = None) -> dict[str, Any]:
    """Load the allowed-kind policy (model roots, kind directories, special kind roots) from data; fail closed."""
    target = Path(path) if path is not None else DEFAULT_KINDS_PATH
    try:
        doc = json.loads(target.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except InventoryError:
        raise
    except (OSError, ValueError) as exc:
        raise InventoryError("kind table unreadable or not valid JSON") from exc
    _require(isinstance(doc, dict) and set(doc) == _KINDS_KEYS, "kind table root has wrong shape")
    _require(type(doc["schema_version"]) is int and doc["schema_version"] == SCHEMA_VERSION, "unsupported kind table schema_version")
    roots_raw = doc["model_roots"]
    _require(isinstance(roots_raw, list) and roots_raw, "kind table model_roots must be a non-empty list")
    roots = tuple(_segments(r, "model root") for r in roots_raw)
    kinds_raw = doc["kinds"]
    _require(isinstance(kinds_raw, list) and kinds_raw, "kind table kinds must be a non-empty list")
    _require(all(type(k) is str and _KIND_NAME.match(k) and k not in (".", "..") for k in kinds_raw), "kind table has an invalid kind name")
    _require(len(set(kinds_raw)) == len(kinds_raw), "kind table has a duplicate kind")
    special_raw = doc["special_kind_roots"]
    _require(isinstance(special_raw, dict), "kind table special_kind_roots must be an object")
    special: dict[str, tuple[str, ...]] = {}
    for name, root in special_raw.items():
        _require(_KIND_NAME.match(name) is not None and name not in kinds_raw, f"kind table special kind {name!r} is invalid or collides")
        special[name] = _segments(root, "special kind root")
    return {"model_roots": roots, "kinds": frozenset(kinds_raw), "special_kind_roots": special}


def _kind_matches_path(kind: str, parts: tuple[str, ...], table: dict[str, Any]) -> bool:
    special = table["special_kind_roots"].get(kind)
    if special is not None:
        return len(parts) > len(special) and parts[:len(special)] == special
    return kind in table["kinds"] and any(
        len(parts) > len(root) + 1 and parts[:len(root) + 1] == (*root, kind)
        for root in table["model_roots"]
    )


def _validate_entry(entry: Any, index: int, table: dict[str, Any]) -> None:
    _require(isinstance(entry, dict), f"entry {index} is not an object")
    _require(set(entry) == _ENTRY_KEYS, f"entry {index} has wrong keys")
    for key in ("id", "source", "rel_path", "name", "kind", "sha256"):
        _require(type(entry[key]) is str and entry[key] != "", f"entry {index} {key} must be a non-empty string")
    _require(_ID.match(entry["id"]) is not None, f"entry {index} bad id")
    _require(_SOURCE.match(entry["source"]) is not None, f"entry {index} bad source")
    _require(_SHA256.match(entry["sha256"]) is not None, f"entry {index} sha256 must be 64 lowercase hex")
    _require(type(entry["size_bytes"]) is int and entry["size_bytes"] > 0, f"entry {index} bad size_bytes")
    rel = entry["rel_path"]
    parts = tuple(rel.split("/"))
    _require(
        not rel.startswith("/") and "\\" not in rel and ":" not in rel
        and all(part not in ("", ".", "..") for part in parts)
        and PurePosixPath(rel).as_posix() == rel,
        f"entry {index} rel_path must be a clean relative posix path",
    )
    _require(entry["name"] == parts[-1], f"entry {index} name does not match rel_path")
    _require(_kind_matches_path(entry["kind"], parts, table), f"entry {index} kind does not match rel_path")
    dup = entry["duplicate_of"]
    _require(dup is None or (type(dup) is str and _ID.match(dup) is not None), f"entry {index} bad duplicate_of")


def load_h3_inventory(path: Path | str | None = None, *, kinds_path: Path | str | None = None) -> dict[str, Any]:
    """Load and fully validate the inventory; raise ``InventoryError`` on any problem."""
    table = load_kind_table(kinds_path)
    target = Path(path) if path is not None else DEFAULT_PATH
    try:
        doc = json.loads(target.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except InventoryError:
        raise
    except (OSError, ValueError) as exc:
        raise InventoryError("inventory file unreadable or not valid JSON") from exc
    _require(isinstance(doc, dict) and set(doc) == _ROOT_KEYS, "inventory root has wrong shape")
    _require(type(doc["schema_version"]) is int and doc["schema_version"] == SCHEMA_VERSION, "unsupported schema_version")
    entries = doc["entries"]
    _require(isinstance(entries, list) and entries, "entries must be a non-empty list")
    for index, entry in enumerate(entries):
        _validate_entry(entry, index, table)
    ids = [e["id"] for e in entries]
    _require(len(set(ids)) == len(ids), "duplicate entry id")
    _require(
        len({(e["source"], e["rel_path"]) for e in entries}) == len(entries), "duplicate source/rel_path"
    )
    first_by_sha: dict[str, dict[str, Any]] = {}
    for entry in entries:
        owner = first_by_sha.get(entry["sha256"])
        if owner is None:
            first_by_sha[entry["sha256"]] = entry
            _require(entry["duplicate_of"] is None, f"{entry['id']} claims duplicate_of but is the first with its sha256")
        else:
            _require(entry["duplicate_of"] == owner["id"], f"{entry['id']} repeats a sha256 without duplicate_of")
            _require(entry["size_bytes"] == owner["size_bytes"], f"{entry['id']} duplicate size differs")
    _require(type(doc["entry_count"]) is int and doc["entry_count"] == len(entries), "entry_count mismatch")
    _require(
        type(doc["unique_sha256_count"]) is int and doc["unique_sha256_count"] == len(first_by_sha),
        "unique_sha256_count mismatch",
    )
    return doc


def public_h3_inventory(path: Path | str | None = None, *, kinds_path: Path | str | None = None) -> dict[str, Any]:
    """Path-free projection of the validated inventory (no ``rel_path``)."""
    doc = load_h3_inventory(path, kinds_path=kinds_path)
    return {
        "schema_version": doc["schema_version"],
        "entry_count": doc["entry_count"],
        "unique_sha256_count": doc["unique_sha256_count"],
        "entries": [{key: entry[key] for key in _PUBLIC_KEYS} for entry in doc["entries"]],
    }
