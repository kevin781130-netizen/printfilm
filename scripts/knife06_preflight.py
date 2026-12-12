"""Read-only checks for local generation UAT. No work is submitted."""
import json
from pathlib import Path
import subprocess
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def health(port, path):
    try:
        client = build_opener(ProxyHandler({}), NoRedirect())
        with client.open(f"http://127.0.0.1:{port}/{path}", timeout=5) as response:
            data = json.loads(response.read(1024 * 1024))
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def assess(api, controller):
    runtime = api.get("task_runtime") or {}
    gpu = controller.get("gpu") or {}
    return {
        "api": api.get("ok") is True,
        "real_provider_mode": api.get("ark_mock") is False and api.get("local_media_mock") is False,
        "task_runtime": runtime.get("enabled") is True and runtime.get("healthy") is True
            and all(runtime.get(k) == "running" for k in ("scheduler", "poller", "watchdog")),
        "controller": controller.get("ok") is True and controller.get("service") == "filmprint-engine-controller",
        "engines_configured": bool(controller.get("configured_engines")),
        "rtx_5090": gpu.get("available") is True and "RTX 5090" in str(gpu.get("name", "")).upper(),
    }


def main():
    api = health(8000, "api/health")
    controller = health(9100, "health")
    checks = assess(api, controller)
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        head = None
    report = dict(checkout=head, checks=checks, local_launcher_present=(ROOT / "scripts/start_local_uat.py").is_file() or (
        ROOT / ".work/real-machine/engines/start_engine_uat_comfy.sh").is_file(),
        memory_used_mib=(controller.get("gpu") or {}).get("memory_used_mib"),
        memory_total_mib=(controller.get("gpu") or {}).get("memory_total_mib"),
        preflight="READY" if head and all(checks.values()) else "BLOCKED",
        inference="NOT_RUN")
    print(json.dumps(report, indent=2))
    return 0 if report["preflight"] == "READY" else 1


if __name__ == "__main__":
    raise SystemExit(main())
