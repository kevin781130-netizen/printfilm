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
