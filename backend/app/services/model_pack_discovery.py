"""Safe, metadata-only discovery of explicitly configured local model packs.

A discovered pack is not proof that a runtime can execute it. This module never
imports model code, invokes loaders, downloads files, or changes model weights.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.config import get_settings
from app.services.media_models import MediaAdapterRequiredError, resolve_architecture_adapter


MODEL_PACK_MANIFEST = "modelpack.json"
MODEL_PACK_SCHEMA_VERSION = 1
MAX_MODEL_PACK_ROOTS = 32
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_COMPONENTS = 128
HASH_CHUNK_BYTES = 1024 * 1024

ModelPackCapability = Literal["llm", "text", "image", "video", "3d", "audio", "vision"]
ModelPackComponentKind = Literal[
    "weights",
    "base_model",
    "checkpoint",
    "safetensors",
    "gguf",
    "onnx",
    "unet",
    "diffusion_model",
    "lora",
    "vae",
    "text_encoder",
    "vision_encoder",
    "audio_encoder",
    "vocoder",
    "controlnet",
    "tokenizer",
    "clip",
    "clip_vision",
    "embedding",
    "adapter",
    "3d_asset",
    "config",
    "other",
]


class ModelPackComponent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    kind: ModelPackComponentKind
    path: str = Field(min_length=1, max_length=1024)
    required: bool = True
    depends_on: list[str] = Field(default_factory=list, max_length=64)


class ModelPackManifest(BaseModel):
    """Versioned, declarative description of files belonging to one model pack."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1]
    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    name: str = Field(min_length=1, max_length=160)
    version: str = Field(min_length=1, max_length=80)
    family: str = Field(min_length=1, max_length=100)
    architecture: str = Field(min_length=1, max_length=100)
    capabilities: list[ModelPackCapability] = Field(min_length=1, max_length=7)
    components: list[ModelPackComponent] = Field(min_length=1, max_length=MAX_COMPONENTS)
    description: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def validate_component_graph(self) -> "ModelPackManifest":
        if len(self.capabilities) != len(set(self.capabilities)):
            raise ValueError("capabilities must be unique")

        component_ids = [item.id for item in self.components]
        if len(component_ids) != len(set(component_ids)):
            raise ValueError("component ids must be unique")

        component_paths = [item.path.casefold() for item in self.components]
        if len(component_paths) != len(set(component_paths)):
            raise ValueError("component paths must be unique")

        known_ids = set(component_ids)
        graph: dict[str, list[str]] = {}
        for component in self.components:
            if len(component.depends_on) != len(set(component.depends_on)):
                raise ValueError(f"component {component.id!r} has duplicate dependencies")
            unknown = sorted(set(component.depends_on) - known_ids)
            if unknown:
                raise ValueError(f"component {component.id!r} depends on unknown components: {', '.join(unknown)}")
            if component.id in component.depends_on:
                raise ValueError(f"component {component.id!r} cannot depend on itself")
            graph[component.id] = component.depends_on

        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(component_id: str) -> None:
            if component_id in visiting:
                raise ValueError("component dependencies must not contain cycles")
            if component_id in visited:
                return
            visiting.add(component_id)
            for dependency in graph[component_id]:
                visit(dependency)
            visiting.remove(component_id)
            visited.add(component_id)

        for component_id in sorted(graph):
            visit(component_id)
        return self


def resolve_component_load_order(manifest: ModelPackManifest) -> list[str]:
    """Return deterministic dependency-first order for a trusted adapter to load."""
    by_id = {component.id: component for component in manifest.components}
    visited: set[str] = set()
    ordered: list[str] = []

    def visit(component_id: str) -> None:
        if component_id in visited:
            return
        component = by_id[component_id]
        for dependency_id in component.depends_on:
            visit(dependency_id)
        visited.add(component_id)
        ordered.append(component_id)

    for component in manifest.components:
        visit(component.id)
    return ordered

class _UnsafeModelPackPath(ValueError):
    pass


def _is_reparse_point(info: os.stat_result) -> bool:
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(getattr(info, "st_file_attributes", 0) & flag)


def _is_link_or_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or _is_reparse_point(info)


def _entry_exists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def _open_regular_file(path: Path):
    """Open a regular file without following a final symlink/reparse point."""
    if _is_link_or_reparse(path):
        raise _UnsafeModelPackPath("symlink or reparse point is not allowed")
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise _UnsafeModelPackPath("component is not a regular file")

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or _is_reparse_point(opened)
            or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino)
        ):
            raise _UnsafeModelPackPath("file changed or resolved to a non-regular file while opening")
        return os.fdopen(descriptor, "rb")
    except Exception:
        os.close(descriptor)
        raise


def _read_manifest(path: Path) -> dict:
    with _open_regular_file(path) as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError(f"manifest exceeds {MAX_MANIFEST_BYTES} bytes")
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("manifest root must be a JSON object")
    return payload


def _validation_messages(error: ValidationError) -> list[str]:
    messages: list[str] = []
    for item in error.errors(include_input=False):
        location = ".".join(str(part) for part in item.get("loc", ())) or "manifest"
        messages.append(f"{location}: {item.get('msg', 'invalid value')}")
    return messages


def _safe_component_file(pack_dir: Path, relative_path: str) -> Path:
    """Resolve a manifest-relative file while rejecting traversal and links."""
    if (
        not relative_path
        or "\x00" in relative_path
        or "\\" in relative_path
        or PurePosixPath(relative_path).is_absolute()
        or PureWindowsPath(relative_path).is_absolute()
        or PureWindowsPath(relative_path).drive
    ):
        raise _UnsafeModelPackPath("component path must be a relative POSIX path")

    parts = relative_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise _UnsafeModelPackPath("component path contains an unsafe path segment")

    current = pack_dir
    for index, part in enumerate(parts):
        current = current / part
        if _is_link_or_reparse(current):
            raise _UnsafeModelPackPath("component path traverses a symlink or reparse point")
        if index < len(parts) - 1 and _entry_exists(current) and not current.is_dir():
            raise _UnsafeModelPackPath("component path traverses a non-directory entry")

    try:
        resolved = current.resolve(strict=True)
        resolved_pack = pack_dir.resolve(strict=True)
    except FileNotFoundError:
        raise
    except OSError as error:
        raise OSError("component path cannot be resolved") from error

    try:
        resolved.relative_to(resolved_pack)
    except ValueError:
        raise _UnsafeModelPackPath("component path escapes its model-pack directory") from None
    return current


def _scan_component(pack_dir: Path, component: ModelPackComponent) -> dict:
    result = {
        "id": component.id,
        "kind": component.kind,
        "path": component.path,
        "required": component.required,
        "depends_on": list(component.depends_on),
        "status": "MISSING",
        "size_bytes": None,
        "sha256": None,
    }
    try:
        path = _safe_component_file(pack_dir, component.path)
        with _open_regular_file(path) as stream:
            before = os.fstat(stream.fileno())
            digest = hashlib.sha256()
            while True:
                chunk = stream.read(HASH_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
            after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ino,
        ):
            result["status"] = "UNSTABLE_COMPONENT"
            return result
        result.update(status="PRESENT", size_bytes=after.st_size, sha256=digest.hexdigest())
    except FileNotFoundError:
        result["status"] = "MISSING" if component.required else "MISSING_OPTIONAL"
    except _UnsafeModelPackPath:
        result["status"] = "UNSAFE_PATH"
    except OSError:
        result["status"] = "UNREADABLE_COMPONENT"
    return result


def _scan_pack(pack_dir: Path) -> dict:
    report = {
        "directory": pack_dir.name,
        "manifest": MODEL_PACK_MANIFEST,
        "status": "INVALID_MANIFEST",
        "discovery_status": "INVALID_MANIFEST",
        "adapter_status": "NOT_EVALUATED",
        "adapter_id": None,
        "runtime_compatibility": "NOT_VERIFIED",
        "model": None,
        "components": [],
        "errors": [],
    }
    manifest_path = pack_dir / MODEL_PACK_MANIFEST
    if _is_link_or_reparse(manifest_path):
        report.update(
            status="UNSAFE_PATH", discovery_status="UNSAFE_PATH",
            errors=["manifest must not be a symlink or reparse point"],
        )
        return report

    try:
        payload = _read_manifest(manifest_path)
    except _UnsafeModelPackPath:
        report.update(status="UNSAFE_PATH", errors=["manifest is not a safe regular file"])
        return report
    except FileNotFoundError:
        report.update(status="INVALID_MANIFEST", errors=["modelpack.json is missing"])
        return report
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        report.update(status="INVALID_MANIFEST", errors=[f"manifest cannot be read: {error}"])
        return report

    try:
        manifest = ModelPackManifest.model_validate(payload)
    except ValidationError as error:
        report["errors"] = _validation_messages(error)
        return report

    report["model"] = {
        "id": manifest.id,
        "name": manifest.name,
        "version": manifest.version,
        "family": manifest.family,
        "architecture": manifest.architecture,
        "capabilities": list(manifest.capabilities),
        "description": manifest.description,
    }
    try:
        adapter = resolve_architecture_adapter(manifest.architecture, manifest.capabilities)
        report["adapter_status"] = "REGISTERED"
        report["adapter_id"] = adapter.adapter_id
    except MediaAdapterRequiredError as error:
        report["adapter_status"] = "ADAPTER_REQUIRED"
        report["adapter_error"] = str(error)
    components = [_scan_component(pack_dir, item) for item in manifest.components]
    report["components"] = components
    component_load_order = resolve_component_load_order(manifest)

    status_by_id = {item["id"]: item["status"] for item in components}
    required_dependency_missing = False
    # Propagate missing dependencies through the acyclic graph. A required
    # component with a missing dependency blocks the pack; an optional one
    # remains visible but cannot be configured.
    for _ in range(len(components)):
        changed = False
        for item in components:
            if item["status"] != "PRESENT":
                continue
            missing = [dependency for dependency in item["depends_on"] if status_by_id.get(dependency) != "PRESENT"]
            if missing:
                item["status"] = "MISSING_DEPENDENCY"
                item["missing_dependencies"] = missing
                status_by_id[item["id"]] = "MISSING_DEPENDENCY"
                required_dependency_missing = required_dependency_missing or bool(item["required"])
                changed = True
        if not changed:
            break

    report["component_load_order"] = [
        component_id for component_id in component_load_order
        if status_by_id.get(component_id) == "PRESENT"
    ]
    statuses = {item["status"] for item in components}
    if "UNSAFE_PATH" in statuses:
        report["status"] = report["discovery_status"] = "UNSAFE_PATH"
        report["errors"] = ["one or more component paths are unsafe"]
    elif "UNREADABLE_COMPONENT" in statuses:
        report["status"] = report["discovery_status"] = "UNREADABLE_COMPONENT"
        report["errors"] = ["one or more components could not be read"]
    elif "UNSTABLE_COMPONENT" in statuses:
        report["status"] = report["discovery_status"] = "UNSTABLE_COMPONENT"
        report["errors"] = ["one or more components changed while being hashed"]
    elif "MISSING" in statuses or required_dependency_missing:
        report["status"] = report["discovery_status"] = "MISSING_COMPONENTS"
        report["errors"] = ["one or more required components or dependencies are missing"]
    else:
        report["discovery_status"] = "DISCOVERED"
        if report["adapter_status"] == "REGISTERED":
            report["status"] = "DISCOVERED"
        else:
            report["status"] = "ADAPTER_REQUIRED"
            report["errors"] = [report.get("adapter_error", "no trusted architecture adapter is registered")]
    return report


def scan_model_pack_roots(roots: Iterable[str | Path]) -> dict:
    """Scan only the explicitly supplied roots and their immediate pack folders.

    A configured root may itself be a pack (contains modelpack.json), or a
    container whose immediate child directories are packs. No recursive walk
    or directory traversal outside these roots is performed.
    """
    configured = list(roots or [])
    result = {"schema_version": MODEL_PACK_SCHEMA_VERSION, "roots_scanned": [], "root_errors": [], "packs": []}
    if len(configured) > MAX_MODEL_PACK_ROOTS:
        result["root_errors"].append({
            "root": "",
            "code": "TOO_MANY_ROOTS",
            "message": f"at most {MAX_MODEL_PACK_ROOTS} model-pack roots may be configured",
        })
        return result

    normalized_roots = sorted(
        {str(Path(item).expanduser()) for item in configured if str(item).strip()},
        key=str.casefold,
    )
    seen_roots: set[str] = set()
    seen_packs: set[str] = set()

    for raw_root in normalized_roots:
        root = Path(raw_root)
        if _is_link_or_reparse(root):
            result["root_errors"].append({
                "root": raw_root, "code": "UNSAFE_ROOT", "message": "model-pack root must not be a symlink or reparse point",
            })
            continue
        try:
            resolved_root = root.resolve(strict=True)
        except FileNotFoundError:
            result["root_errors"].append({
                "root": raw_root, "code": "ROOT_UNAVAILABLE", "message": "configured model-pack root does not exist",
            })
            continue
        except OSError:
            result["root_errors"].append({
                "root": raw_root, "code": "ROOT_UNAVAILABLE", "message": "configured model-pack root cannot be resolved",
            })
            continue
        if not resolved_root.is_dir():
            result["root_errors"].append({
                "root": raw_root, "code": "ROOT_UNAVAILABLE", "message": "configured model-pack root is not a directory",
            })
            continue

        root_key = str(resolved_root).casefold()
        if root_key in seen_roots:
            continue
        seen_roots.add(root_key)
        result["roots_scanned"].append(str(resolved_root))

        if _entry_exists(resolved_root / MODEL_PACK_MANIFEST):
            candidates = [resolved_root]
        else:
            candidates = []
            try:
                with os.scandir(resolved_root) as entries:
                    ordered_entries = sorted(entries, key=lambda entry: entry.name.casefold())
                for entry in ordered_entries:
                    child = Path(entry.path)
                    if _is_link_or_reparse(child):
                        result["root_errors"].append({
                            "root": str(resolved_root / entry.name),
                            "code": "UNSAFE_PACK_DIRECTORY",
                            "message": "symlink or reparse-point directories are not scanned",
                        })
                        continue
                    if entry.is_dir(follow_symlinks=False) and _entry_exists(child / MODEL_PACK_MANIFEST):
                        candidates.append(child.resolve(strict=True))
            except OSError:
                result["root_errors"].append({
                    "root": str(resolved_root),
                    "code": "ROOT_UNREADABLE",
                    "message": "configured model-pack root cannot be listed",
                })
                continue

        for pack_dir in candidates:
            pack_key = str(pack_dir).casefold()
            if pack_key in seen_packs:
                continue
            seen_packs.add(pack_key)
            result["packs"].append(_scan_pack(pack_dir))

    result["roots_scanned"].sort(key=str.casefold)
    result["root_errors"].sort(key=lambda item: (item["root"].casefold(), item["code"]))
    result["packs"].sort(key=lambda item: (item["directory"].casefold(), (item["model"] or {}).get("id", "")))
    return result


def scan_configured_model_packs() -> dict:
    """Scan roots explicitly supplied through MODEL_PACK_ROOTS (JSON array)."""
    return scan_model_pack_roots(get_settings().model_pack_roots)
