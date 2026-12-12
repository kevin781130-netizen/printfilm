import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest

from app.services.pack_sync import sync
from app.services.gpu_lease import GpuLeaseManager, finish_inference


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "models"
    root.mkdir()
    catalog = tmp_path / "packs.json"
    spec = dict(manifest=dict(schema_version=1, id="demo", name="demo", version="1", family="demo",
                              architecture="localai.diffusers", capabilities=["image"],
                              components=[dict(id="weights", kind="weights", path="data/model.bin")]),
                files=dict(weights=dict(url="https://models.example/a", bytes=3,
                                        sha256=hashlib.sha256(b"abc").hexdigest())))
    catalog.write_text(json.dumps([spec]))
    return SimpleNamespace(model_pack_roots=[root], model_sync_hosts=["models.example"], model_sync_catalog=catalog)


def test_retry_register_and_keep_existing(source, monkeypatch):
    calls = []
    def fetch(req):
        calls.append(req)
        if len(calls) == 1:
            raise httpx.ReadTimeout("interrupted")
        return httpx.Response(200, content=b"abc")
    monkeypatch.setattr("app.services.pack_sync.time.sleep", lambda _: None)
    run = lambda: sync(source, transport=httpx.MockTransport(fetch))["packs"][0]
    assert run() == {"state": "DISCOVERED", "id": "demo", "installed": True}
    assert run()["installed"] is False
    target = source.model_pack_roots[0] / "demo/data/model.bin"
    target.write_bytes(b"xyz")
    assert run()["state"] == "FAILED"
    assert target.read_bytes() == b"xyz" and len(calls) == 2


@pytest.mark.parametrize("body", [b"bad", b"abcd", b"", None])
def test_failed_install_hidden(source, body):
    def fetch(req):
        assert req.url.host == "models.example"
        if body is None:
            return httpx.Response(302, headers={"Location": "https://another.example/file"})
        return httpx.Response(200, content=body)
    assert sync(source, transport=httpx.MockTransport(fetch))["state"] == "INCOMPLETE"
    assert not any(p.is_dir() for p in source.model_pack_roots[0].iterdir())


@pytest.mark.parametrize("path", ["../bad", "/tmp/bad", "C:/bad", "data/con.bin", "data\\bad"])
def test_bad_destinations(source, path):
    specs = json.loads(source.model_sync_catalog.read_text())
    specs[0]["manifest"]["components"][0]["path"] = path
    source.model_sync_catalog.write_text(json.dumps(specs))
    assert sync(source, transport=httpx.MockTransport(lambda req: pytest.fail("unexpected download")))["state"] == "INCOMPLETE"


@pytest.mark.asyncio
@pytest.mark.parametrize("unload,fail", [(False, False), (True, False), (True, True)])
async def test_finish(tmp_path, unload, fail):
    manager = GpuLeaseManager(state_file=tmp_path / "lease.json")
    calls = []
    async def start(engine, model):
        calls.append("load")
    async def stop(engine, model):
        calls.append("unload")
        if fail:
            raise RuntimeError("controller offline")
    manager.register_engine_hooks("localai-image", on_load=start, on_release=stop)
    lease = await manager.acquire_lease(task_id="task", operation_id="op", engine="localai-image",
                                        capability="image", model_id="image")
    done = await finish_inference(manager, lease.lease_id, unload=unload)
    assert done.status == "released"
    assert calls == (["load", "unload"] if unload else ["load"])
    assert (manager.residency("gpu:0").status == "UNLOADED") == (unload and not fail)
    if fail:
        assert manager.residency("gpu:0").status == "UNKNOWN"
        assert not manager.residency("gpu:0").verified
    lease2 = await manager.acquire_lease(task_id="next", operation_id="op2", engine="localai-image",
                                         capability="image", model_id="image")
    assert calls.count("load") == (2 if unload else 1)
    await manager.release_lease(lease2.lease_id)


@pytest.mark.asyncio
async def test_admin_sync_http_contract(source, monkeypatch):
    from fastapi import FastAPI
    from app.api.admin import router, engines

    app = FastAPI()
    app.include_router(router, prefix="/api")
    endpoint = "/api/admin/engines/model-packs/sync"
    source.model_sync_catalog.write_text("[]")
    monkeypatch.setattr("app.config.get_settings", lambda: source)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(endpoint)).status_code == 401
        app.dependency_overrides[engines.get_current_admin] = lambda: object()
        response = await client.post(endpoint)
        assert response.status_code == 200
        assert response.json() == {"state": "DONE", "packs": []}
        source.model_sync_catalog = None
        assert (await client.post(endpoint)).json() == {"state": "DISABLED"}


def test_h3_sync_discovery_binding_and_integrity(source):
    from app.services.auto_image import pack_digest, bound_pack
    from app.services.media_models.registry import create_strategy_for_pack
    from app.services.model_pack_discovery import scan_model_pack_roots

    specs = json.loads(source.model_sync_catalog.read_text())
    manifest = specs[0]["manifest"]
    manifest.update(id="minimax-h3-image", architecture="minimax-h3.image")
    source.model_sync_catalog.write_text(json.dumps(specs))
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"abc"))
    assert sync(source, transport=transport)["packs"][0]["state"] == "DISCOVERED"
    packs = scan_model_pack_roots(source.model_pack_roots)["packs"]
    assert packs[0]["adapter_id"] == "comfyui.image.v1"
    assert create_strategy_for_pack(manifest, capability="image").describe()["engine"] == "comfyui"
    binding = dict(pack_id=manifest["id"], pack_sha256=pack_digest(packs[0]))
    assert bound_pack(packs, binding)
    (source.model_pack_roots[0] / manifest["id"] / "data/model.bin").write_bytes(b"xyz")
    assert not bound_pack(scan_model_pack_roots(source.model_pack_roots)["packs"], binding)


@pytest.mark.parametrize("response_mode", ["range", "restart", "corrupt_prefix", "reject"])
def test_partial_survives_sync_and_resumes_with_full_hash(source, monkeypatch, response_mode):
    from app.services.model_pack_discovery import scan_model_pack_roots
    monkeypatch.setattr("app.services.pack_sync.time.sleep", lambda _: None)
    requests = []

    def fetch(request):
        requests.append(request.headers.get("Range"))
        if len(requests) == 1:
            return httpx.Response(200, content=b"x" if response_mode == "corrupt_prefix" else b"a")
        if len(requests) <= 3:
            raise httpx.ReadTimeout("offline")
        if len(requests) == 4:
            if response_mode == "reject":
                return httpx.Response(416)
            if response_mode != "restart":
                return httpx.Response(206, headers={"Content-Range": "bytes 1-2/3"}, content=b"bc")
        return httpx.Response(200, content=b"abc")

    transport = httpx.MockTransport(fetch)
    root = source.model_pack_roots[0]
    assert sync(source, transport=transport)["state"] == "INCOMPLETE"
    assert not scan_model_pack_roots([root])["packs"]
    assert sync(source, transport=transport)["state"] == "DONE"
    assert requests[:4] == [None, "bytes=1-", "bytes=1-", "bytes=1-"]
    assert len(requests) == (5 if response_mode in ("corrupt_prefix", "reject") else 4)
    assert (root / "demo/data/model.bin").read_bytes() == b"abc"
    assert not list(root.glob("*.part"))


def test_wrong_range_is_not_appended(source, monkeypatch):
    monkeypatch.setattr("app.services.pack_sync.time.sleep", lambda _: None)

    def fetch(request):
        if "Range" not in request.headers:
            return httpx.Response(200, content=b"a")
        return httpx.Response(206, headers={"Content-Range": "bytes 0-1/3"}, content=b"bc")

    assert sync(source, transport=httpx.MockTransport(fetch))["packs"][0]["code"] == "INVALID_RANGE"
    root = source.model_pack_roots[0]
    assert next(root.glob("*.part")).read_bytes() == b"a"
    assert not (root / "demo").exists()


@pytest.mark.asyncio
async def test_synced_pack_recommendation_http_and_dispatch_recheck(source, monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi import FastAPI
    from app.printfilm_studio import model_library_routes as routes
    from app.services import auto_image, logical_model_router as router, model_pack_discovery as discovery
    from app.services.comfyui import workflow_registry, model_evidence

    specs = json.loads(source.model_sync_catalog.read_text())
    specs[0]["manifest"].update(id="minimax-h3-image", architecture="minimax-h3.image")
    source.model_sync_catalog.write_text(json.dumps(specs))
    assert sync(source, transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"abc")))["state"] == "DONE"
    pack, = discovery.scan_model_pack_roots(source.model_pack_roots)["packs"]
    channel, upstream = "local-comfyui-image", "minimax-h3-image"
    logical = f"{channel}:{upstream}"
    origin = "http://127.0.0.1:8188"
    binding = dict(pack_id=upstream, pack_sha256=auto_image.pack_digest(pack), model_id=logical,
                   workload=["t2i", "2K", "2:3", "1"], workflow="verified@1", origin=origin,
                   context={"runtime_identity": "gpu@1"}, budget_mib=4096, required_mib=2048)
    source.auto_image_bindings = [binding]
    monkeypatch.setattr("app.config.get_settings", lambda: source)
    monkeypatch.setattr(discovery, "get_settings", lambda: source)
    route = SimpleNamespace(protocol="comfyui", base_url=origin)
    monkeypatch.setattr(router, "configured_recommendation_routes", lambda cap: {(logical, channel, upstream): route})
    monkeypatch.setattr(router, "resolve_logical_model_candidates", lambda *args: [route])
    template = SimpleNamespace(key="verified@1")
    registry = SimpleNamespace(select=lambda *args, **kw: template)
    monkeypatch.setattr(workflow_registry, "get_workflow_registry", lambda: registry)
    monkeypatch.setattr(workflow_registry, "compatibility", lambda *args: {"status": "COMPATIBLE"})
    ctx = SimpleNamespace(runtime_identity="gpu@1", as_row_values=lambda: binding["context"])
    monkeypatch.setattr(model_evidence, "current_context", AsyncMock(return_value=ctx))
    device = {"type": "cuda", "vram_free": 4 * 1024**3}
    client = SimpleNamespace(origin=origin, object_info=AsyncMock(return_value={}),
                             system_stats=AsyncMock(return_value={"devices": [device]}))
    monkeypatch.setattr("app.services.comfyui.client.ComfyUIClient", lambda url: client)
    evidence = AsyncMock(return_value={"state": "INFERENCE_VERIFIED"})
    monkeypatch.setattr("app.services.model_state.subject_state", evidence)
    monkeypatch.setattr(routes, "ensure_enabled", lambda: None)
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.dependency_overrides[routes.get_current_user] = lambda: object()
    app.dependency_overrides[routes.get_db] = lambda: None
    url = "/api/printfilm-studio/model-library/recommend-image?resolution=2K&ratio=2%3A3&count=1&reference=false"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        response = await http.get(url)
        assert response.status_code == 200, response.text
        choice = response.json()
        assert choice["model_id"] == logical
        params = dict(model_id=logical, auto_binding=choice["binding"], resolution="2K", ratio="2:3", pack="1")
        await auto_image.recheck(None, "t2i", params, 0)
        assert params["workflow_id"] == template.key
        device["vram_free"] = 1024
        with pytest.raises(ValueError):
            await auto_image.recheck(None, "t2i", params, 0)
        device["vram_free"] = 4 * 1024**3
        evidence.return_value = {"state": "DISCOVERED"}
        assert (await http.get(url)).status_code == 422


def test_completed_component_reused_after_other_download_interrupts(source, monkeypatch):
    monkeypatch.setattr("app.services.pack_sync.time.sleep", lambda _: None)
    specs = json.loads(source.model_sync_catalog.read_text())
    specs[0]["manifest"]["components"].append(dict(id="second", kind="weights", path="data/second.bin"))
    specs[0]["files"]["second"] = dict(specs[0]["files"]["weights"], url="https://models.example/b")
    source.model_sync_catalog.write_text(json.dumps(specs))
    calls = []

    def fetch(request):
        calls.append(request.url.path)
        if request.url.path == "/b" and len(calls) <= 4:
            raise httpx.ReadTimeout("offline")
        return httpx.Response(200, content=b"abc")

    transport = httpx.MockTransport(fetch)
    assert sync(source, transport=transport)["state"] == "INCOMPLETE"
    assert sync(source, transport=transport)["state"] == "DONE"
    assert calls.count("/a") == 1
    assert (source.model_pack_roots[0] / "demo/data/second.bin").read_bytes() == b"abc"


def test_pinned_sync_evidence(source):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"abc"))
    for installed in (True, False):
        item, = sync(source, transport=transport, evidence=True)["packs"]
        assert item["installed"] is installed
        assert item["sha256"] == {"weights": hashlib.sha256(b"abc").hexdigest()}
