"""私有素材不得经公开 /static 绕过授权：匿名、伪造 Cookie、路径变形、HEAD/Range、历史迁移。"""
import time

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from app.services import private_media

NAME = "studio_" + "a" * 32 + ".png"
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64


@pytest.fixture
def env(tmp_path, monkeypatch):
    static = tmp_path / "static"
    (static / "generated" / "p7").mkdir(parents=True)
    (static / "generated" / "p7" / "public.png").write_bytes(PNG)
    private = tmp_path / "private"
    monkeypatch.setattr(private_media, "PRIVATE_ROOT", private)
    (private / "p7").mkdir(parents=True)
    (private / "p7" / NAME).write_bytes(PNG)
    app = Starlette(routes=[Mount("/static", private_media.GuardedStaticFiles(directory=str(static)), name="static")])
    return TestClient(app), static


def test_public_media_still_served(env):
    client, _ = env
    assert client.get("/static/generated/p7/public.png").status_code == 200


@pytest.mark.parametrize("path", [
    f"/static/generated/p7/{NAME}",
    f"/static/generated/p7/{NAME.upper()}",
    f"/static/Generated/p7/{NAME}",
    "/static/generated/p7/studio_%61" + "a" * 31 + ".png",          # 百分号编码
    f"/static/generated/p7/%2e/{NAME}",
    f"/static/generated//p7/{NAME}",
    f"/static/generated/p7/../p7/{NAME}",
    f"/static/generated\\p7\\{NAME}",
    f"/static/generated/p7/{NAME}::$DATA",                            # NTFS 备用数据流
    f"/static/generated/p7/{NAME}/",
])
def test_anonymous_cannot_reach_private_file_by_any_url_shape(env, path):
    client, _ = env
    for method in ("get", "head"):
        response = getattr(client, method)(path)
        assert response.status_code in (401, 404, 400), (method, path, response.status_code)
        assert PNG not in response.content


def test_range_and_head_are_authorized_too(env):
    client, _ = env
    assert client.get(f"/static/generated/p7/{NAME}", headers={"Range": "bytes=0-9"}).status_code == 401
    assert client.head(f"/static/generated/p7/{NAME}").status_code == 401


def test_forged_and_expired_cookies_are_rejected(env):
    client, _ = env
    good = private_media.issue_cookie_value(5)
    assert private_media.verify_cookie_value(good) == 5
    assert private_media.verify_cookie_value(good[:-1] + ("0" if good[-1] != "0" else "1")) is None
    assert private_media.verify_cookie_value(good.replace("5.", "6.", 1)) is None
    assert private_media.verify_cookie_value(private_media.issue_cookie_value(5, now=time.time() - 3600)) is None
    assert private_media.verify_cookie_value("") is None and private_media.verify_cookie_value("a.b.c") is None
    assert client.get(f"/static/generated/p7/{NAME}", cookies={private_media.COOKIE_NAME: "5.9999999999.deadbeef"}).status_code == 401


def test_bad_bearer_is_rejected(env):
    client, _ = env
    assert client.get(f"/static/generated/p7/{NAME}", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401


def test_writes_to_private_paths_are_refused(env):
    client, _ = env
    assert client.put(f"/static/generated/p7/{NAME}", content=b"x").status_code in (404, 405)
    assert client.delete(f"/static/generated/p7/{NAME}").status_code in (404, 405)


def test_legacy_public_copy_is_migrated_out_of_static(env):
    _, static = env
    legacy = static / "generated" / "p9"
    legacy.mkdir()
    name = "studio_" + "b" * 32 + ".mp4"
    (legacy / name).write_bytes(b"legacy")
    (legacy / "shot_1.png").write_bytes(PNG)
    assert private_media.migrate_legacy(static / "generated") == 1
    assert not (legacy / name).exists() and (legacy / "shot_1.png").exists()
    assert (private_media.PRIVATE_ROOT / "p9" / name).read_bytes() == b"legacy"
    assert private_media.migrate_legacy(static / "generated") == 0  # 幂等


def test_resolve_private_rejects_traversal_and_symlinks(env, tmp_path):
    assert private_media.resolve_private(f"/static/generated/p7/{NAME}") is not None
    assert private_media.resolve_private(f"/static/generated/p7/../p8/{NAME}") is None
    assert private_media.resolve_private("/static/generated/p7/studio_x.png") is None
    outside = tmp_path / "secret.png"
    outside.write_bytes(PNG)
    link = private_media.PRIVATE_ROOT / "p7" / ("studio_" + "c" * 32 + ".png")
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("无符号链接权限")
    assert private_media.resolve_private(f"/static/generated/p7/{link.name}") is None
