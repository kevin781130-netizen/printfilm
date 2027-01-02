"""W4355：導演台角色／場景定稿圖的 ComfyUI 出圖路徑（專案影像模型 = fineview-h3i-v2）。

只做文生圖（t2i）。持有共用 GPU 鎖（gpu_mutex.py）直到出圖結束，成功或失敗都釋放，並請 ComfyUI 卸載權重。
"""
from __future__ import annotations

import asyncio
import os
import secrets
import subprocess
import sys
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

from app.services.comfyui.client import ComfyUIClient
from app.services.comfyui.graph import apply_template
from app.services.comfyui.workflow_registry import compatibility, get_workflow_registry

COMFY_STILL_MODELS = frozenset({"fineview-h3i-v2"})
COMFY_URL = os.environ.get("FILMPRINT_COMFYUI_URL", "http://127.0.0.1:8188")
GPU_MUTEX = os.environ.get("FILMPRINT_GPU_MUTEX", r"D:\AI\orca-dispatch\gpu_mutex.py")
STILL_STEPS = 6
POLL_SECONDS = 5
MAX_POLLS = 240


class ComfyStillError(RuntimeError):
    pass


def _mutex(action: str, task: str) -> None:
    args = [sys.executable, "-B", GPU_MUTEX, action, "--owner", "filmprint-director", "--task", task]
    if action == "acquire":
        args += ["--ttl", "1800"]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0 and action == "acquire":
        raise ComfyStillError("GPU is busy (lock held by another job)")


async def _generate(model_id: str, prompt: str, size: tuple[int, int], out_path: Path) -> None:
    client = ComfyUIClient(COMFY_URL, timeout=60.0)
    tpl = get_workflow_registry().select(model_id, output_type="image", has_reference=False)
    compat = compatibility(tpl, await client.object_info())
    if compat["status"] != "COMPATIBLE":
        raise ComfyStillError(f"Workflow not compatible: {compat['problems']}")
    applied = apply_template(tpl.data, {"prompt": prompt, "width": size[0], "height": size[1],
                                        "steps": STILL_STEPS, "seed": secrets.randbelow(2**31)})
    pid = str(uuid.uuid4())
    await client.submit_prompt(applied.prompt, prompt_id=pid, client_id=uuid.uuid4().hex)
    outputs = None
    for _ in range(MAX_POLLS):
        hist = await client.history(pid)
        if hist:
            status = (hist.get("status") or {}).get("status_str")
            if status == "success":
                outputs = hist.get("outputs") or {}
                break
            if status in ("error", "cancelled"):
                raise ComfyStillError("ComfyUI job failed")
        await asyncio.sleep(POLL_SECONDS)
    if outputs is None:
        raise ComfyStillError("ComfyUI job timed out")
    images = [img for node in outputs.values() for img in (node.get("images") or [])]
    if not images:
        raise ComfyStillError("ComfyUI returned no image")
    img = images[0]
    url = client.view_url(img["filename"], img.get("subfolder", ""), img.get("type", "output"))
    data = await asyncio.to_thread(lambda: urllib.request.urlopen(url, timeout=60).read())
    out_path.write_bytes(data)
    try:
        await client.free(unload_models=True, free_memory=True)
    except Exception:  # noqa: BLE001 - best effort
        pass


def make_still_renderer(model_id: str) -> Callable[[str, tuple[int, int], Path], None]:
    def render(prompt: str, size: tuple[int, int], out_path: Path) -> None:
        task = f"director-still-{uuid.uuid4().hex[:8]}"
        _mutex("acquire", task)
        try:
            asyncio.run(_generate(model_id, prompt, size, Path(out_path)))
        finally:
            _mutex("release", task)

    return render
