"""CLI: idea -> 1 shot -> preflight -> REAL route -> GpuAuthorization (--authorize-gpu) -> dispatch -> wait -> save.

Run real GPU only through scripts/e2e_gpu_run.py (gpu_mutex lock + Job Object tree kill + timeout).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DEFAULT_WF = r"E:\ShuZhidaoyan\app\resources\workflows\h3_basic_t2v.json"
LAUNCHER = r"D:\AI\launchers\start_comfyui_8188.cmd"
# same interpreter/entry as the launcher chain (start_comfyui_5090.cmd); the launcher's netstat probe
# matches our own SYN_SENT to :8188 and exits without starting, so start the same command directly.
COMFY_CMD = [r"E:\Minimax-H3-Image\py312\python.exe", r"E:\Minimax-H3-Image\ComfyUI\main.py",
             "--listen", "127.0.0.1", "--port", "8188", "--disable-auto-launch"]


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _ensure_comfy(url: str, start: bool, wait_s: int) -> str:
    from urllib.parse import urlsplit
    port = urlsplit(url).port or 80
    if _port_open(port):
        return "already-running"
    if not start:
        raise SystemExit(f"ComfyUI {port} not running (pass --start-comfy)")
    launchers = {8188: (COMFY_CMD, r"E:\Minimax-H3-Image\ComfyUI"),
                 8189: (["cmd", "/c", r"D:\AI\launchers\run_comfyui_h3_video.cmd"], None)}   # H3 video edition (W3631)
    if port not in launchers:
        raise SystemExit(f"NO_LAUNCHER: no ComfyUI launcher known for port {port}")
    cmd, cwd = launchers[port]
    subprocess.Popen(cmd, cwd=cwd, stdout=open(Path(ARGS.out) / "comfyui.log", "ab"), stderr=subprocess.STDOUT)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if _port_open(port):
            return "started"
        time.sleep(3)
    raise SystemExit(f"COMFY_START_TIMEOUT: {port} not listening after {wait_s}s")


def main() -> int:
    from app.services.comfyui_h3_video import ComfyUiH3VideoAdapter, UrllibComfyHttp
    from app.services.e2e_one_shot import run_one_shot

    out = Path(ARGS.out)
    out.mkdir(parents=True, exist_ok=True)
    comfy = _ensure_comfy(ARGS.comfy_url, ARGS.start_comfy, ARGS.comfy_start_timeout)
    adapter = ComfyUiH3VideoAdapter(UrllibComfyHttp(ARGS.comfy_url, timeout=120), workflow_path=ARGS.workflow, steps=ARGS.steps)
    t0 = time.monotonic()
    res = asyncio.run(run_one_shot(ARGS.idea, out_dir=out, authorize_gpu=ARGS.authorize_gpu, adapter=adapter,
                                   wait_timeout=ARGS.wait_timeout))
    res.update(comfy=comfy, elapsed_s=round(time.monotonic() - t0, 1))
    (out / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["status"] == "OK" else 2


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("idea")
    ap.add_argument("--out", default=r"D:\AI\tmp\e2e")
    ap.add_argument("--authorize-gpu", action="store_true")
    ap.add_argument("--workflow", default=DEFAULT_WF)
    ap.add_argument("--comfy-url", default="http://127.0.0.1:8189")
    ap.add_argument("--start-comfy", action="store_true")
    ap.add_argument("--comfy-start-timeout", type=int, default=240)
    ap.add_argument("--wait-timeout", type=float, default=900)
    ap.add_argument("--steps", type=int, default=8)
    ARGS = ap.parse_args()
    raise SystemExit(main())
