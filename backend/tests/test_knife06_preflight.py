from pathlib import Path
import runpy

assess = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts" / "knife06_preflight.py"))["assess"]


def test_paused_or_mock_health_is_not_generation_readiness():
    controller = {"ok": True, "service": "filmprint-engine-controller", "configured_engines": ["image"],
                  "gpu": {"available": True, "name": "NVIDIA GeForce RTX 5090"}}
    runtime = dict(enabled=True, healthy=True, scheduler="running", watchdog="running", poller="running")
    api = dict(ok=True, ark_mock=False, local_media_mock=False, task_runtime=runtime)
    assert all(assess(api, controller).values())
    assert not assess({**api, "ark_mock": True}, controller)["real_provider_mode"]
    assert not assess({**api, "local_media_mock": True}, controller)["real_provider_mode"]
    for key in ("scheduler", "watchdog", "poller"):
        assert not assess({**api, "task_runtime": {**runtime, key: "disabled"}}, controller)["task_runtime"]
    assert not assess(api, {})["rtx_5090"]
    assert not assess({}, controller)["api"]
