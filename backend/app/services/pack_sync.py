"""Opt-in synchronization of operator-pinned model packs, never executable adapters."""
import asyncio
import hashlib
import json
import logging
from pathlib import Path, PureWindowsPath
import re
import shutil
import tempfile
import time

import httpx

from app.services.gpu_lease import _os_file_lock, _LockBusy
from app.services.model_pack_discovery import (
    MODEL_PACK_MANIFEST, ModelPackManifest, _is_link_or_reparse, _scan_pack,
)

log = logging.getLogger(__name__)


def _source(entry, hosts):
    url = httpx.URL(entry["url"])
    if (url.scheme != "https" or not url.host or url.host not in hosts or url.userinfo
            or url.port not in (None, 443) or url.fragment):
        raise ValueError("SOURCE_NOT_APPROVED")
    if type(entry["bytes"]) is not int or entry["bytes"] <= 0 or not re.fullmatch("[0-9a-f]{64}", entry["sha256"]):
        raise ValueError("MISSING_PIN")
    return url


def _download(client, source, path, hosts):
    for attempt in range(3):
        try:
            url = _source(source, hosts)
            for _ in range(6):
                with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
                    if response.is_redirect:
                        url = _source({**source, "url": str(url.join(response.headers["location"]))}, hosts)
                        continue
                    response.raise_for_status()
                    digest = hashlib.sha256()
                    size = 0
                    with path.open("xb") as out:
                        for chunk in response.iter_bytes(1024 * 1024):
                            size += len(chunk)
                            if size > source["bytes"]:
                                raise ValueError("SIZE_MISMATCH")
                            digest.update(chunk)
                            out.write(chunk)
                    if size != source["bytes"] or digest.hexdigest() != source["sha256"]:
                        raise ValueError("INTEGRITY_FAILED")
                    return
            raise ValueError("TOO_MANY_REDIRECTS")
        except httpx.TransportError:
            path.unlink(missing_ok=True)
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def _install(root, spec, hosts, client):
    manifest = ModelPackManifest.model_validate(spec["manifest"])
    sources = spec["files"]
    if not isinstance(sources, dict) or manifest.id.endswith(".") or set(sources) != {c.id for c in manifest.components} or PureWindowsPath(manifest.id).is_reserved():
        raise ValueError("INVALID_PACK")
    for c in manifest.components:
        parts = c.path.split("/")
        if any(not re.fullmatch(r"[\w.-][\w. -]*", p) or p.endswith((".", " ")) or PureWindowsPath(p).is_reserved()
               for p in parts) or parts[0].lower() == MODEL_PACK_MANIFEST:
            raise ValueError("INVALID_PATH")
        _source(sources[c.id], hosts)
    target = root / manifest.id
    if _is_link_or_reparse(target):
        raise ValueError("UNSAFE_TARGET")

    def verify(folder):
        report = _scan_pack(folder)
        if report["status"] not in ("DISCOVERED", "ADAPTER_REQUIRED"):
            raise ValueError("INVALID_PACK")
        if json.loads((folder / MODEL_PACK_MANIFEST).read_text("utf-8")) != manifest.model_dump(mode="json"):
            raise ValueError("MANIFEST_CONFLICT")
        for item in report["components"]:
            src = sources[item["id"]]
            if item["sha256"] != src["sha256"] or item["size_bytes"] != src["bytes"]:
                raise ValueError("INTEGRITY_FAILED")
        return report["status"]

    if target.exists():
        return {"id": manifest.id, "state": verify(target), "installed": False}
    if shutil.disk_usage(root).free < sum(x["bytes"] for x in sources.values()) + 64 * 1024**2:
        raise ValueError("DISK_FULL")
    with tempfile.TemporaryDirectory(dir=root, prefix=".sync-") as staging:
        folder = Path(staging) / "pack"
        folder.mkdir()
        for c in manifest.components:
            dest = folder / c.path
            dest.parent.mkdir(parents=True, exist_ok=True)
            _download(client, sources[c.id], dest, hosts)
        (folder / MODEL_PACK_MANIFEST).write_text(manifest.model_dump_json(), encoding="utf-8")
        state = verify(folder)
        if target.exists() or _is_link_or_reparse(target):
            raise ValueError("TARGET_CONFLICT")
        folder.rename(target)
    return {"id": manifest.id, "state": state, "installed": True}


def sync(settings, *, transport=None):
    if not settings.model_sync_catalog:
        return {"state": "DISABLED"}
    if not settings.model_pack_roots:
        return {"state": "NO_ROOT"}
    root = Path(settings.model_pack_roots[0])
    if not root.is_dir() or _is_link_or_reparse(root) or (root / MODEL_PACK_MANIFEST).exists():
        return {"state": "INVALID_ROOT"}
    results = []
    try:
        specs = json.loads(Path(settings.model_sync_catalog).read_text("utf-8"))
        if not isinstance(specs, list) or len(specs) > 64:
            return {"state": "INVALID_CATALOG"}
        if not all(isinstance(item, dict) and isinstance(item.get("manifest"), dict) for item in specs):
            return {"state": "INVALID_CATALOG"}
        if len({str(item["manifest"].get("id")).casefold() for item in specs}) != len(specs):
            return {"state": "DUPLICATE_PACK"}
        lock = root / ".model-sync.lock"
        if _is_link_or_reparse(lock):
            return {"state": "INVALID_ROOT"}
        with _os_file_lock(lock, blocking=False), httpx.Client(
            transport=transport, timeout=60, trust_env=False, follow_redirects=False
        ) as client:
            for index, spec in enumerate(specs):
                try:
                    results.append(_install(root, spec, settings.model_sync_hosts, client))
                except (KeyError, TypeError, ValueError, OSError, httpx.HTTPError) as exc:
                    code = str(exc) if type(exc) is ValueError and re.fullmatch("[A-Z_]+", str(exc)) else type(exc).__name__
                    results.append({"index": index, "state": "FAILED", "code": code})
    except _LockBusy:
        return {"state": "BUSY"}
    except (OSError, ValueError):
        return {"state": "INVALID_CATALOG"}
    return {"state": "INCOMPLETE" if any(r["state"] == "FAILED" for r in results) else "DONE", "packs": results}


async def startup_sync(settings):
    log.info("Model sync %s", await asyncio.to_thread(sync, settings))
