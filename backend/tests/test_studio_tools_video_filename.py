"""studio_tools 视频结果文件名：Windows 路径兼容与防碰撞。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services import studio_tools
from app.services.studio_tools import video_result_filename

# Windows NTFS 文件名禁止的字符
_WINDOWS_ILLEGAL = set('<>:"/\\|?*')


# 含冒号等非法字符的 task_id 清洗后不含任何 Windows 非法字符
@pytest.mark.parametrize(
    "task_id",
    ["local-video:job-1", "a:b/c\\d*e?f|g<h>i\"j", "x" * 40 + ":1", ":", "job:"],
)
def test_filename_has_no_windows_illegal_chars(task_id: str) -> None:
    name = video_result_filename(task_id)
    assert not (_WINDOWS_ILLEGAL & set(name))
    assert name.startswith("v_") and name.endswith(".mp4")
    assert not any(ord(ch) < 32 for ch in name)


# FIX 04：安全字符的 task_id 也一律使用完整 task_id 的 SHA-256，不再沿用尾 10 字符旧命名
def test_safe_task_id_uses_full_sha256_not_legacy_tail() -> None:
    import hashlib

    task_id = "cgt-20261207-abcdef123456"
    assert video_result_filename(task_id) == f"v_{hashlib.sha256(task_id.encode()).hexdigest()}.mp4"
    assert video_result_filename(task_id) != f"v_{task_id[-10:]}.mp4"


# 清洗后尾段相同的不同任务（':' 与 '_'、'/' 等）不得产生同名文件
def test_sanitized_names_do_not_collide() -> None:
    ids = [
        "local-video:job-1",
        "local-video:job-2",
        "local-video/job-1",
        "local-video?job-1",
        "other-video:job-1",
        "x-local-video:job-1",
    ]
    names = {video_result_filename(t) for t in ids}
    assert len(names) == len(ids)
    # 清洗后的名字也不会与恰好是安全字符的同尾段 task_id 撞名
    assert video_result_filename("local-video:job-1") != video_result_filename("ideo_job-1")


# 同一 task_id 多次计算结果稳定（保证重复轮询命中已下载文件）
def test_filename_is_deterministic() -> None:
    assert video_result_filename("local-video:job-1") == video_result_filename("local-video:job-1")


# 实际在文件系统上创建/改名（Windows 上原命名会 WinError 87）
def test_filename_is_creatable_on_filesystem(tmp_path) -> None:
    dest = tmp_path / video_result_filename("local-video:job-1")
    part = dest.with_name(dest.name + ".part")
    part.write_bytes(b"x" * 2048)
    part.replace(dest)
    assert dest.exists() and dest.stat().st_size == 2048


# poll_video_task 用清洗后的路径下载，但 provider task_id 原值原样传给上游
async def test_poll_video_task_uses_sanitized_path_and_raw_task_id(tmp_path, monkeypatch) -> None:
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    src = tmp_path.parent / f"{tmp_path.name}_src.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x48:d=0.3",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)], check=True, timeout=120)
    real_mp4 = src.read_bytes()
    seen: dict = {}

    class _FakeArk:
        async def fetch_task_once(self, task_id: str):
            seen["fetch"] = task_id
            return SimpleNamespace(
                status="succeeded",
                url="https://example.invalid/v.mp4",
                total_tokens=1,
                completion_tokens=1,
                raw_usage=None,
                error=None,
                lifecycle_state="succeeded",
            )

        async def download_result_media(self, url: str, dest) -> None:
            seen["dest"] = dest
            dest.write_bytes(real_mp4)

    monkeypatch.setattr(studio_tools, "get_ark", lambda: _FakeArk())
    monkeypatch.setattr(studio_tools, "tools_dir", lambda user_id: tmp_path)
    monkeypatch.setattr(studio_tools, "publish_public", lambda path: f"/static/{path.name}")

    data = await studio_tools.poll_video_task(SimpleNamespace(id=1), "local-video:job-1")

    assert seen["fetch"] == "local-video:job-1"
    assert seen["dest"].name == video_result_filename("local-video:job-1", ".incoming")
    assert ":" not in seen["dest"].name
    assert data["status"] == "succeeded"
    assert data["urls"] == [f"/static/{video_result_filename('local-video:job-1', '.mp4')}"]
