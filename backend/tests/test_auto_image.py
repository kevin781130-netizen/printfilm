import asyncio

import pytest

from app.services import auto_image as auto


def test_bound_pack_requires_unique_current_digest():
    pack = dict(model=dict(id="p", capabilities=["image"]), adapter_id="a", adapter_status="REGISTERED",
                status="DISCOVERED", components=[dict(status="PRESENT", sha256="a"*64)])
    binding = dict(pack_id="p", pack_sha256=auto.pack_digest(pack))
    assert auto.bound_pack([pack], binding)
    assert not auto.bound_pack([pack, pack], binding)
    assert not auto.bound_pack([], binding)
    pack["components"][0]["sha256"] = "b"*64
    assert not auto.bound_pack([pack], binding)


@pytest.mark.parametrize("devices,expected", [
    ([], 0), ([dict(type="cpu", vram_free=2**30)], 0),
    ([dict(type="cuda", vram_free=2**30)]*2, 0),
    ([dict(type="cuda", vram_free=2**30)], 1024),
    ([dict(type="cuda", vram_free=2**33)], 4000),
])
def test_live_budget(devices, expected):
    assert auto.budget({"devices": devices}, {"budget_mib": 4000}) == expected


@pytest.mark.parametrize("tool,count,params", [
    ("t2v", 0, {}), ("t2i", 1, {}), ("i2i", 2, {}),
    ("t2i", 0, {"lora_selections": [{}]}), ("i2i", 1, {"steps": 5}),
])
def test_no_silent_mode_change(tool, count, params):
    with pytest.raises(ValueError):
        auto.workload(tool, params, count)


def test_manual_bypass_and_pinned_choice(monkeypatch):
    async def choose(*args):
        return dict(model_id="local:x", binding="b", workflow_id="w@1")
    monkeypatch.setattr(auto, "choose", choose)
    manual = {"model_id": "manual"}
    asyncio.run(auto.recheck(None, "t2i", manual, 0))
    assert manual == {"model_id": "manual"}
    args = dict(model_id="local:x", auto_binding="b")
    asyncio.run(auto.recheck(None, "t2i", args, 0))
    assert args["workflow_id"] == "w@1"
    for diff in [dict(auto_binding="new"), dict(model_id="other"), dict(workflow_id="w@2")]:
        with pytest.raises(ValueError):
            asyncio.run(auto.recheck(None, "t2i", {**args, **diff}, 0))


@pytest.mark.asyncio
async def test_admin_image_smoke_requires_selected_pack(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app import config
    from app.services import auto_image, studio_generation
    from app.services.engines import ops

    binding = {"pack_id": "verified"}
    ctx = SimpleNamespace(manifest=SimpleNamespace(capability="image"), engine_slot="local",
                          runtime=SimpleNamespace(served_model_id=lambda m: "image"))
    monkeypatch.setattr(ops, "_profile_or_404", AsyncMock(return_value=object()))
    monkeypatch.setattr(ops, "_context", lambda p: ctx)
    monkeypatch.setattr(ops, "_require_applied", AsyncMock())
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(auto_image_bindings=[binding]))
    choice = dict(model_id="local:image", binding=auto_image.fingerprint(binding), workflow_id="pinned")
    monkeypatch.setattr(auto_image, "choose", AsyncMock(return_value=choice))
    enqueue = AsyncMock(return_value=dict(platform_task_id=42, status="queued"))
    monkeypatch.setattr(studio_generation, "enqueue_generation", enqueue)
    db = AsyncMock()
    with pytest.raises(ops.EngineServiceError):
        await ops.start_test_inference(db, "p", None, expected_pack_id="wrong")
    enqueue.assert_not_awaited()
    result = await ops.start_test_inference(db, "p", None, expected_pack_id="verified")
    assert result["task_id"] == 42
    assert enqueue.await_args.kwargs["tool_id"] == "t2i"
    assert enqueue.await_args.kwargs["params"]["auto_binding"] == choice["binding"]
