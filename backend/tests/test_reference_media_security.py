"""生成参考图：不得留在公开 static；外部 Provider 只拿短效、用途限定的签名网址。"""
import os
import time

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient
from fastapi import FastAPI

from app.api import media_ref
from app.services import private_media, storage, studio_tools

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64


@pytest.fixture
def env(tmp_path, monkeypatch):
    static = tmp_path / "static"
    (static / "generated" / "p0" / "tools" / "u3").mkdir(parents=True)
    private = tmp_path / "private"
    monkeypatch.setattr(private_media, "PRIVATE_ROOT", private)
    monkeypatch.setattr(storage, "STATIC_ROOT", static)
    monkeypatch.setattr(private_media, "_uses", {})
    app = FastAPI()
    app.include_router(media_ref.router, prefix="/api")
    app.mount("/static", private_media.GuardedStaticFiles(directory=str(static)))
    return TestClient(app), static


def test_save_upload_goes_to_private_dir_not_static(env):
    client, static = env
    path = studio_tools.save_upload(3, PNG, "r.png")
    assert path.resolve().is_relative_to(private_media.PRIVATE_ROOT.resolve())
    assert not list((static / "generated").rglob("*.png"))
    assert client.get(f"/static/generated/p0/tools/u3/{path.name}").status_code == 404


def test_publish_public_never_publishes_private_input(env, monkeypatch):
    path = studio_tools.save_upload(3, PNG, "r.png")
    monkeypatch.setattr("app.services.oss.oss_enabled", lambda: True)
    monkeypatch.setattr(storage, "publish_local", lambda *a, **k: pytest.fail("must not publish"))
    url = studio_tools.publish_public(path)
    assert "/api/ref/" in url and "/static/" not in url and path.name not in url


def test_signed_url_serves_then_denies_edge_cases(env):
    client, _ = env
    path = studio_tools.save_upload(3, PNG, "r.png")
    token = private_media.sign_ref(path)
    assert client.get(f"/api/ref/{token}").content == PNG
    assert client.get("/api/ref/" + token[:-1] + ("0" if token[-1] != "0" else "1")).status_code == 404   # 竄改
    body, sig = token.rsplit(".", 1)
    assert client.get(f"/api/ref/{body}x.{sig}").status_code == 404                                         # 竄改负载
    assert client.get("/api/ref/garbage").status_code == 404
    assert client.get("/api/ref/").status_code in (404, 405)


def test_expired_token_is_rejected(env):
    client, _ = env
    path = studio_tools.save_upload(3, PNG, "r.png")
    old = private_media.sign_ref(path, now=time.time() - private_media.REF_TTL_SEC - 5)
    assert client.get(f"/api/ref/{old}").status_code == 404


def test_reuse_is_capped(env):
    client, _ = env
    path = studio_tools.save_upload(3, PNG, "r.png")
    token = private_media.sign_ref(path)
    codes = [client.get(f"/api/ref/{token}").status_code for _ in range(private_media.REF_MAX_USES + 2)]
    assert codes[:private_media.REF_MAX_USES] == [200] * private_media.REF_MAX_USES and codes[-1] == 404


def test_token_is_bound_to_one_file_and_cannot_be_redirected(env):
    client, _ = env
    a = studio_tools.save_upload(3, PNG, "a.png")
    secret = private_media.PRIVATE_ROOT / "p7"
    secret.mkdir(parents=True)
    (secret / ("studio_" + "a" * 32 + ".png")).write_bytes(b"other-private")
    import base64, json, hmac, hashlib
    forged_body = base64.urlsafe_b64encode(json.dumps({"p": "p7/studio_" + "a" * 32 + ".png", "e": int(time.time()) + 60, "n": "x", "u": "ref"}).encode()).decode().rstrip("=")
    # 沿用合法签名换负载 → 失败；用自造签名 → 失败
    assert client.get(f"/api/ref/{forged_body}.{private_media.sign_ref(a).rsplit('.',1)[1]}").status_code == 404
    assert client.get(f"/api/ref/{forged_body}.{'0'*64}").status_code == 404
    # 即便签名合法，也只允许 tools/ 前缀（studio 私有素材不能经此入口取出）
    key = private_media._ref_key()
    sig = hmac.new(key, forged_body.encode(), hashlib.sha256).hexdigest()
    assert private_media.verify_ref(f"{forged_body}.{sig}") is None
    assert client.get(f"/api/ref/{forged_body}.{sig}").status_code == 404


def test_cookie_token_cannot_be_used_as_ref_token(env):
    client, _ = env
    assert client.get("/api/ref/" + private_media.issue_cookie_value(3)).status_code == 404


def test_sweep_removes_only_expired_inputs(env):
    old = studio_tools.save_upload(3, PNG, "old.png")
    fresh = studio_tools.save_upload(3, PNG, "fresh.png")
    os.utime(old, (time.time() - 90000, time.time() - 90000))
    assert private_media.sweep_tools_inputs() == 1
    assert not old.exists() and fresh.exists()


def test_legacy_public_inputs_are_migrated(env):
    _, static = env
    legacy = static / "generated" / "p0" / "tools" / "u3"
    (legacy / "0123456789ab.png").write_bytes(PNG)
    (legacy / "collage_ab12cd34.jpg").write_bytes(PNG)    # 工具输出：保持公开
    assert private_media.migrate_legacy(static / "generated") == 1
    assert not (legacy / "0123456789ab.png").exists() and (legacy / "collage_ab12cd34.jpg").exists()
    assert (private_media.PRIVATE_ROOT / "tools" / "u3" / "0123456789ab.png").exists()


def test_local_resolvers_read_signed_and_internal_urls_without_http(env):
    path = studio_tools.save_upload(3, PNG, "r.png")
    url = "http://127.0.0.1:8000/api/ref/" + private_media.sign_ref(path)
    assert storage.local_path_from_url(url) == path
    from app.services.comfyui.provider import _platform_static_path
    assert _platform_static_path(url) == path
    # 末位必須真的改變：簽名本來就以 0 結尾時，固定換成 0 等於沒有竄改
    tampered = url[:-1] + ("1" if url[-1] == "0" else "0")
    assert storage.local_path_from_url(tampered) is None
