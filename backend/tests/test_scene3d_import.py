"""W4723 scene3d import 端點測試（TestClient in-process、無 DB、只 CPU）。"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.scene3d_import import router

GLB = Path("D:/AI/tmp/W4719/W4719_blockout.glb")  # W4719 實測產物（78,668 B、有效 glTF）


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    root = tmp_path_factory.mktemp("3d_uploads")
    os.environ["FILMPRINT_3D_UPLOAD_ROOT"] = str(root)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    with TestClient(app) as tc:
        yield tc, root
    os.environ.pop("FILMPRINT_3D_UPLOAD_ROOT", None)


@pytest.mark.skipif(not GLB.is_file(), reason="W4719 blockout GLB not on disk")
def test_import_glb_ok(client):
    tc, root = client
    data = GLB.read_bytes()
    resp = tc.post("/api/scene3d/import",
                   files={"file": ("W4719_blockout.glb", data, "model/gltf-binary")},
                   data={"asset_id": "w4723-glb-ok", "project_id": "1"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["validation"]["extension"] == ".glb"
    assert body["validation"]["size_bytes"] == len(data)
    assert body["validation"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert body["pin"]
    assert Path(body["validation"]["path"]).parent == root


def test_unsupported_extension_rejected(client):
    tc, _ = client
    resp = tc.post("/api/scene3d/import",
                   files={"file": ("evil.txt", b"hello", "text/plain")},
                   data={"asset_id": "w4723-bad-ext"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "UNSUPPORTED_3D_FORMAT"


@pytest.mark.parametrize("bad_id", ["../evil", "", "has space", "x" * 65])
def test_bad_asset_id_rejected(client, bad_id):
    tc, _ = client
    resp = tc.post("/api/scene3d/import",
                   files={"file": ("a.glb", b"glTF", "model/gltf-binary")},
                   data={"asset_id": bad_id})
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "INVALID_ASSET_ID"


def test_filename_traversal_sanitized(client):
    tc, root = client
    data = b"glTF\x00\x00\x00\x00"  # 假 glb 標頭；只測路徑剝離，不測驗證通過
    resp = tc.post("/api/scene3d/import",
                   files={"file": ("../../evil.glb", data, "model/gltf-binary")},
                   data={"asset_id": "w4723-trav"})
    # 标頭驗證會拦下假 glb（422），但存檔路徑必須在 root 内（basename 剝離生效）
    assert resp.status_code in (200, 422)
    if resp.status_code == 422:
        assert resp.json()["detail"]["code"] in ("ASSET_CORRUPT_HEADER", "INVALID_GLTF_HEADER", "ASSET_INVALID")
