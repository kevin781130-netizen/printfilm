"""Foreground UAT for checkouts without the operator's private Bash launcher."""
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parents[1]


def commands(config):
    node = shutil.which("node")
    if not node or not config.is_file():
        raise SystemExit("Set FILMPRINT_ENGINE_CONFIG to your controller JSON and install Node.js.")
    yield 9100, "/health", ROOT, [sys.executable, "scripts/local_engine_controller.py", "--config", str(config)]
    yield 8000, "/api/health", ROOT / "backend", [
        sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"]
    for folder, port in (("frontend", 5173), ("admin", 5174)):
        cwd = ROOT / folder
        vite = cwd / "node_modules/vite/bin/vite.js"
        if not vite.is_file():
            raise SystemExit(f"Run npm ci in {folder} first.")
        yield port, "/", cwd, [node, str(vite), "--host", "127.0.0.1", "--port", str(port), "--strictPort"]


def environment():
    env = os.environ.copy()
    # Match the Windows UAT launcher and the H3 ComfyUI cold-start budget.
    if not env.get("FILMPRINT_ENGINE_HOOK_TIMEOUT_SEC", "").strip():
        env["FILMPRINT_ENGINE_HOOK_TIMEOUT_SEC"] = "300"
    env.update(PRINTFILM_STUDIO_ENABLED="true", TASK_RUNTIME_ENABLED="false",
               FILMPRINT_ENGINE_HOOK_URL="http://127.0.0.1:9100",
               FILMPRINT_ENGINE_HOOK_TOKEN=env.get("FILMPRINT_ENGINE_HOOK_TOKEN", "").strip() or secrets.token_hex(32))
    return env


def main():
    services = list(commands(Path(os.getenv("FILMPRINT_ENGINE_CONFIG", "")).resolve()))
    for port, *_ in services:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
    client = build_opener(ProxyHandler({}))
    children = []
    env = environment()
    try:
        for port, path, cwd, args in services:
            children.append(subprocess.Popen(args, cwd=cwd, env=env if port in (8000, 9100) else None))
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if any(p.poll() is not None for p in children):
                    raise SystemExit(f"Service exited during startup on port {port}")
                try:
                    with client.open(f"http://127.0.0.1:{port}{path}", timeout=2):
                        break
                except OSError:
                    time.sleep(0.5)
            else:
                raise SystemExit(f"Service readiness timed out on port {port}")
        print("UAT ready (generation paused). Studio http://127.0.0.1:5173/ Admin http://127.0.0.1:5174/engines",
              flush=True)
        while all(p.poll() is None for p in children):
            time.sleep(1)
        raise SystemExit("UAT service exited unexpectedly")
    except KeyboardInterrupt:
        pass
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


if __name__ == "__main__":
    main()
