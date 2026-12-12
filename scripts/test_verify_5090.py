import unittest
from unittest.mock import patch

import verify_5090 as runner


class Fake:
    def __init__(self, mode):
        self.mode = mode
        self.loaded = False
        self.calls = []

    def __call__(self, route, body=None):
        action = route.split("?")[0].split("/")[-1]
        self.calls.append(action)
        if action == "overview":
            status = dict(ok=True, device_id="gpu:0", pid=None, state="UNLOADED",
                          vram_used_mib=1900 if self.mode == "leak" and "unload" in self.calls else 1000)
            if self.loaded:
                changed = self.mode == "changed" and "42" in self.calls
                status.update(state="LOADED", pid=9 if changed else 8, model_id="v",
                              engine="local", vram_used_mib=1000 if self.mode == "lazy" else 15000)
            return dict(controller=dict(endpoint=runner.LOCAL + ":9100", authorized=True,
                                        reachable=True, status=status),
                        gpu_lease=dict(active={"gpu:0": {}} if self.mode == "busy" else {}, residency={}),
                        profiles=[dict(id=k, active_for=[k], capability=k, runtime={},
                                       compatibility=dict(compatible=True), engine_slot="local",
                                       config_state="CONFIGURED") for k in ("image", "video")])
        if action == "sync":
            return dict(state="DONE", packs=[dict(id="p", state="DISCOVERED", installed=False)])
        if action == "validate":
            return dict(ok=True)
        if action == "load":
            self.loaded = True
            return dict(state="LOADED", ok=True, items=[dict(id="lease", status="PASS")])
        if action == "test-inference":
            return dict(task_id=42, model_id="local:v")
        if action == "42" and self.mode == "lazy" and self.calls.count("42") % 2:
            return dict(task_id=42, model_id="local:v", status="running")
        if action == "42":
            return dict(task_id=42, model_id="local:v", status="succeeded",
                        urls=[] if self.mode == "empty" else ["video.mp4"])
        if action == "unload":
            self.loaded = False
            return dict(ok=True, state="UNLOADED")
        raise AssertionError(route)


class TestSmoke(unittest.TestCase):
    def setUp(self):
        observer = patch.object(runner, "ImageObserver")
        self.observer = observer.start().return_value
        self.addCleanup(observer.stop)
        for name in ("weights", "media"):
            mock = patch.object(runner.uat_evidence, name, return_value={"pack": "p"})
            mock.start()
            self.addCleanup(mock.stop)

    def test_image_not_observed(self):
        self.observer.verify.side_effect = RuntimeError("image_open_unverified")
        api = Fake("cache")
        with self.assertRaisesRegex(RuntimeError, "image_open_unverified"):
            runner.run(api, {})
        self.assertEqual(api.calls.count("unload"), 1)
        self.assertEqual(api.calls.count("test-inference"), 1)

    @patch("verify_5090.time.sleep")
    @patch("verify_5090.health")
    def test_lazy_vram(self, health, sleep):
        health.return_value = dict(service="filmprint-engine-controller", ok=True,
                                   gpu=dict(available=True, memory_used_mib=16000))
        report = {}
        runner.run(Fake("lazy"), report)
        self.assertEqual(report["video"]["sampled_peak_mib"], 16000)
        health.return_value = {}
        with self.assertRaisesRegex(RuntimeError, "no_vram_rise"):
            runner.run(Fake("lazy"), {})

    def test_cache(self):
        report = {}
        runner.run(Fake("cache"), report)
        self.assertEqual(report["result"], "MEDIA_SMOKE_PASS")
        self.assertFalse(report["packs"][0]["installed"])

    @patch("verify_5090.time.sleep")
    def test_blockers(self, sleep):
        for mode, error, cleanup in [
            ("empty", "no_output", True), ("changed", "ownership_changed", False),
            ("busy", "busy", False), ("leak", "vram_not_recovered", True),
        ]:
            with self.subTest(mode=mode):
                api = Fake(mode)
                with self.assertRaisesRegex(RuntimeError, error):
                    runner.run(api, {})
                self.assertEqual("unload" in api.calls, cleanup)
                if mode == "busy":
                    self.assertNotIn("sync", api.calls)

    @patch("verify_5090.time.monotonic", side_effect=[0, 1801])
    def test_timeout(self, clock):
        api = Fake("timeout")
        with self.assertRaisesRegex(RuntimeError, "task_timeout"):
            runner.run(api, {})
        self.assertNotIn("unload", api.calls)
