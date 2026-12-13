"""FIX 05：视频容器 / 扩展名 / MIME 一致性。

格式一律由实际字节判定（真实 ffmpeg 产物与 RTX 5090 sd-server 真实产物），不依赖文件名或上游声明；
HTTP Content-Type 通过与 app/main.py 相同的 FastAPI StaticFiles 实际取得。
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from app.services import storage, studio_tools
from app.services.ark import ArkGateway, TaskResult
from app.services.storage import detect_video_container
from app.services.studio_tools import video_result_filename

# FIX 03 在 RTX 5090 上由 sd-server 真实生成的成片（Matroska DocType + VP8，旧版以 .mp4 命名）
REAL_ENGINE_ARTIFACT = Path(__file__).resolve().parents[1] / "static/generated/p0/tools/u9003/v_3_00000000.mp4"


@pytest.mark.parametrize("mute", [False, True])
def test_local_video_soundtrack_matches_request(tmp_path, mute):
    incoming = tmp_path / "source.incoming"
    _ffmpeg(incoming, "-f", "lavfi", "-i", "sine=duration=0.5", "-c:v", "libvpx",
            "-c:a", "libopus", "-f", "webm")
    path = studio_tools._finalize_video_download(incoming, "local-task", "local", mute=mute)
    streams = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
        text=True, timeout=30,
    ).splitlines()
    assert streams == (["video"] if mute else ["video", "audio"])
    assert studio_tools._verified_video_owner(path, "local-task")


def _ffmpeg(out: Path, *args: str) -> bytes:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=96x64:rate=12:duration=0.5", *args, str(out)], check=True, timeout=120)
    return out.read_bytes()


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> dict[str, bytes]:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    d = tmp_path_factory.mktemp("media")
    return {
        "mp4_h264": _ffmpeg(d / "a.mp4", "-c:v", "libx264", "-pix_fmt", "yuv420p"),
        "webm_vp9": _ffmpeg(d / "b.webm", "-c:v", "libvpx-vp9", "-b:v", "100k"),
        "webm_vp8": _ffmpeg(d / "c.webm", "-c:v", "libvpx", "-b:v", "100k"),
        "mkv_h264": _ffmpeg(d / "d.mkv", "-c:v", "libx264", "-pix_fmt", "yuv420p"),
        "mov_h264": _ffmpeg(d / "e.mov", "-c:v", "libx264", "-pix_fmt", "yuv420p"),
        # 与真实 sd-server 相同的结构：Matroska + VP8 视频 + PCM 音轨
        "mkv_vp8_pcm": _ffmpeg(d / "f.mkv", *_SINE, "-map", "0:v", "-map", "1:a", "-c:v", "libvpx",
                               "-b:v", "100k", "-c:a", "pcm_s16le", "-ar", "32000", "-shortest"),
        "mkv_h264_pcm": _ffmpeg(d / "g.mkv", *_SINE, "-map", "0:v", "-map", "1:a", "-c:v", "libx264",
                                "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest"),
        "mkv_vp8_aac": _ffmpeg(d / "h.mkv", *_SINE, "-map", "0:v", "-map", "1:a", "-c:v", "libvpx",
                               "-b:v", "100k", "-c:a", "aac", "-shortest"),
    }


_SINE = ("-f", "lavfi", "-i", "sine=frequency=440:duration=0.5")


# 视频流逐帧 MD5（-c copy，不解码），用于证明转封装未改动视频位元
def _video_framemd5(path: Path) -> list[str]:
    proc = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy",
                           "-f", "framemd5", "-"], capture_output=True, text=True, timeout=120, check=True)
    return [line.rsplit(",", 1)[-1].strip() for line in proc.stdout.splitlines() if line and not line.startswith("#")]


def _streams(path: Path) -> list[str]:
    proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                           str(path)], capture_output=True, text=True, timeout=60, check=True)
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _detect(tmp_path: Path, data: bytes) -> tuple[str, str] | None:
    path = tmp_path / "probe.bin"  # 故意使用中性扩展名：判定不得依赖文件名
    path.write_bytes(data)
    return detect_video_container(path)


# ---- 实际字节判定 ----

def test_real_mp4_detected(tmp_path, media) -> None:
    assert _detect(tmp_path, media["mp4_h264"]) == ("video/mp4", ".mp4")


@pytest.mark.parametrize("key", ["webm_vp9", "webm_vp8"])
def test_real_webm_detected(tmp_path, media, key) -> None:
    assert _detect(tmp_path, media[key]) == ("video/webm", ".webm")


# 真实 sd-server 产物：Matroska + VP8 + PCM，并非合规 WebM → 不得直接标为 WebM；
# 规范化后成为合规 WebM（VP8 + Opus），视频位元逐帧不变
def test_real_engine_artifact_is_not_webm_until_normalized(tmp_path) -> None:
    if not REAL_ENGINE_ARTIFACT.is_file():
        pytest.skip("FIX 03 real-engine artifact not present on this machine")
    assert b"matroska" in REAL_ENGINE_ARTIFACT.read_bytes()[:64]
    assert detect_video_container(REAL_ENGINE_ARTIFACT) is None
    work = tmp_path / "engine.bin"
    work.write_bytes(REAL_ENGINE_ARTIFACT.read_bytes())
    assert storage.normalize_video_container(work) == (work, "video/webm", ".webm")
    assert detect_video_container(work) == ("video/webm", ".webm")
    assert _streams(work) == ["vp8", "opus"]
    assert _video_framemd5(work) == _video_framemd5(REAL_ENGINE_ARTIFACT)
    assert not list(tmp_path.glob("*.remux*"))


# 合成的同构文件（VP8 + PCM）同样转封装；合规 MP4 / WebM 原样返回、字节不变
def test_normalize_vp8_pcm_and_passthrough(tmp_path, media) -> None:
    src = tmp_path / "pcm.bin"
    src.write_bytes(media["mkv_vp8_pcm"])
    before = _video_framemd5(src)
    assert storage.normalize_video_container(src) == (src, "video/webm", ".webm")
    assert _streams(src) == ["vp8", "opus"] and _video_framemd5(src) == before
    for key, expected in (("mp4_h264", ("video/mp4", ".mp4")), ("webm_vp9", ("video/webm", ".webm"))):
        p = tmp_path / f"{key}.bin"
        p.write_bytes(media[key])
        assert storage.normalize_video_container(p) == (p, *expected)
        assert p.read_bytes() == media[key]


# 非 WebM 视频编码或非 PCM 的其他音频：不转封装、明确不支持
@pytest.mark.parametrize("key", ["mkv_h264_pcm", "mkv_vp8_aac", "mkv_h264"])
def test_normalize_refuses_non_remuxable(tmp_path, media, key) -> None:
    p = tmp_path / "x.bin"
    p.write_bytes(media[key])
    assert storage.normalize_video_container(p) is None
    assert p.read_bytes() == media[key]


# 需要转封装但 ffmpeg 不可用：明确失败
def test_normalize_requires_ffmpeg(tmp_path, media, monkeypatch) -> None:
    p = tmp_path / "x.bin"
    p.write_bytes(media["mkv_vp8_pcm"])
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="FFMPEG_REQUIRED"):
        storage.normalize_video_container(p)


# 不支持 / 不一致的容器：明确拒绝，不默默当作 MP4 或 WebM
@pytest.mark.parametrize("key", ["mkv_h264", "mov_h264", "mkv_vp8_pcm", "mkv_vp8_aac"])
def test_unsupported_real_containers_rejected(tmp_path, media, key) -> None:
    assert _detect(tmp_path, media[key]) is None


@pytest.mark.parametrize(
    "data",
    [b"", b"\x89PNG\r\n\x1a\n" + b"\0" * 64, b"\x1a\x45\xdf\xa3" + b"X" * 2048, b"random bytes" * 100],
)
def test_garbage_rejected(tmp_path, data) -> None:
    assert _detect(tmp_path, data) is None


# ---- poll_video_task：扩展名、Content-Type、所有权 ----

class _Ark:
    def __init__(self, url: str) -> None:
        self.url = url
        self.downloads = 0
        self._gateway = object.__new__(ArkGateway)

    async def fetch_task_once(self, task_id: str):
        return SimpleNamespace(status="succeeded", url=self.url, total_tokens=0, completion_tokens=0,
                               raw_usage={}, error=None, lifecycle_state="completed")

    async def download_result_media(self, url: str, dest: Path) -> None:
        self.downloads += 1
        await self._gateway.download_result_media(url, dest)  # 真实 data URI → .part → rename


def _data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


@pytest.fixture
def served(tmp_path, monkeypatch):
    """tools 目录挂在与 app/main.py 相同的 StaticFiles 下；publish_public 返回对应 /static URL。"""
    static_root = tmp_path / "static"
    out_dir = static_root / "generated" / "p0" / "tools" / "u1"
    out_dir.mkdir(parents=True)
    monkeypatch.setattr(studio_tools, "tools_dir", lambda user_id: out_dir)
    monkeypatch.setattr(studio_tools, "publish_public",
                        lambda path: "/static/" + path.relative_to(static_root).as_posix())
    app = FastAPI()
    app.mount("/static", StaticFiles(directory=str(static_root)), name="static")
    return SimpleNamespace(dir=out_dir, client=TestClient(app))


async def _poll(monkeypatch, ark: _Ark, task_id: str) -> dict:
    monkeypatch.setattr(studio_tools, "get_ark", lambda: ark)
    return await studio_tools.poll_video_task(SimpleNamespace(id=1), task_id)


@pytest.mark.parametrize(
    ("key", "declared", "ext", "mime"),
    [("webm_vp9", "video/webm", ".webm", "video/webm"), ("mp4_h264", "video/mp4", ".mp4", "video/mp4")],
)
async def test_extension_and_http_content_type_follow_actual_bytes(
    monkeypatch, served, media, key, declared, ext, mime
) -> None:
    task_id = f"local-video:job_{key}_00000000"
    data = await _poll(monkeypatch, _Ark(_data_uri(media[key], declared)), task_id)
    assert data["urls"] == [f"/static/generated/p0/tools/u1/{video_result_filename(task_id, ext)}"]
    resp = served.client.get(data["urls"][0])
    assert resp.status_code == 200
    assert resp.headers["content-type"] == mime
    assert resp.content == media[key]
    assert not list(served.dir.glob("*.incoming*"))


# 真实引擎产物经正式 poll 链：转封装为合规 WebM，落盘 .webm，HTTP 回 video/webm；
# 归属清单记录最终发布文件，重复 poll 不再下载、不再转封装
async def test_real_engine_bytes_published_as_webm(monkeypatch, served) -> None:
    if not REAL_ENGINE_ARTIFACT.is_file():
        pytest.skip("FIX 03 real-engine artifact not present on this machine")
    raw = REAL_ENGINE_ARTIFACT.read_bytes()
    task_id = "local-video:job_1a251c0aba3_00000000"
    ark = _Ark(_data_uri(raw, "video/webm"))
    data = await _poll(monkeypatch, ark, task_id)
    final = served.dir / video_result_filename(task_id, ".webm")
    assert data["urls"] == ["/static/generated/p0/tools/u1/" + final.name]
    resp = served.client.get(data["urls"][0])
    assert resp.status_code == 200 and resp.headers["content-type"] == "video/webm"
    assert _streams(final) == ["vp8", "opus"]
    assert _video_framemd5(final) == _video_framemd5(REAL_ENGINE_ARTIFACT)
    record = json.loads(final.with_name(final.name + ".owner.json").read_text())
    assert record["sha256"] == hashlib.sha256(final.read_bytes()).hexdigest()
    assert await _poll(monkeypatch, ark, task_id) == data and ark.downloads == 1
    assert sorted(p.name for p in served.dir.iterdir()) == [final.name, final.name + ".owner.json"]


# 上游声明与实际字节不符：明确失败，不留任何文件
async def test_declared_mime_mismatch_rejected(monkeypatch, served, media) -> None:
    with pytest.raises(RuntimeError, match="VIDEO_CONTAINER_MISMATCH"):
        await _poll(monkeypatch, _Ark(_data_uri(media["webm_vp9"], "video/mp4")), "local-video:job-mm")
    assert list(served.dir.iterdir()) == []


# 无法识别为 MP4/WebM 的内容：不冒充视频（.bin + application/octet-stream），不写归属清单、不复用，
# 交由既有 QC 闸门判废（保持 uni09「QC 失败 → 重试」契约）
@pytest.mark.parametrize("key", ["mkv_h264", "garbage"])
async def test_unrecognized_content_not_labelled_as_video(monkeypatch, served, media, key) -> None:
    data_bytes = b"not a video" * 200 if key == "garbage" else media[key]
    task_id = f"local-video:job-{key}"
    ark = _Ark(_data_uri(data_bytes, "video/x-unknown"))
    data = await _poll(monkeypatch, ark, task_id)
    final = served.dir / video_result_filename(task_id, ".bin")
    assert data["urls"] == ["/static/generated/p0/tools/u1/" + final.name]
    resp = served.client.get(data["urls"][0])
    assert resp.headers["content-type"] == "application/octet-stream"
    assert sorted(p.name for p in served.dir.iterdir()) == [final.name]  # 无 .owner.json
    await _poll(monkeypatch, ark, task_id)
    assert ark.downloads == 2  # 未经验证的内容不复用


# 分镜链：坏档维持既有 CORRUPT_VIDEO_ARTIFACT 契约；可解码但非 MP4/WebM（QuickTime）明确拒绝
@pytest.mark.parametrize(("key", "error"), [("garbage", "CORRUPT_VIDEO_ARTIFACT"),
                                            ("mov_h264", "UNSUPPORTED_VIDEO_CONTAINER")])
async def test_shot_pipeline_rejects_bad_or_unsupported(tmp_path, monkeypatch, media, key, error) -> None:
    if not shutil.which("ffprobe"):
        pytest.skip("ffprobe not installed")
    monkeypatch.setattr(storage, "project_dir", lambda project_id: tmp_path)
    data_bytes = b"not a video" * 200 if key == "garbage" else media[key]
    gateway = object.__new__(ArkGateway)
    result = TaskResult(status="succeeded", url=_data_uri(data_bytes, "video/quicktime"),
                        provider_task_id="local-video:job_bad", raw_usage={})
    with pytest.raises(RuntimeError, match=error):
        await gateway.save_video_assets_from_result(result, project_id=7, shot_no=1)
    assert [p for p in tmp_path.iterdir() if not p.name.endswith(".part")] == []


# FIX 04 所有权仍有效：重复 poll 只下载一次；他人清单 → 重新下载
async def test_sha256_ownership_still_enforced(monkeypatch, served, media) -> None:
    task_id = "local-video:job_owner_00000000"
    ark = _Ark(_data_uri(media["webm_vp9"], "video/webm"))
    first = await _poll(monkeypatch, ark, task_id)
    second = await _poll(monkeypatch, ark, task_id)
    assert first == second and ark.downloads == 1
    final = served.dir / video_result_filename(task_id, ".webm")
    manifest = final.with_name(final.name + ".owner.json")
    record = json.loads(manifest.read_text())
    assert record["provider_task_id"] == task_id
    assert record["sha256"] == hashlib.sha256(media["webm_vp9"]).hexdigest()
    record["provider_task_id"] = "local-video:someone-else"
    manifest.write_text(json.dumps(record))
    await _poll(monkeypatch, ark, task_id)
    assert ark.downloads == 2
    assert json.loads(manifest.read_text())["provider_task_id"] == task_id


# 既有 URL 相容：旧档（含 FIX 03/04 期间 WebM 以 .mp4 命名者）原样保留、旧 URL 仍可取用；
# 同一任务再次 poll 时，扩展名与内容不符的旧档不被复用，改发布正确的 .webm
async def test_existing_urls_and_old_files_preserved(monkeypatch, served, media) -> None:
    task_id = "local-video:job_legacy_00000000"
    webm = media["webm_vp9"]
    legacy_tail = served.dir / f"v_{task_id[-10:]}.mp4"  # FIX 04 之前的命名
    legacy_tail.write_bytes(webm)
    fix04_name = served.dir / video_result_filename(task_id, ".mp4")  # FIX 04 命名（内容其实是 WebM）
    fix04_name.write_bytes(webm)
    fix04_name.with_name(fix04_name.name + ".owner.json").write_text(json.dumps(
        {"provider_task_id": task_id, "sha256": hashlib.sha256(webm).hexdigest(), "size_bytes": len(webm)}))
    old_urls = ["/static/generated/p0/tools/u1/" + p.name for p in (legacy_tail, fix04_name)]

    ark = _Ark(_data_uri(webm, "video/webm"))
    data = await _poll(monkeypatch, ark, task_id)
    assert ark.downloads == 1
    assert data["urls"] == [f"/static/generated/p0/tools/u1/{video_result_filename(task_id, '.webm')}"]
    assert served.client.get(data["urls"][0]).headers["content-type"] == "video/webm"
    for url, path in zip(old_urls, (legacy_tail, fix04_name)):
        assert path.read_bytes() == webm  # 不删除、不改名、不改内容
        resp = served.client.get(url)
        assert resp.status_code == 200 and resp.content == webm


# ---- ark.save_video_assets_from_result（分镜链，本地引擎分支） ----

@pytest.mark.parametrize(("key", "mime", "ext"), [("webm_vp8", "video/webm", ".webm"),
                                                  ("mp4_h264", "video/mp4", ".mp4"),
                                                  ("mkv_vp8_pcm", "video/webm", ".webm")])
async def test_shot_pipeline_local_video_uses_actual_extension(tmp_path, monkeypatch, media, key, mime, ext) -> None:
    if not shutil.which("ffprobe"):
        pytest.skip("ffprobe not installed")
    monkeypatch.setattr(storage, "project_dir", lambda project_id: tmp_path)
    monkeypatch.setattr(storage, "publish_local", lambda path, **_: f"/static/{path.name}")
    gateway = object.__new__(ArkGateway)
    result = TaskResult(status="succeeded", url=_data_uri(media[key], mime),
                        provider_task_id="local-video:job_shot_00000000", raw_usage={})
    video_local, _ = await gateway.save_video_assets_from_result(result, project_id=7, shot_no=1)
    assert video_local.endswith(ext)
    files = [p for p in tmp_path.iterdir() if p.suffix in {".mp4", ".webm"}]
    assert [p.suffix for p in files] == [ext]
    if key == "mkv_vp8_pcm":  # 转封装后的最终文件
        assert _streams(files[0]) == ["vp8", "opus"]
    else:
        assert files[0].read_bytes() == media[key]
    assert result.raw_usage["artifact_qc_status"] == "PASS"
    # QC / artifact 元数据描述的是最终发布文件
    assert result.raw_usage["artifact_sha256"] == hashlib.sha256(files[0].read_bytes()).hexdigest()
