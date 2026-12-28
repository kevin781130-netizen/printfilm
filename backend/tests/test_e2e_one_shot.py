"""E2E one shot: idea -> 1 shot -> preflight -> REAL route -> caller GpuAuthorization -> dispatch -> wait -> file.
All engine traffic here goes to an in-memory fake ComfyUI; no GPU, no network."""
from __future__ import annotations

import json

import pytest

from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID, LOCAL_VIDEO_CHANNEL_ID

WF = {
    "92": {"class_type": "SaveVideo", "inputs": {"filename_prefix": "MiniMax_H3", "video": ["130", 0]}},
    "127": {"class_type": "UNETLoader", "inputs": {"unet_name": "minimax\\minimax_h3_fl2va_pruned_int8_convrot.safetensors"}},
    "130": {"class_type": "CreateVideo", "inputs": {"fps": 24}},
    "115": {"class_type": "ResolutionSelector", "inputs": {"aspect_ratio": "16:9 (Widescreen)", "megapixels": 0.4}},
    "124": {"class_type": "BasicScheduler", "inputs": {"steps": 20}},
    "129": {"class_type": "RandomNoise", "inputs": {"noise_seed": 1}},
    "133": {"class_type": "PrimitiveFloat", "inputs": {"value": 5}},
    "144": {"class_type": "CR Text", "inputs": {"text": "old"}},
}
MP4 = b"\x00\x00\x00\x18ftypmp42fake-video-bytes"


UNETS = ["minimax_h3_fl2va_pruned_int8_convrot.safetensors", "other.gguf"]
CLASSES = ("SaveVideo", "ResolutionSelector", "BasicScheduler", "RandomNoise", "PrimitiveFloat", "CR Text", "CreateVideo")


def object_info(unets=UNETS, classes=CLASSES, extra=()):
    info = {c: {"input": {"required": {}}} for c in (*classes, *extra)}
    info["UNETLoader"] = {"input": {"required": {"unet_name": [list(unets), {}]}}}
    return info


class FakeComfy:
    def __init__(self, *, finish_after=1, fail=None, info=None):
        self.posts, self.finish_after, self.fail, self.polls = [], finish_after, fail, 0
        self.info = object_info() if info is None else info

    def post_json(self, path, body):
        if self.fail == "post":
            raise TimeoutError("post timed out")
        self.posts.append((path, body))
        return {"prompt_id": "pid-1"}

    def get_json(self, path):
        if path == "/object_info":
            return self.info
        assert path == "/history/pid-1"
        self.polls += 1
        if self.polls < self.finish_after:
            return {}
        status = {"status_str": "error", "completed": False} if self.fail == "exec" else {"status_str": "success", "completed": True}
        return {"pid-1": {"status": status, "outputs": {"92": {"images": [
            {"filename": "e2e_00001.mp4", "subfolder": "video", "type": "output"}]}}}}

    def get_bytes(self, path):
        assert path.startswith("/view?") and "filename=e2e_00001.mp4" in path
        return MP4


def _m(name):
    import importlib
    return importlib.import_module(f"app.services.{name}")


@pytest.fixture(autouse=True)
def _clean_real_routes():
    _m("fl2va_real_route").clear()
    yield
    _m("fl2va_real_route").clear()


@pytest.fixture
def wf_path(tmp_path):
    p = tmp_path / "h3_basic_t2v.json"
    p.write_text(json.dumps(WF), encoding="utf-8")
    return p


def _adapter(fake, wf_path):
    return _m("comfyui_h3_video").ComfyUiH3VideoAdapter(fake, workflow_path=wf_path, poll_interval=0)


# ------------------------------------------------------------------ REAL route registration (fail-closed)
def test_register_one_real_route_and_reject_malformed(wf_path):
    rr = _m("fl2va_real_route")
    ad = _adapter(FakeComfy(), wf_path)
    ok = dict(route_id="real-5090", engine="minimax-h3-fl2va-comfyui", manifest_id="m-e2e", est_cost=1.0, adapter=ad)
    rr.register(rr.RealRoute(**ok))
    assert [r.route_id for r in rr.registered()] == ["real-5090"]
    for bad in ({"engine": "mystery"}, {"est_cost": float("nan")}, {"est_cost": True}, {"route_id": " "}, {"adapter": object()},
                {"manifest_id": ""}):
        with pytest.raises(rr.RealRouteError):
            rr.register(rr.RealRoute(**{**ok, "route_id": "x", **bad}))
    with pytest.raises(rr.RealRouteError):
        rr.register(rr.RealRoute(**ok))                     # duplicate route_id
    with pytest.raises(rr.RealRouteError):
        rr.register({**ok, "route_id": "dict"})             # only RealRoute instances


# ------------------------------------------------------------------ dispatch over the REAL route
def _reg():
    from app.services.fl2va_manifest import Fl2vaManifestRegistry
    r = Fl2vaManifestRegistry()
    r.register({"manifest_id": "m-e2e", "lora_refs": []})
    return r


def _route(wf_path, fake, **over):
    rr = _m("fl2va_real_route")
    kw = dict(route_id="real-5090", engine="minimax-h3-fl2va-comfyui", manifest_id="m-e2e", est_cost=1.0,
              adapter=_adapter(fake, wf_path))
    kw.update(over)
    rr.register(rr.RealRoute(**kw))


SHOT = {"prompt": "a courier in rain", "duration": 2, "resolution": "480p", "aspect_ratio": "16:9", "model_id": "h3-t2v-basic"}


async def test_public_dispatch_uses_the_registered_real_route(tmp_path, wf_path):
    fake = FakeComfy()
    _route(wf_path, fake)
    log = tmp_path / "route.log"
    log.write_text("x", encoding="utf-8")
    d = _m("fl2va_dispatch")
    out = await d.dispatch_fl2va({"manifest_id": "m-e2e", "lora_refs": [], "route_log": str(log)}, shot=SHOT, registry=_reg(),
                                 authorization=d.GpuAuthorization(granted_by="test"))
    assert out["data_source"] == "REAL" and out["channel_id"] == LOCAL_COMFYUI_VIDEO_CHANNEL_ID and out["route_id"] == "real-5090"
    assert out["task_id"] == "comfyui:pid-1" and out["delivered"] is False
    body = fake.posts[0][1]["prompt"]
    assert body["144"]["inputs"]["text"] == SHOT["prompt"] and body["133"]["inputs"]["value"] == 2
    assert body["92"]["inputs"]["filename_prefix"].startswith("e2e_one_shot")


@pytest.mark.parametrize("over", [{"manifest_id": "other"}, {"available": False}])
async def test_real_route_not_serving_this_job_is_refused(tmp_path, wf_path, over):
    fake = FakeComfy()
    _route(wf_path, fake, **over)
    log = tmp_path / "route.log"
    log.write_text("x", encoding="utf-8")
    d = _m("fl2va_dispatch")
    with pytest.raises(d.Fl2vaDispatchError) as e:
        await d.dispatch_fl2va({"manifest_id": "m-e2e", "lora_refs": [], "route_log": str(log)}, shot=SHOT, registry=_reg(),
                               authorization=d.GpuAuthorization(granted_by="test"))
    assert e.value.cause == "NO_ELIGIBLE_ROUTE" and fake.posts == []


async def test_real_route_without_authorization_never_posts(tmp_path, wf_path):
    fake = FakeComfy()
    _route(wf_path, fake)
    log = tmp_path / "route.log"
    log.write_text("x", encoding="utf-8")
    d = _m("fl2va_dispatch")
    with pytest.raises(d.Fl2vaDispatchError) as e:
        await d.dispatch_fl2va({"manifest_id": "m-e2e", "lora_refs": [], "route_log": str(log)}, shot=SHOT, registry=_reg(),
                               authorization=None)
    assert e.value.cause == "GPU_NOT_ENABLED" and fake.posts == []


async def test_model_not_served_by_adapter_is_channel_mismatch(tmp_path, wf_path):
    fake = FakeComfy()
    _route(wf_path, fake)
    log = tmp_path / "route.log"
    log.write_text("x", encoding="utf-8")
    d = _m("fl2va_dispatch")
    with pytest.raises(d.Fl2vaDispatchError) as e:
        await d.dispatch_fl2va({"manifest_id": "m-e2e", "lora_refs": [], "route_log": str(log)}, shot={**SHOT, "model_id": "x"},
                               registry=_reg(), authorization=d.GpuAuthorization(granted_by="test"))
    assert e.value.cause == "CHANNEL_MISMATCH" and fake.posts == []


async def test_no_real_route_keeps_public_entry_refusing():
    d = _m("fl2va_dispatch")
    assert _m("fl2va_real_route").registered() == ()
    assert d.ENGINE_CHANNELS["minimax-h3-fl2va"] == LOCAL_VIDEO_CHANNEL_ID


# ------------------------------------------------------------------ full CLI flow against the fake engine
async def test_run_one_shot_end_to_end_with_fake_engine(tmp_path, wf_path):
    fake = FakeComfy(finish_after=3)
    out = await _m("e2e_one_shot").run_one_shot("雨夜巷口，外送員轉身", out_dir=tmp_path / "e2e", authorize_gpu=True,
                                               adapter=_adapter(fake, wf_path), wait_timeout=5)
    assert out["status"] == "OK" and out["dispatch"]["data_source"] == "REAL"
    video = tmp_path / "e2e" / out["video"].split("\\")[-1].split("/")[-1]
    assert video.read_bytes() == MP4 and fake.polls == 3
    assert (tmp_path / "e2e" / "route.log").is_file() and json.loads((tmp_path / "e2e" / "shot.json").read_text("utf-8"))["prompt"]
    assert _m("fl2va_real_route").registered() == ()           # CLI unregisters after the run


async def test_run_without_authorize_flag_refuses_and_never_posts(tmp_path, wf_path):
    fake = FakeComfy()
    out = await _m("e2e_one_shot").run_one_shot("idea", out_dir=tmp_path / "e2e", authorize_gpu=False,
                                               adapter=_adapter(fake, wf_path), wait_timeout=5)
    assert out["status"] == "REFUSED" and out["cause"] == "GPU_NOT_ENABLED" and fake.posts == []


@pytest.mark.parametrize("fail, status", [("exec", "ENGINE_FAILED"), ("never", "WAIT_TIMEOUT"), ("post", "REFUSED")])
async def test_engine_failures_are_reported_not_success(tmp_path, wf_path, fail, status):
    fake = FakeComfy(finish_after=10 ** 9 if fail == "never" else 1, fail=None if fail == "never" else fail)
    out = await _m("e2e_one_shot").run_one_shot("idea", out_dir=tmp_path / "e2e", authorize_gpu=True,
                                               adapter=_adapter(fake, wf_path), wait_timeout=0.05)
    assert out["status"] == status and "video" not in out


def test_idea_to_shot_is_a_valid_single_shot():
    shot = _m("e2e_one_shot").idea_to_shot("  一句構想  ")
    assert shot["prompt"] == "一句構想" and 0 < shot["duration"] <= 15 and shot["model_id"] == "h3-t2v-basic"
    with pytest.raises(ValueError):
        _m("e2e_one_shot").idea_to_shot("   ")
