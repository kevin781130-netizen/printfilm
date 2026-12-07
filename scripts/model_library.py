"""Operator-run local model inbox. Uses LM Studio's official CLI, never model code."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import time

CATEGORIES = (
    "LLM",
    "Image",
    "Video",
    "3D",
    "Audio",
    "Vision",
    "Components/Checkpoints",
    "Components/DiffusionModels",
    "Components/LoRA",
    "Components/VAE",
    "Components/TextEncoders",
    "Components/CLIP",
    "Components/CLIPVision",
    "Components/ControlNet",
    "Components/IPAdapter",
    "Components/Embeddings",
    "Components/AudioEncoders",
    "Components/Vocoder",
    "Upscale",
    "Interpolation",
    # ComfyUI-compatible shared-model layout for a later Stability Matrix connection.
    "StabilityMatrix/checkpoints",
    "StabilityMatrix/clip",
    "StabilityMatrix/clip_vision",
    "StabilityMatrix/configs",
    "StabilityMatrix/controlnet",
    "StabilityMatrix/diffusers",
    "StabilityMatrix/diffusion_models",
    "StabilityMatrix/embeddings",
    "StabilityMatrix/gligen",
    "StabilityMatrix/hypernetworks",
    "StabilityMatrix/loras",
    "StabilityMatrix/model_patches",
    "StabilityMatrix/photomaker",
    "StabilityMatrix/style_models",
    "StabilityMatrix/text_encoders",
    "StabilityMatrix/unet",
    "StabilityMatrix/upscale_models",
    "StabilityMatrix/vae",
    "StabilityMatrix/vae_approx",
)


def default_model_root(
    *,
    home: Path | None = None,
    environ: dict[str, str] | None = None,
) -> Path:
    """Return the per-user default model root, or an explicit absolute override."""
    values = os.environ if environ is None else environ
    configured = values.get("FILMPRINT_MODEL_ROOT", "")
    if configured.strip():
        root = Path(configured).expanduser()
    else:
        root = (home if home is not None else Path.home()) / "PrintFilm" / "models"
    if not root.is_absolute():
        raise ValueError("FILMPRINT_MODEL_ROOT must be an absolute path")
    return root
WEIGHTS = {".gguf", ".safetensors", ".bin", ".pt", ".pth", ".onnx", ".ckpt"}


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        stream.write(json.dumps(payload, ensure_ascii=False, indent=2))
        temporary = stream.name
    try:
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def linked(path: Path) -> bool:
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def initialize(root: Path) -> None:
    if root.exists() and linked(root):
        raise ValueError("The model library root must be a real directory")
    for category in CATEGORIES:
        target = root / category
        for directory in [target, *list(target.parents)[:len(Path(category).parts) - 1]]:
            if directory.exists() and linked(directory):
                raise ValueError("Model library categories must not be links")
        target.mkdir(parents=True, exist_ok=True)
    (root / ".printfilm").mkdir(exist_ok=True)
    if linked(root / ".printfilm"):
        raise ValueError("The library state directory must not be a link")


def inventory(root: Path) -> list[dict]:
    items = []
    for category in CATEGORIES:
        parent = root / category
        if linked(parent):
            raise ValueError("Model library categories must not be links")
        for directory, children, names in os.walk(parent, followlinks=False):
            children[:] = sorted(name for name in children if not linked(Path(directory) / name))
            for name in sorted(names):
                path = Path(directory) / name
                if path.suffix.casefold() not in WEIGHTS or linked(path) or not path.is_file():
                    continue
                info = path.stat()
                item = {"path": path.relative_to(root).as_posix(), "category": category, "size_bytes": info.st_size, "mtime_ns": info.st_mtime_ns, "status": "ADAPTER_REQUIRED"}
                if category == "LLM" and path.suffix.casefold() == ".gguf":
                    with path.open("rb") as stream:
                        header = stream.read(8)
                    version = struct.unpack("<I", header[4:])[0] if len(header) == 8 else 0
                    item["status"] = "DETECTED" if header[:4] == b"GGUF" and version in {2, 3} else "INVALID_FORMAT"
                    if "mmproj" in name.casefold() or "-of-" in name.casefold():
                        item["status"] = "COMPANION_OR_SHARD_REQUIRES_EXPLICIT_IMPORT"
                items.append(item)
                if len(items) > 10_000:
                    raise ValueError("Model library exceeds 10000 weight files")
    return items


def command(lms: str, args: list[str], *, timeout: int = 60) -> str:
    process = subprocess.run([lms, *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if process.returncode:
        raise RuntimeError((process.stderr or process.stdout or "LM Studio command failed")[-1500:])
    return process.stdout


def text_model_ids(output: str) -> list[str]:
    models = json.loads(output)
    if not isinstance(models, list) or len(models) > 1000:
        raise ValueError("Invalid LM Studio model list")
    ids = []
    for model in models:
        if not isinstance(model, dict) or model.get("type") != "llm" or model.get("format") != "gguf":
            continue
        mid = model.get("modelKey")
        if not isinstance(mid, str) or not mid.strip() or len(mid) > 122 or mid != mid.strip() or any(ord(c) < 32 for c in mid):
            continue
        ids.append(mid)
    if len({mid.casefold() for mid in ids}) != len(ids):
        raise ValueError("LM Studio returned ambiguous model IDs")
    return sorted(ids, key=str.casefold)


def synchronize(root: Path, lms: str, *, import_models: bool = False) -> dict:
    initialize(root)
    state_path = root / ".printfilm/import-state.json"
    if state_path.exists() and (linked(state_path) or state_path.stat().st_size > 4_194_304):
        raise ValueError("Invalid model import state file")
    previous = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    items = inventory(root)
    current = {}
    for item in items:
        key = item["path"]
        fingerprint = [item["size_bytes"], item["mtime_ns"]]
        old = previous.get(key, {})
        current[key] = {"fingerprint": fingerprint}
        if item["status"] != "DETECTED":
            continue
        if old.get("fingerprint") != fingerprint:
            item["status"] = "WAITING_FOR_STABLE_FILE"
        elif old.get("imported"):
            current[key]["imported"] = True
            item["status"] = "IMPORTED_RUNTIME_UNVERIFIED"
        elif import_models:
            path = root / key
            namespace = "printfilm/" + hashlib.sha256(key.encode()).hexdigest()[:16]
            try:
                command(lms, ["import", str(path), "--symbolic-link", "--user-repo", namespace, "--yes"], timeout=120)
                after = path.stat()
                if [after.st_size, after.st_mtime_ns] != fingerprint:
                    raise RuntimeError("Model file changed during import")
                current[key]["imported"] = True
                item["status"] = "IMPORTED_RUNTIME_UNVERIFIED"
            except (OSError, subprocess.SubprocessError, RuntimeError) as error:
                item.update(status="IMPORT_FAILED", error=str(error))
        else:
            item["status"] = "IMPORT_PENDING"
    catalog = {"schema_version": 1, "text_models": [], "files": items, "engine_status": "OFFLINE", "runtime_compatibility": "NOT_VERIFIED"}
    try:
        catalog["text_models"] = text_model_ids(command(lms, ["ls", "--json"]))
        catalog["engine_status"] = "CATALOG_AVAILABLE"
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as error:
        catalog["engine_error"] = str(error)
    write_json(state_path, current)
    write_json(root / ".printfilm/catalog.json", catalog)
    return catalog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "scan", "watch"])
    parser.add_argument("--root", type=Path, default=None, help="Model root (defaults to FILMPRINT_MODEL_ROOT or ~/PrintFilm/models)")
    parser.add_argument("--lms", default=shutil.which("lms") or "lms")
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--import-models", action="store_true", help="Import stable GGUF files through symbolic links; never move or copy weights")
    args = parser.parse_args()
    if args.interval < 5:
        parser.error("interval must be at least 5 seconds")
    root = (args.root if args.root is not None else default_model_root()).expanduser().absolute()
    initialize(root)
    if args.action == "init":
        print("Model library directories initialized", flush=True)
        return
    while True:
        catalog = synchronize(root, args.lms, import_models=args.import_models)
        print(json.dumps({"files": len(catalog["files"]), "text_models": len(catalog["text_models"]), "engine_status": catalog["engine_status"]}), flush=True)
        if args.action == "scan":
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
