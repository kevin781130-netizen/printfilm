"""SdCppVideoAdapter 与真实 sd-server 回应契约（examples/server/api.md @ 32d516c）。

这是契约格式测试，不是真机验收：HTTP 层用 MockTransport 回放文档定义的 job 结构；
QC 交接用 ffmpeg 现场编码的真实 WebM 容器，不伪造视频字节。
"""

from __future__ import annotations

import base64
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from app.services.ark import ArkGateway, _write_video_data_uri
from app.services.local_video_provider import SdCppVideoAdapter, register_sdcpp_video_adapter
from app.services.provider_adapters import ProviderConnection

BASE = "http://127.0.0.1:8090"


# sd-server 渠道连接（与真机渠道配置一致）
def _conn() -> ProviderConnection:
    return ProviderConnection(
        provider_id="local-video",
        protocol="sdcpp",
        api_format="sdcpp",
        base_url=f"{BASE}/sdcpp/v1",
        upstream_model="sd-cpp-local",
        api_key="",
    )


# 按 api.md 构造 job 对象；result 为 completed 视频的单容器结构
def _job(job_id: str, status: str, result: dict | None = None, error: dict | None = None) -> dict:
    return {
        "id": job_id,
        "kind": "vid_gen",
        "status": status,
        "created": 1796600000000,
        "started": 1796600001000 if status != "queued" else None,
        "completed": 1796600104910 if status in {"completed", "failed", "cancelled"} else None,
        "queue_position": 0,
        "result": result,
        "error": error,
        "progress": {"stage": "sampling", "completed": 3, "total": 20, "unit": "steps"},
        "preview": None,
    }


# 按 URL 回放 job 响应，并把 httpx.AsyncClient 指向 MockTransport
def _serve(monkeypatch, jobs: dict[str, dict], calls: list[str] | None = None) -> None:
    original = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if calls is not None:
            calls.append(url)
        prefix = f"{BASE}/sdcpp/v1/jobs/"
        if request.method == "GET" and url.startswith(prefix):
            payload = jobs.get(url[len(prefix):])
            if payload is not None:
                return httpx.Response(200, json=payload)
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "job not found"}})

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)
    )


# 用 ffmpeg 编码一段真实 WebM（sd-server 默认 output_format）
@pytest.fixture(scope="module")
def real_webm(tmp_path_factory) -> bytes:
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    out = tmp_path_factory.mktemp("sdcpp") / "clip.webm"
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x96:rate=24:duration=1",
            "-c:v", "libvpx-vp9", "-b:v", "200k", "-pix_fmt", "yuv420p",
            str(out),
        ],
        check=True,
        timeout=120,
    )
    data = out.read_bytes()
    assert data[:4] == b"\x1a\x45\xdf\xa3"
    return data


# 真实 completed 视频 result 结构
def _video_result(encoded: str, *, mime: str = "video/webm", fmt: str = "webm") -> dict:
    return {"output_format": fmt, "mime_type": mime, "fps": 24, "frame_count": 24, "b64_json": encoded}


@pytest.fixture
def adapter() -> SdCppVideoAdapter:
    return register_sdcpp_video_adapter()


# generating 映射为既有 running（非终态，不释放 GPU Lease）
async def test_generating_maps_to_running(monkeypatch, adapter) -> None:
    _serve(monkeypatch, {"job-gen": _job("job-gen", "generating")})
    result = await adapter.poll(_conn(), "job-gen")
    assert result.status == "running"
    assert result.provider_task_id == "job-gen"
    assert result.metadata["raw_status"] == "generating"
    assert result.assets == ()


# generating 别名只作用于 sd-server，不影响其他 Provider 的状态映射
def test_generating_alias_is_scoped_to_sdcpp() -> None:
    from app.services.local_video_provider import _normalize_status

    assert _normalize_status("generating") == "unknown"


# completed + result.b64_json 解析为可交付主视频，Provider Task ID 原样保留
async def test_completed_b64_json_yields_deliverable_video(monkeypatch, adapter, real_webm) -> None:
    encoded = base64.b64encode(real_webm).decode("ascii")
    _serve(monkeypatch, {"job-ok": _job("job-ok", "completed", _video_result(encoded))})
    result = await adapter.poll(_conn(), "job-ok")
    assert result.status == "succeeded"
    assert result.provider_task_id == "job-ok"
    delivery = await adapter.deliver(_conn(), result)
    primary = [a for a in delivery.assets if a.role == "primary"]
    assert len(primary) == 1
    assert primary[0].media_type == "video/webm"
    assert primary[0].uri == f"data:video/webm;base64,{encoded}"


# 缺 mime_type 时按 output_format 推断
async def test_completed_b64_json_mime_from_output_format(monkeypatch, adapter, real_webm) -> None:
    encoded = base64.b64encode(real_webm).decode("ascii")
    payload = _video_result(encoded)
    payload.pop("mime_type")
    _serve(monkeypatch, {"job-fmt": _job("job-fmt", "completed", payload)})
    result = await adapter.poll(_conn(), "job-fmt")
    assert result.assets[0].media_type == "video/webm"


# 非法 Base64 明确失败，不得回报成功
@pytest.mark.parametrize("bad", ["@@not-base64@@", "QUJD#", "QUJDRA=x"])
async def test_malformed_base64_fails_explicitly(monkeypatch, adapter, bad) -> None:
    _serve(monkeypatch, {"job-bad": _job("job-bad", "completed", _video_result(bad))})
    with pytest.raises(RuntimeError, match="invalid base64 video data"):
        await adapter.poll(_conn(), "job-bad")


# 空影片（空字串 / 空白 / null）明确失败
@pytest.mark.parametrize("empty", ["", "   ", None])
async def test_empty_video_fails_explicitly(monkeypatch, adapter, empty) -> None:
    result = _video_result("x")
    result["b64_json"] = empty
    _serve(monkeypatch, {"job-empty": _job("job-empty", "completed", result)})
    with pytest.raises(RuntimeError, match="empty result.b64_json"):
        await adapter.poll(_conn(), "job-empty")


# 成功态没有任何影片输出时明确失败
async def test_completed_without_video_fails(monkeypatch, adapter) -> None:
    _serve(monkeypatch, {"job-none": _job("job-none", "completed", {"output_format": "webm"})})
    with pytest.raises(RuntimeError, match="without a deliverable video"):
        await adapter.poll(_conn(), "job-none")


# 非视频 MIME（如 output_format=webp 动图）不得当作视频交付
async def test_non_video_mime_rejected(monkeypatch, adapter, real_webm) -> None:
    encoded = base64.b64encode(real_webm).decode("ascii")
    payload = _video_result(encoded, mime="image/webp", fmt="webp")
    _serve(monkeypatch, {"job-webp": _job("job-webp", "completed", payload)})
    with pytest.raises(RuntimeError, match="non-video media type"):
        await adapter.poll(_conn(), "job-webp")


# failed / cancelled 按 api.md 结构（result=null, error.code）映射为终态
@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [("failed", "generation_failed", "failed"), ("cancelled", "cancelled", "cancelled")],
)
async def test_terminal_failure_states(monkeypatch, adapter, status, code, expected) -> None:
    job = _job("job-t", status, None, {"code": code, "message": "x"})
    _serve(monkeypatch, {"job-t": job})
    result = await adapter.poll(_conn(), "job-t")
    assert result.status == expected
    assert result.error_code == code
    assert result.assets == ()


# 重复 poll 同一完成任务：结果稳定，且落盘只产生一个产物文件
async def test_repeated_poll_does_not_duplicate_artifact(monkeypatch, adapter, real_webm, tmp_path) -> None:
    from types import SimpleNamespace

    from app.services import studio_tools

    encoded = base64.b64encode(real_webm).decode("ascii")
    _serve(monkeypatch, {"job-rep": _job("job-rep", "completed", _video_result(encoded))})
    first = await adapter.poll(_conn(), "job-rep")
    second = await adapter.poll(_conn(), "job-rep")
    assert first.assets == second.assets

    writes: list[Path] = []

    class _Ark:
        async def fetch_task_once(self, task_id):
            res = await adapter.poll(_conn(), task_id.removeprefix("local-video:"))
            return SimpleNamespace(
                status=res.status, url=res.assets[0].uri, total_tokens=0, completion_tokens=0,
                raw_usage={}, error=None, lifecycle_state="completed",
            )

        async def download_result_media(self, url, dest):
            writes.append(dest)
            await _write_video_data_uri(url, dest)

    monkeypatch.setattr(studio_tools, "get_ark", lambda: _Ark())
    monkeypatch.setattr(studio_tools, "tools_dir", lambda user_id: tmp_path)
    monkeypatch.setattr(studio_tools, "publish_public", lambda path: f"/static/{path.name}")
    user = SimpleNamespace(id=1)
    a = await studio_tools.poll_video_task(user, "local-video:job-rep")
    b = await studio_tools.poll_video_task(user, "local-video:job-rep")
    assert a["urls"] == b["urls"]
    assert len(writes) == 1
    from app.services.studio_tools import video_result_filename

    assert [p.name for p in tmp_path.iterdir() if p.suffix in {".mp4", ".webm"}] == [
        video_result_filename("local-video:job-rep", ".webm")
    ]


# 旧任务晚到：轮询新任务时收到旧 job 的响应，必须 fail-closed 为 unknown，不得交付旧产物
async def test_late_old_job_response_does_not_overwrite_new_task(monkeypatch, adapter, real_webm) -> None:
    encoded = base64.b64encode(real_webm).decode("ascii")
    stale = _job("job-old", "completed", _video_result(encoded))
    _serve(monkeypatch, {"job-new": stale})
    result = await adapter.poll(_conn(), "job-new")
    assert result.status == "unknown"
    assert result.assets == ()
    assert result.provider_task_id == "job-new"


# 新旧任务产物落盘路径互不覆盖
def test_old_and_new_task_artifacts_use_distinct_paths() -> None:
    from app.services.studio_tools import video_result_filename

    assert video_result_filename("local-video:job-old") != video_result_filename("local-video:job-new")


# Adapter 输出经既有 download_result_media 落盘后可交给既有 QC 探测（PASS）
async def test_adapter_output_passes_existing_qc(monkeypatch, adapter, real_webm, tmp_path) -> None:
    from app.printfilm_studio.continuity_qc import QC_STATUS_FAIL, probe_media_file

    if not shutil.which("ffprobe"):
        pytest.skip("ffprobe not installed")
    encoded = base64.b64encode(real_webm).decode("ascii")
    _serve(monkeypatch, {"job-qc": _job("job-qc", "completed", _video_result(encoded))})
    result = await adapter.poll(_conn(), "job-qc")
    delivery = await adapter.deliver(_conn(), result)
    dest = tmp_path / "shot_001_qc.mp4"
    gateway = object.__new__(ArkGateway)
    await gateway.download_result_media(delivery.assets[0].uri, dest)
    assert dest.read_bytes() == real_webm
    assert not dest.with_name(dest.name + ".part").exists()
    probe = probe_media_file(dest, expected_kind="video")
    assert probe.valid, probe.error_message
    assert probe.qc_status != QC_STATUS_FAIL
    assert probe.frame_count and probe.frame_count > 0


# 交付层同样拒绝损毁 / 空 / 非视频 data URI，且不留下半成品文件
@pytest.mark.parametrize(
    ("uri", "match"),
    [
        ("data:video/webm;base64,@@@", "invalid base64"),
        ("data:video/webm;base64,", "empty"),
        ("data:image/png;base64,QUJD", "unsupported video data URI"),
        ("data:video/webm,QUJD", "unsupported video data URI"),
    ],
)
async def test_data_uri_delivery_rejects_bad_payloads(tmp_path, uri, match) -> None:
    dest = tmp_path / "v.mp4"
    with pytest.raises(RuntimeError, match=match):
        await _write_video_data_uri(uri, dest)
    assert list(tmp_path.iterdir()) == []
