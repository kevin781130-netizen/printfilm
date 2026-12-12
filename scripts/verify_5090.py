"""Interactive, loopback-only Windows media smoke test. Never starts workers."""
import getpass
import json
import re
import shutil
import time
from urllib.request import ProxyHandler, Request, build_opener

import uat_evidence
from uat_observer import ImageObserver
from knife06_preflight import ROOT, NoRedirect, assess, health

BASE = "/api/admin/engines"
LOCAL = "http://127.0.0.1"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


class Client:
    def __init__(self):
        self.http = build_opener(ProxyHandler({}), NoRedirect())
        self.token = self("/api/auth/login", {
            "email": input("Local UAT admin email: ").strip(),
            "password": getpass.getpass(),
        })["access_token"]

    def __call__(self, route, body=None):
        headers = {"Content-Type": "application/json"}
        if route != "/api/auth/login":
            headers["Authorization"] = "Bearer " + self.token
        req = Request(LOCAL + ":8000" + route,
                      None if body is None else json.dumps(body).encode(), headers)
        timeout = 14400 if "/sync" in route else 900 if body is not None else 30
        with self.http.open(req, timeout=timeout) as response:
            return json.load(response)


def snapshot(api):
    info = api(BASE + "/overview")
    ctrl = info["controller"]
    require(ctrl["endpoint"].rstrip("/") == LOCAL + ":9100" and ctrl["authorized"]
            and ctrl["reachable"], "controller")
    require(info["gpu_lease"]["active"] == {}, "busy")
    status = ctrl["status"]
    require(status["ok"] and status["device_id"] == "gpu:0", "device")
    return info, status


def memory(status):
    used = status["vram_used_mib"]
    require(type(used) is int and used >= 0, "no_vram_measurement")
    return used


def idle(api):
    info, status = snapshot(api)
    resident = info["gpu_lease"]["residency"].get("gpu:0")
    require(status["state"] == "UNLOADED" and status["pid"] is None
            and (resident is None or resident["status"] == "UNLOADED"), "not_idle")
    return info, memory(status)


def selected(info, kind):
    profile, = [p for p in info["profiles"] if kind in p.get("active_for", [])]
    require(profile["capability"] == kind and profile["compatibility"]["compatible"]
            and profile["config_state"] == "CONFIGURED"
            and re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", profile["id"]), "profile")
    return profile


def run(api, report):
    report["stage"] = "profile"
    initial = idle(api)[0]
    for kind in ("image", "video"):
        profile = selected(initial, kind)
        require(profile["runtime"].get("mode", "managed") == "managed", "external_runtime")
    report["stage"] = "sync"
    sync = api(BASE + "/model-packs/sync?evidence=true", {})
    require(sync["state"] == "DONE" and sync["packs"], "sync_incomplete")
    report["packs"] = [{k: p[k] for k in ("id", "state", "installed")} for p in sync["packs"]]
    require(all(p["state"] == "DISCOVERED" for p in report["packs"]), "adapter_required")
    for kind in ("image", "video"):
        report["stage"] = kind
        report[kind] = {}
        exercise(api, report[kind], kind, sync["packs"])
    report.update(stage="complete", result="MEDIA_SMOKE_PASS")


def exercise(api, report, kind, packs):
    profile = selected(idle(api)[0], kind)
    route = BASE + "/profiles/" + profile["id"]
    report["profile"] = profile["id"]
    report["stage"] = "validate"
    require(api(route + "/validate", {})["ok"] is True, "invalid_files")
    info, baseline = idle(api)
    require(selected(info, kind) == profile, "profile_changed")
    report.update(stage="load", baseline_mib=baseline, cleanup="unconfirmed")
    load = api(route + "/load", {})
    require(any(i["id"] == "lease" and i["status"] == "PASS" for i in load["items"]), "no_lease")
    info, status = snapshot(api)
    slot = profile["engine_slot"]
    require(status["state"] == "LOADED" and status["engine"] == slot
            and status["model_id"] and status["pid"] and not status.get("external"), "ownership")
    uncertain = False
    observer = None
    try:
        require(load["ok"] and load["state"] == "LOADED", "load_failed")
        model = slot + ":" + status["model_id"]
        require(selected(info, kind) == profile, "profile_changed")
        if kind == "image":
            report["stage"] = "observer"
            report["runtime_files"] = {}
            observer = ImageObserver(profile, status["pid"], report["runtime_files"])
        report.update(stage="weights", loaded_mib=memory(status), model=model)
        report["weights"] = uat_evidence.weights(profile, packs, status["pid"])
        report["sampled_peak_mib"] = report["loaded_mib"]
        report["stage"] = "generate"
        uncertain = True
        task = api(route + "/test-inference", {"duration": 2, "expected_pack_id": report["weights"]["pack"]})
        key = task["task_id"]
        require(type(key) is int and key > 0, "task_id")
        report["task_id"] = key
        require(task["model_id"] == model, "wrong_model")
        if observer:
            observer.start()
        deadline = time.monotonic() + 1800
        while time.monotonic() < deadline:
            result = api(BASE + "/test-tasks/" + str(key))
            require(result["task_id"] == key and result["model_id"] == model, "task_identity")
            report["task_status"] = result["status"]
            if result["status"] in ("succeeded", "failed", "cancelled"):
                uncertain = False
                urls = result["urls"]
                require(result["status"] == "succeeded" and isinstance(urls, list)
                        and any(isinstance(u, str) and u.strip() for u in urls), "no_output")
                if observer:
                    report["stage"] = "runtime_files"
                    finished, observer = observer, None
                    finished.close()
                    finished.verify()
                    require(uat_evidence.weights(profile, packs, status["pid"]) == report["weights"],
                            "image_digest_changed")
                report["stage"] = "decode"
                report["media"] = uat_evidence.media(urls[0], kind)
                break
            # Some engines only allocate weights during the first inference.
            ctrl = health(9100, "health")
            gpu = ctrl.get("gpu") or {}
            used = gpu.get("memory_used_mib")
            if (ctrl.get("service") == "filmprint-engine-controller" and ctrl.get("ok") is True
                    and gpu.get("available") is True and type(used) is int):
                report["sampled_peak_mib"] = max(report["sampled_peak_mib"], used)
            time.sleep(5)
        else:
            raise RuntimeError("task_timeout")
        report["stage"] = "unload"
    finally:
        if observer:
            observer.close()
        if uncertain:
            report["cleanup"] = "check_task_before_unload"
        else:
            info, current = snapshot(api)
            if current["state"] != "UNLOADED":
                require(selected(info, kind) == profile and current["state"] == "LOADED"
                        and all(current[k] == status[k] for k in ("engine", "model_id", "pid")),
                        "ownership_changed")
                out = api(route + "/unload", {})
                require(out["ok"] and out["state"] == "UNLOADED", "unload_failed")
            for attempt in range(16):
                report["after_mib"] = idle(api)[1]
                if report["after_mib"] <= baseline + 512:
                    break
                if attempt < 15:
                    time.sleep(2)
            require(report["after_mib"] <= baseline + 512, "vram_not_recovered")
            report["cleanup"] = "verified"
    require(report["sampled_peak_mib"] > baseline, "no_vram_rise")
    report["stage"] = "complete"


def main():
    folder = ROOT / ".work" / "5090"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{time.time_ns()}.json"
    report = dict(stage="preflight", result="BLOCKED")
    try:
        report["checks"] = assess(health(8000, "api/health"), health(9100, "health"))
        require(all(report["checks"].values()), "preflight")
        from importlib.util import find_spec
        require(find_spec("psutil") is not None, "missing_psutil")
        require(shutil.which("ffmpeg") and shutil.which("ffprobe"), "missing_ffmpeg")
        print("Isolated UAT only. May download large packs and submit real image and video jobs.")
        report["stage"] = "login"
        run(Client(), report)
    except (Exception, KeyboardInterrupt) as exc:
        report["error"] = str(exc) if type(exc) is RuntimeError else type(exc).__name__
    data = json.dumps(report, indent=2)
    path.write_text(data, encoding="utf-8")
    print(data, path, sep="\n")
    return int(report["result"] == "BLOCKED")


if __name__ == "__main__":
    raise SystemExit(main())
