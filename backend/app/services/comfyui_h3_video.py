"""ComfyUI MiniMax-H3 text-to-video adapter (LocalVideoAdapter) over the existing h3_basic_t2v workflow export."""
from __future__ import annotations

import asyncio
import copy
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID
from app.services.local_video_provider import UpstreamRequestRejected

MODEL_ID = "h3-t2v-basic"
TASK_PREFIX = "comfyui:"
# node ids in h3_basic_t2v.json
N_SAVE, N_RES, N_SCHED, N_SEED, N_SECONDS, N_TEXT = "92", "115", "124", "129", "133", "144"
ASPECTS = {"16:9": "16:9 (Widescreen)", "9:16": "9:16 (Portrait)", "1:1": "1:1 (Square)"}


class ComfyUiVideoError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


OPTIONAL_NODES = frozenset({"RAMCleanup", "VRAMCleanup"})      # pure pass-through housekeeping; dropped if not installed


class ComfyWorkflowUnavailable(ValueError):
    """The target ComfyUI lacks a node class / model file the workflow needs: refused before /prompt (never sent)."""

    def __init__(self, node_id: str, class_type: str, details: str) -> None:
        super().__init__(f"workflow not runnable on this ComfyUI ({class_type})")
        self.body = {"node_errors": {node_id: {"class_type": class_type, "errors": [{"details": details}]}}}


def _basename(name: str) -> str:
    return str(name).replace("\\", "/").rsplit("/", 1)[-1]


def unet_choices(info: Any) -> list[str]:
    spec = (((info or {}).get("UNETLoader") or {}).get("input") or {}).get("required", {}).get("unet_name")
    if isinstance(spec, list) and spec:
        if isinstance(spec[0], list):
            return [str(x) for x in spec[0]]
        if len(spec) > 1 and isinstance(spec[1], dict) and isinstance(spec[1].get("options"), list):
            return [str(x) for x in spec[1]["options"]]
    return []


def adapt_workflow(wf: dict, info: Any) -> dict:
    """Fit an exported workflow to the live ComfyUI: drop absent OPTIONAL_NODES (rewire consumers to their
    'anything' input), refuse any other absent node, and resolve UNETLoader.unet_name by basename."""
    wf = copy.deepcopy(wf)
    info = info if isinstance(info, dict) else {}
    passthrough: dict[str, Any] = {}
    for node_id, node in list(wf.items()):
        cls = node.get("class_type")
        if cls in info:
            continue
        if cls in OPTIONAL_NODES:
            passthrough[node_id] = node.get("inputs", {}).get("anything")
            del wf[node_id]
            continue
        raise ComfyWorkflowUnavailable(node_id, str(cls), f"node class '{cls}' not available")

    def resolve(link: Any) -> Any:
        seen = set()
        while isinstance(link, list) and link and link[0] in passthrough and link[0] not in seen:
            seen.add(link[0])
            link = passthrough[link[0]]
        return link

    for node_id, node in wf.items():
        for key, val in list(node.get("inputs", {}).items()):
            if isinstance(val, list) and val and val[0] in passthrough:
                target = resolve(val)
                if not (isinstance(target, list) and target and target[0] in wf):
                    raise ComfyWorkflowUnavailable(node_id, str(node.get("class_type")), f"input '{key}' lost its source")
                node["inputs"][key] = list(target)
    choices = unet_choices(info)
    for node_id, node in wf.items():
        if node.get("class_type") == "UNETLoader":
            want = _basename(node["inputs"].get("unet_name", ""))
            hit = next((c for c in choices if _basename(c) == want), None)
            if hit is None:
                raise ComfyWorkflowUnavailable(node_id, "UNETLoader", f"unet_name: '{want}' not available")
            node["inputs"]["unet_name"] = hit
    return wf


class ComfyPromptRejected(UpstreamRequestRejected):
    """ComfyUI /prompt answered 4xx with its own validation shape (error.type or node_errors): nothing was queued,
    retry is safe. Raw body kept on .body/.raw_body only; str() stays fixed text."""

    def __init__(self, status_code: int, body: Any, *, raw_body: bytes | None = None) -> None:
        super().__init__(status_code, f"comfyui rejected the prompt (HTTP {status_code})")
        self.body = body if isinstance(body, dict) else {}
        self.raw_body = raw_body


class ComfyResponseUnknown(RuntimeError):
    """A response we cannot attribute (non-ComfyUI 4xx, truncated/unparsable 2xx): the job MAY be queued -> unconfirmed."""

    def __init__(self, status_code: int, raw_body: bytes | None) -> None:
        super().__init__(f"comfyui response not understood (HTTP {status_code})")
        self.status_code, self.raw_body = status_code, raw_body


# W3655/W3669 P2-1: a definite reject needs the FULL ComfyUI /prompt validation shape -- the known error.type
# AND a non-empty node_errors dict whose entries carry non-empty lists of error dicts. Anything partial or of
# unknown origin (proxy 409/429 JSON, type-only, node_errors-only) -> ComfyResponseUnknown (UNCONFIRMED).
_COMFY_VALIDATION_ERROR_TYPES = frozenset({"prompt_outputs_failed_validation"})


def _has_node_error_structure(node_errors: Any) -> bool:
    if not isinstance(node_errors, dict):
        return False
    return bool(node_errors) and all(isinstance(v, dict) and isinstance(v.get("errors"), list) and v["errors"]
               and all(isinstance(e, dict) and isinstance(e.get("type"), str) for e in v["errors"])
               for v in node_errors.values())


def is_comfy_validation_body(body: Any) -> bool:
    if not isinstance(body, dict):
        return False
    err = body.get("error")
    known_type = isinstance(err, dict) and err.get("type") in _COMFY_VALIDATION_ERROR_TYPES
    return known_type and _has_node_error_structure(body.get("node_errors"))


class UrllibComfyHttp:
    def __init__(self, base_url: str = "http://127.0.0.1:8188", timeout: float = 30.0) -> None:
        self.base, self.timeout = base_url.rstrip("/"), timeout

    def post_json(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as exc:
            if 400 <= exc.code < 500 and exc.code != 408:
                raw = exc.read()
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except ValueError:
                    parsed = None
                if is_comfy_validation_body(parsed):
                    raise ComfyPromptRejected(exc.code, parsed, raw_body=raw) from exc
                raise ComfyResponseUnknown(exc.code, raw) from exc
            raise
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as exc:                     # 2xx but truncated/garbled: the prompt may be queued
            raise ComfyResponseUnknown(200, raw) from exc

    def get_json(self, path: str) -> dict:
        with urllib.request.urlopen(self.base + path, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def get_bytes(self, path: str) -> bytes:
        with urllib.request.urlopen(self.base + path, timeout=self.timeout) as r:
            return r.read()


class ComfyUiH3VideoAdapter:
    def __init__(self, http: Any, *, workflow_path: str | Path, steps: int = 8, megapixels: float = 0.25, seed: int = 20261228,
                 poll_interval: float = 3.0) -> None:
        self.http, self.workflow_path = http, Path(workflow_path)
        self.steps, self.megapixels, self.seed, self.poll_interval = steps, megapixels, seed, poll_interval

    def resolve_channel(self, model_id: str) -> str | None:
        return LOCAL_COMFYUI_VIDEO_CHANNEL_ID if model_id == MODEL_ID else None

    def build_workflow(self, *, prompt: str, duration: int, aspect_ratio: str) -> dict:
        wf = json.loads(self.workflow_path.read_text(encoding="utf-8"))
        wf = copy.deepcopy(wf.get("prompt", wf))
        for node in (N_SAVE, N_RES, N_SCHED, N_SEED, N_SECONDS, N_TEXT):
            if node not in wf:
                raise ComfyUiVideoError("WORKFLOW_SHAPE", f"workflow node {node} missing")
        wf[N_TEXT]["inputs"]["text"] = prompt
        wf[N_SECONDS]["inputs"]["value"] = duration
        wf[N_SCHED]["inputs"]["steps"] = self.steps
        wf[N_SEED]["inputs"]["noise_seed"] = self.seed
        wf[N_RES]["inputs"]["megapixels"] = self.megapixels
        wf[N_RES]["inputs"]["aspect_ratio"] = ASPECTS.get(aspect_ratio, wf[N_RES]["inputs"].get("aspect_ratio"))
        wf[N_SAVE]["inputs"]["filename_prefix"] = "e2e_one_shot/clip"
        return wf

    async def submit_video(self, *, channel_id: str, prompt: str, duration: int, resolution: str, aspect_ratio: str) -> Any:
        info = await asyncio.to_thread(self.http.get_json, "/object_info")
        wf = adapt_workflow(self.build_workflow(prompt=prompt, duration=duration, aspect_ratio=aspect_ratio), info)
        res = await asyncio.to_thread(self.http.post_json, "/prompt", {"prompt": wf})
        pid = res.get("prompt_id") if isinstance(res, dict) else None
        return f"{TASK_PREFIX}{pid}" if isinstance(pid, str) and pid else None

    async def wait_for_video(self, task_id: str, *, timeout: float) -> tuple[str, bytes]:
        if not task_id.startswith(TASK_PREFIX):
            raise ComfyUiVideoError("TASK_ID_INVALID", "not a comfyui task id")
        pid = task_id[len(TASK_PREFIX):]
        deadline = time.monotonic() + timeout
        while True:
            hist = await asyncio.to_thread(self.http.get_json, f"/history/{urllib.parse.quote(pid)}")
            item = hist.get(pid) if isinstance(hist, dict) else None
            if item:
                status = item.get("status") or {}
                if status.get("status_str") == "error" or status.get("completed") is False:
                    raise ComfyUiVideoError("ENGINE_FAILED", f"comfyui status {status.get('status_str')!r}")
                for out in (item.get("outputs") or {}).values():
                    for key in ("videos", "gifs", "images"):
                        for f in out.get(key) or []:
                            if str(f.get("filename", "")).lower().endswith((".mp4", ".webm", ".mov", ".mkv")):
                                q = urllib.parse.urlencode({"filename": f["filename"], "subfolder": f.get("subfolder", ""),
                                                            "type": f.get("type", "output")})
                                return f["filename"], await asyncio.to_thread(self.http.get_bytes, f"/view?{q}")
                raise ComfyUiVideoError("NO_VIDEO_OUTPUT", "job finished without a video file")
            if time.monotonic() >= deadline:
                raise ComfyUiVideoError("WAIT_TIMEOUT", f"no result within {timeout}s")
            await asyncio.sleep(self.poll_interval)
