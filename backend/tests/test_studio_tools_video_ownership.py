"""FIX 04：视频成片文件名与 provider task_id 一一绑定，旧任务成片绝不交付给新任务。

真实 sd-server task id 形如 local-video:job_<11 hex>_<8 位 counter>，重启后 counter 归零。
落盘统一走真实 ArkGateway.download_result_media（data URI → .part → 原子 rename），
在 Windows NTFS 上实际建立与替换文件。
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import studio_tools
from app.services.ark import ArkGateway
from app.services.studio_tools import video_result_filename

# 两次真实 RTX 5090 验收得到的 sd-server task id（不同 server session，counter 均为 0）
REAL_ID_SESSION_A = "local-video:job_1a250e0297c_00000000"
REAL_ID_SESSION_B = "local-video:job_1a251c0aba3_00000000"


# 以 data URI 承载的影片字节（每个任务内容不同，便于判断交付的是哪一份）
def _video_uri(payload: bytes) -> str:
    return "data:video/webm;base64," + base64.b64encode(payload).decode("ascii")


_REAL_WEBM: bytes | None = None


# 真实 ffmpeg 编码的 WebM（VP9）；附加任务标记使每个任务的字节各不相同（容器头不变）
def _payload(tag: str) -> bytes:
    global _REAL_WEBM
    if _REAL_WEBM is None:
        import shutil
        import subprocess
        import tempfile

        if not shutil.which("ffmpeg"):
            pytest.skip("ffmpeg not installed")
        out = Path(tempfile.mkdtemp()) / "base.webm"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc=size=96x64:rate=12:duration=0.5", "-c:v", "libvpx-vp9", "-b:v", "100k",
                        str(out)], check=True, timeout=120)
        _REAL_WEBM = out.read_bytes()
    return _REAL_WEBM + tag.encode("utf-8") * 512


class _Ark:
    """伪上游：每个 task_id 对应一份成片；下载走真实 ArkGateway.download_result_media。"""

    def __init__(self, videos: dict[str, bytes]) -> None:
        self.videos = videos
        self.downloads: list[tuple[str, Path]] = []
        self.fail_next_download = False
        self._gateway = object.__new__(ArkGateway)

    async def fetch_task_once(self, task_id: str):
        return SimpleNamespace(
            status="succeeded", url=_video_uri(self.videos[task_id]), total_tokens=0,
            completion_tokens=0, raw_usage={}, error=None, lifecycle_state="completed",
        )

    async def download_result_media(self, url: str, dest: Path) -> None:
        self.downloads.append((url, dest))
        if self.fail_next_download:
            self.fail_next_download = False
            # 模拟下载中途中断：只留下 .part 半成品后抛错
            dest.with_name(dest.name + ".part").write_bytes(b"\x1a\x45\xdf\xa3partial")
            raise ConnectionResetError("simulated interruption")
        await self._gateway.download_result_media(url, dest)


@pytest.fixture
def env(tmp_path, monkeypatch):
    ark = _Ark({})
    monkeypatch.setattr(studio_tools, "get_ark", lambda: ark)
    monkeypatch.setattr(studio_tools, "tools_dir", lambda user_id: tmp_path)
    monkeypatch.setattr(studio_tools, "publish_public", lambda path: f"/static/{path.name}")
    return SimpleNamespace(ark=ark, dir=tmp_path, user=SimpleNamespace(id=1))


async def _poll(env, task_id: str) -> dict:
    return await studio_tools.poll_video_task(env.user, task_id)


def _delivered_bytes(env, data: dict) -> bytes:
    return (env.dir / data["urls"][0].removeprefix("/static/")).read_bytes()


# 文件名 = 完整 task_id 的 SHA-256，确定性，且不含 Windows 非法字符
def test_filename_is_full_sha256_of_task_id() -> None:
    for task_id in (REAL_ID_SESSION_A, "local-video:job-1", "plain-id"):
        expected = f"v_{hashlib.sha256(task_id.encode('utf-8')).hexdigest()}.mp4"
        assert video_result_filename(task_id) == expected
        assert video_result_filename(task_id) == video_result_filename(task_id)
        assert not set('<>:"/\\|?*') & set(expected)


# 相同 counter、不同 server session：旧命名只差 1 个字元，新命名必须完全不同
def test_same_counter_different_server_session() -> None:
    assert REAL_ID_SESSION_A[-9:] == REAL_ID_SESSION_B[-9:] == "_00000000"
    assert video_result_filename(REAL_ID_SESSION_A) != video_result_filename(REAL_ID_SESSION_B)


# 不同 task_id、相同最后 10 字元：旧命名撞名，新命名不撞
def test_different_ids_with_identical_last_10_chars() -> None:
    a = "local-video:job_aaaaaaaaaa3_00000000"
    b = "local-video:job_bbbbbbbbbb3_00000000"
    c = "other-provider:3_00000000"
    assert a[-10:] == b[-10:] == c[-10:]
    assert len({video_result_filename(t) for t in (a, b, c)}) == 3


# 相同 counter、不同 session 的两个任务依序 poll：各自交付自己的影片
async def test_new_session_task_never_receives_old_session_video(env) -> None:
    env.ark.videos = {REAL_ID_SESSION_A: _payload("A"), REAL_ID_SESSION_B: _payload("B")}
    first = await _poll(env, REAL_ID_SESSION_A)
    second = await _poll(env, REAL_ID_SESSION_B)
    assert first["urls"] != second["urls"]
    assert _delivered_bytes(env, first) == _payload("A")
    assert _delivered_bytes(env, second) == _payload("B")
    assert len(env.ark.downloads) == 2


# 同一 task_id 重复 poll：只下载一次，使用同一文件
async def test_repeated_poll_same_task_reuses_verified_file(env) -> None:
    env.ark.videos = {REAL_ID_SESSION_A: _payload("A")}
    results = [await _poll(env, REAL_ID_SESSION_A) for _ in range(3)]
    assert {r["urls"][0] for r in results} == {f"/static/{video_result_filename(REAL_ID_SESSION_A, ".webm")}"}
    assert len(env.ark.downloads) == 1
    manifest = json.loads((env.dir / (video_result_filename(REAL_ID_SESSION_A, ".webm") + ".owner.json")).read_text())
    assert manifest["provider_task_id"] == REAL_ID_SESSION_A
    assert manifest["sha256"] == hashlib.sha256(_payload("A")).hexdigest()


# 旧版命名的文件存在（尾 10 字元相同）：不得盲目 fallback；不删除、不改名、不改内容
async def test_legacy_named_file_is_never_reused_or_touched(env) -> None:
    legacy = env.dir / f"v_{REAL_ID_SESSION_B[-10:]}.mp4"  # v_3_00000000.mp4，属于旧任务
    legacy.write_bytes(_payload("OLD") * 4)  # 远大于 1000 bytes
    env.ark.videos = {REAL_ID_SESSION_B: _payload("NEW")}
    data = await _poll(env, REAL_ID_SESSION_B)
    assert data["urls"] == [f"/static/{video_result_filename(REAL_ID_SESSION_B, ".webm")}"]
    assert _delivered_bytes(env, data) == _payload("NEW")
    assert legacy.read_bytes() == _payload("OLD") * 4
    assert len(env.ark.downloads) == 1


# 新命名路径上的文件归属无法确认（无清单 / 清单属他任务 / 内容被换 / 清单损坏）：重新下载
@pytest.mark.parametrize("case", ["no_manifest", "foreign_manifest", "tampered_content", "corrupt_manifest"])
async def test_unverified_file_at_target_path_is_redownloaded(env, case) -> None:
    task_id = REAL_ID_SESSION_A
    dest = env.dir / video_result_filename(task_id, ".webm")
    manifest = dest.with_name(dest.name + ".owner.json")
    stale = _payload("STALE") * 4
    dest.write_bytes(stale)
    if case == "foreign_manifest":
        manifest.write_text(json.dumps({"provider_task_id": REAL_ID_SESSION_B, "size_bytes": len(stale),
                                        "sha256": hashlib.sha256(stale).hexdigest()}))
    elif case == "tampered_content":
        manifest.write_text(json.dumps({"provider_task_id": task_id, "size_bytes": len(stale),
                                        "sha256": hashlib.sha256(b"something else").hexdigest()}))
    elif case == "corrupt_manifest":
        manifest.write_text("{not json")
    env.ark.videos = {task_id: _payload("FRESH")}
    data = await _poll(env, task_id)
    assert _delivered_bytes(env, data) == _payload("FRESH")
    assert len(env.ark.downloads) == 1
    assert json.loads(manifest.read_text())["sha256"] == hashlib.sha256(_payload("FRESH")).hexdigest()


# 下载中断：明确失败、不留可复用成片与清单；下一次 poll 安全重新下载
async def test_interrupted_download_fails_then_redownloads(env) -> None:
    task_id = REAL_ID_SESSION_A
    env.ark.videos = {task_id: _payload("A")}
    env.ark.fail_next_download = True
    with pytest.raises(ConnectionResetError):
        await _poll(env, task_id)
    dest = env.dir / video_result_filename(task_id, ".webm")
    assert not dest.exists()
    assert not dest.with_name(dest.name + ".owner.json").exists()
    data = await _poll(env, task_id)
    assert _delivered_bytes(env, data) == _payload("A")
    assert len(env.ark.downloads) == 2


# 已有未验证文件时下载中断：旧清单已作废，旧内容绝不被当作该任务交付
async def test_interruption_over_unverified_file_never_delivers_stale(env) -> None:
    task_id = REAL_ID_SESSION_A
    dest = env.dir / video_result_filename(task_id, ".webm")
    stale = _payload("STALE") * 4
    dest.write_bytes(stale)
    env.ark.videos = {task_id: _payload("A")}
    env.ark.fail_next_download = True
    with pytest.raises(ConnectionResetError):
        await _poll(env, task_id)
    assert not dest.with_name(dest.name + ".owner.json").exists()
    data = await _poll(env, task_id)
    assert _delivered_bytes(env, data) == _payload("A")


# Windows NTFS：真实建立 .part、rename 覆盖既有文件、清单原子替换
@pytest.mark.skipif(sys.platform != "win32", reason="Windows NTFS behaviour")
async def test_windows_ntfs_real_create_and_rename(env) -> None:
    import ctypes

    root = str(env.dir.resolve().anchor)
    fs_name = ctypes.create_unicode_buffer(32)
    assert ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, fs_name, 32)
    assert fs_name.value == "NTFS"

    task_id = REAL_ID_SESSION_A
    dest = env.dir / video_result_filename(task_id, ".webm")
    dest.write_bytes(_payload("STALE"))  # 存在但无清单 → 重新下载时 rename 覆盖
    env.ark.videos = {task_id: _payload("A")}
    data = await _poll(env, task_id)
    assert dest.read_bytes() == _payload("A")
    assert _delivered_bytes(env, data) == _payload("A")
    leftovers = [p.name for p in env.dir.iterdir() if p.name.endswith((".part", ".tmp"))]
    assert leftovers == []
    assert sorted(p.name for p in env.dir.iterdir()) == sorted([dest.name, dest.name + ".owner.json"])
