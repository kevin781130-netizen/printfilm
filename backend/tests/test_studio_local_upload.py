"""Studio 素材匯入：一律存私有目錄（static 之外），OSS 是否啟用都不改變。"""
import hashlib
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers

from app.printfilm_studio.integration import assets
from app.services import private_media

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
MP3 = b"ID3\x03\x00" + b"\x00" * 64
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32


@pytest.fixture
def local_root(tmp_path, monkeypatch):
    root = tmp_path / "private"
    root.mkdir()
    monkeypatch.setattr(private_media, "PRIVATE_ROOT", root)
    return root


def upload(data, content_type="image/png", name="a.png"):
    return UploadFile(BytesIO(data), filename=name, headers=Headers({"content-type": content_type}))


def db():
    return SimpleNamespace(add=Mock(), commit=AsyncMock(), refresh=AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("data,ctype,ext,kind", [(PNG, "image/png", ".png", "image"), (MP4, "video/mp4", ".mp4", "video"),
                                                 (MP3, "audio/mpeg", ".mp3", "audio"), (WAV, "audio/wav", ".wav", "audio")])
async def test_local_upload_persists_file_with_matching_hash(local_root, data, ctype, ext, kind):
    session = db()
    asset = await assets.upload_asset(session, SimpleNamespace(id=7), upload(data, ctype, "素材" + ext))
    name = asset.url.rsplit("/", 1)[1]
    stored = local_root / "p7" / name
    assert asset.url == f"/static/generated/p7/{name}" and name.startswith("studio_") and name.endswith(ext)
    assert hashlib.sha256(stored.read_bytes()).hexdigest() == hashlib.sha256(data).hexdigest()
    assert asset.asset_type == kind and asset.params["media_metadata"]["storage"] == "private"
    assert (asset.cover == asset.url) == (kind == "image")
    assert not list(stored.parent.glob("*.part"))
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("data,ctype", [(b"<script>alert(1)</script>", "image/png"), (b"MZ\x90\x00" + b"\x00" * 40, "video/mp4"),
                                       (PNG, "video/mp4"), (MP4, "image/png"), (b"#!/bin/sh\nrm -rf /", "audio/mpeg")])
async def test_mime_spoofing_is_rejected_without_writing_anything(local_root, data, ctype):
    with pytest.raises(HTTPException) as error:
        await assets.upload_asset(db(), SimpleNamespace(id=7), upload(data, ctype))
    assert error.value.status_code == 422
    assert not [p for p in local_root.rglob("*") if p.is_file()]


@pytest.mark.asyncio
async def test_oversize_and_empty_are_rejected(local_root, monkeypatch):
    monkeypatch.setitem(assets._LIMITS_MB, "image", 0)
    with pytest.raises(HTTPException) as error:
        await assets.upload_asset(db(), SimpleNamespace(id=7), upload(PNG))
    assert error.value.status_code == 422
    with pytest.raises(HTTPException):
        await assets.upload_asset(db(), SimpleNamespace(id=7), upload(b""))
    assert not [p for p in local_root.rglob("*") if p.is_file()]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["../../evil.png", "..\\..\\evil.png", "/etc/passwd.png", "a\x00b.png"])
async def test_client_filename_never_controls_storage_path(local_root, name):
    asset = await assets.upload_asset(db(), SimpleNamespace(id=7), upload(PNG, name=name))
    files = [p for p in (local_root).rglob("*") if p.is_file()]
    assert len(files) == 1 and files[0].parent == local_root / "p7"
    assert "/" not in asset.name and "\\" not in asset.name and ".." not in asset.name.replace("evil", "")


@pytest.mark.asyncio
async def test_interrupted_write_leaves_no_partial_file(local_root):
    class Flaky(BytesIO):
        calls = 0

        def read(self, n=-1):
            Flaky.calls += 1
            if Flaky.calls > 2:  # 魔数嗅探读取之后的复制阶段才中断
                raise ConnectionError("client disconnected")
            return super().read(n)

    file = UploadFile(Flaky(PNG), filename="a.png", headers=Headers({"content-type": "image/png"}))
    with pytest.raises(HTTPException) as error:  # 中断以明确的 500 返回，不泄露内部细节
        await assets.upload_asset(db(), SimpleNamespace(id=7), file)
    assert error.value.status_code == 500 and "disconnected" not in str(error.value.detail)
    assert not [p for p in local_root.rglob("*") if p.is_file()]


@pytest.mark.asyncio
async def test_unsafe_directory_is_refused(local_root, tmp_path, monkeypatch):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.setattr(private_media, "private_dir", lambda project_id: outside)
    with pytest.raises(HTTPException) as error:
        await assets.upload_asset(db(), SimpleNamespace(id=7), upload(PNG))
    assert error.value.status_code == 500
    assert not list(outside.iterdir())


@pytest.mark.asyncio
async def test_database_failure_removes_the_stored_file(local_root):
    session = db()
    session.commit = AsyncMock(side_effect=RuntimeError("db down"))
    with pytest.raises(RuntimeError):
        await assets.upload_asset(session, SimpleNamespace(id=7), upload(PNG))
    assert not [p for p in local_root.rglob("*") if p.is_file()]


@pytest.mark.asyncio
async def test_enabled_oss_never_receives_private_uploads(local_root, monkeypatch):
    """OSS 对象是 public-read，私有素材不得上传到那里：OSS 开启时仍只写私有目录。"""
    from app.services import oss

    monkeypatch.setattr(oss, "oss_enabled", lambda: True)
    monkeypatch.setattr(oss, "upload_fileobj", lambda *a, **k: pytest.fail("private upload must not reach OSS"))
    asset = await assets.upload_asset(db(), SimpleNamespace(id=7), upload(PNG))
    assert asset.url.startswith("/static/generated/p7/studio_") and asset.params["media_metadata"]["storage"] == "private"
    assert len([p for p in local_root.rglob("*") if p.is_file()]) == 1


def test_remove_local_upload_only_for_unshared_studio_files(local_root):
    folder = local_root / "p7"
    folder.mkdir()
    mine = folder / ("studio_" + "a" * 32 + ".png")
    other = folder / ("studio_" + "b" * 32 + ".png")
    for path in (mine, other):
        path.write_bytes(PNG)
    make = lambda path, source="upload": SimpleNamespace(url=f"/static/generated/p7/{path.name}", params={"source": source})
    assets.remove_local_upload(make(other), other_references=1)   # 仍被导入副本引用
    assets.remove_local_upload(make(mine, "generated"), other_references=0)  # 非上传来源
    assert other.exists() and mine.exists()
    assets.remove_local_upload(make(mine), other_references=0)
    assert not mine.exists() and other.exists()
