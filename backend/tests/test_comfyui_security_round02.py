"""Round 02 SEC-01～SEC-03：ComfyUI Provider 的參考圖、輸出隔離、冪等性與租約安全（MockTransport，不連真實服務）。"""
from __future__ import annotations

import asyncio
import dataclasses

import httpx
import pytest

from app.services import storage
from app.services.comfyui import provider as provider_module
from app.services.comfyui.contract import TaskContract, read_contract, request_fingerprint, resolve_prompt_id
from app.services.comfyui.graph import WorkflowError
from app.services.comfyui.provider import (
    CLIENT_ID,
    ComfyUIProviderAdapter,
    ComfyUIUnconfirmedError,
    _assets,
    _platform_static_path,
    _reference_bytes,
    prompt_id_for,
)
from app.services.comfyui.workflow_registry import get_workflow_registry
from app.services.provider_adapters import ProviderAsset, ProviderResult
from tests.test_comfyui_provider import _conn, _FakeComfy, _png, _request


def _adapter(fake: _FakeComfy) -> ComfyUIProviderAdapter:
    return ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)


# ---------------------------------------------------------------- SEC-01 參考圖來源


@pytest.fixture
def static_root(tmp_path, monkeypatch):
    root = tmp_path / "static"
    (root / "generated" / "p1").mkdir(parents=True)
    (root / "generated" / "p1" / "ok.png").write_bytes(_png())
    (tmp_path / "secret.txt").write_text("TOP SECRET", encoding="utf-8")
    monkeypatch.setattr(storage, "STATIC_ROOT", root)
    return root


@pytest.mark.parametrize("url", [
    "/static/../secret.txt", "/static/generated/../../secret.txt", "/static/%2e%2e/secret.txt",
    "/static/generated/%2e%2e/%2e%2e/secret.txt", "http://127.0.0.1:8000/static/../secret.txt",
])
async def test_static_path_traversal_cannot_escape_static_root(static_root, url):
    assert _platform_static_path(url) is None
    with pytest.raises(WorkflowError):
        await _reference_bytes(url)


def test_foreign_host_with_generated_marker_is_not_treated_as_local_material(static_root):
    """舊的 local_path_from_url 會把「任何主機 + /generated/」對應到本機檔案；Provider 現在只信任平台自己的主機。"""
    assert _platform_static_path("https://evil.example/static/generated/p1/ok.png") is None
    assert _platform_static_path("/static/generated/p1/ok.png") == static_root / "generated" / "p1" / "ok.png"
    assert _platform_static_path("http://127.0.0.1:8000/static/generated/p1/ok.png") == static_root / "generated" / "p1" / "ok.png"


def test_storage_local_path_from_url_is_confined_too(static_root):
    assert storage.local_path_from_url("/static/../secret.txt") is None
    assert storage.local_path_from_url("https://x.example/generated/../../secret.txt") is None
    assert storage.local_path_from_url("/static/generated/p1/ok.png") == static_root / "generated" / "p1" / "ok.png"


async def test_symlink_escape_is_rejected(static_root, tmp_path):
    link = static_root / "generated" / "p1" / "link.png"
    try:
        link.symlink_to(tmp_path / "secret.txt")
    except (OSError, NotImplementedError):
        pytest.skip("此環境無法建立符號連結")
    assert _platform_static_path("/static/generated/p1/link.png") is None


async def test_local_reference_must_be_a_real_image_not_just_a_png_name(static_root):
    (static_root / "generated" / "p1" / "fake.png").write_text("not an image", encoding="utf-8")
    with pytest.raises(WorkflowError) as exc:
        await _reference_bytes("/static/generated/p1/fake.png")
    assert exc.value.code == "REFERENCE_NOT_IMAGE"
    data, suffix = await _reference_bytes("/static/generated/p1/ok.png")
    assert suffix == ".png" and data.startswith(b"\x89PNG")


async def test_remote_internal_reference_is_rejected_before_any_upload(static_root):
    fake = _FakeComfy()
    adapter = _adapter(fake)
    with pytest.raises(WorkflowError) as exc:
        await adapter.submit(_conn(), _request("op-ssrf", reference_images=["http://169.254.169.254/latest/meta-data/"]))
    assert exc.value.code == "REFERENCE_HOST_FORBIDDEN" and fake.submitted == []


async def test_unsupported_first_frame_is_rejected_instead_of_silently_ignored():
    """影片以 first_frame 提供參考圖時，Template 沒有對應槽位就必須明確拒絕。"""
    fake = _FakeComfy()
    adapter = _adapter(fake)
    request = _request("op-ff", first_frame="/static/generated/p1/ok.png")
    with pytest.raises(WorkflowError) as exc:
        await adapter.submit(_conn(), request)
    assert exc.value.code in {"REFERENCE_UNSUPPORTED", "REFERENCE_TOO_MANY"} and fake.submitted == []


# ---------------------------------------------------------------- SEC-02 輸出隔離


def _client():
    return provider_module.ComfyUIClient("http://127.0.0.1:8188")


def _history(outputs: dict) -> dict:
    return {"outputs": outputs, "status": {"status_str": "success", "completed": True, "messages": []}}


def test_assets_only_from_contract_nodes_and_output_type():
    contract = TaskContract(prompt_id="p", operation_id="o", workflow="w@1", template_sha256="x", output_type="image",
                            output_nodes=("9",), fingerprint="f")
    history = _history({
        "9": {"images": [{"filename": "good.png", "subfolder": "filmprint", "type": "output"}]},
        "50": {"images": [{"filename": "other_node.png", "subfolder": "", "type": "output"}]},       # 未宣告節點
        "9 ": {"images": [{"filename": "space.png", "subfolder": "", "type": "output"}]},
    })
    names = [a.metadata["filename"] for a in _assets(_client(), history, contract)]
    assert names == ["good.png"]


@pytest.mark.parametrize("item", [
    {"filename": "../evil.png", "subfolder": "", "type": "output"},
    {"filename": "a/b.png", "subfolder": "", "type": "output"},
    {"filename": "a\\b.png", "subfolder": "", "type": "output"},
    {"filename": "ok.png", "subfolder": "../../etc", "type": "output"},
    {"filename": "ok.png", "subfolder": "/abs", "type": "output"},
    {"filename": "ok.png", "subfolder": "C:/Windows", "type": "output"},
    {"filename": "ok.png", "subfolder": "a/../../b", "type": "output"},
    {"filename": "ok.png", "subfolder": "", "type": "temp"},
    {"filename": "ok.png", "subfolder": "", "type": "input"},
    {"filename": "payload.exe", "subfolder": "", "type": "output"},
    {"filename": "clip.mp4", "subfolder": "", "type": "output"},  # image 契約不接受影片
])
def test_assets_reject_path_escape_wrong_type_and_wrong_media(item):
    contract = TaskContract(prompt_id="p", operation_id="o", workflow="w@1", template_sha256="x", output_type="image",
                            output_nodes=("9",), fingerprint="f")
    assert _assets(_client(), _history({"9": {"images": [item]}}), contract) == []


def test_empty_output_node_list_yields_no_assets_instead_of_falling_back_to_every_node():
    contract = TaskContract(prompt_id="p", operation_id="o", workflow="w@1", template_sha256="x", output_type="image",
                            output_nodes=(), fingerprint="f")
    assert _assets(_client(), _history({"9": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}}), contract) == []


async def test_poll_only_delivers_declared_outputs_of_the_saved_contract():
    fake = _FakeComfy()
    adapter = _adapter(fake)
    first = await adapter.submit(_conn(), _request("op-poll"))
    pid = first.provider_task_id
    # 攻擊者／其他節點在 history 增加產物：poll 仍只能拿到契約宣告的節點
    fake.history[pid]["outputs"]["77"] = {"images": [{"filename": "leak.png", "subfolder": "", "type": "output"}]}
    polled = await adapter.poll(_conn(), pid)
    assert polled.status == "succeeded"
    assert [a.metadata["filename"] for a in polled.assets] == ["h3_t2i_00001_.png"]
    delivered = await adapter.deliver(_conn(), polled)
    assert len(delivered.assets) == 1


async def test_poll_refuses_jobs_without_a_valid_printfilm_contract():
    fake = _FakeComfy()
    adapter = _adapter(fake)
    foreign = "22222222-2222-4222-8222-222222222222"
    fake.history[foreign] = {"prompt": [0, foreign, {}, {"client_id": "someone-else"}, []],
                             "outputs": {"9": {"images": [{"filename": "theirs.png", "subfolder": "", "type": "output"}]}},
                             "status": {"status_str": "success", "completed": True, "messages": []}}
    result = await adapter.poll(_conn(), foreign)
    assert result.status == "unknown" and result.error_code == "COMFYUI_JOB_NOT_OWNED" and not result.assets
    # 即使 client_id 相同，沒有（或簽章不符的）契約也不接受
    forged = "33333333-3333-4333-8333-333333333333"
    extra = {"client_id": CLIENT_ID, "filmprint": {**TaskContract(prompt_id=forged, operation_id="o", workflow="w@1", template_sha256="x",
                                                                    output_type="image", output_nodes=("9",), fingerprint="f").to_extra(),
                                                   "output_nodes": ["9", "99"]}}  # 竄改輸出節點 → 簽章失效
    fake.history[forged] = {**fake.history[foreign], "prompt": [0, forged, {}, extra, []]}
    assert read_contract(extra, prompt_id=forged) is None
    assert (await adapter.poll(_conn(), forged)).error_code == "COMFYUI_JOB_NOT_OWNED"


async def test_deliver_rejects_assets_outside_the_contract():
    adapter = _adapter(_FakeComfy())
    good = ProviderAsset(uri="http://127.0.0.1:8188/view?filename=a.png&subfolder=filmprint&type=output", media_type="image/png")
    ok = await adapter.deliver(_conn(), ProviderResult(status="succeeded", assets=(good,), usage={"output_type": "image"}))
    assert ok.assets == (good,)
    bad_uris = [
        "http://127.0.0.1:9999/view?filename=a.png&subfolder=&type=output",       # 其他來源
        "http://127.0.0.1:8188/view?filename=a.png&subfolder=&type=temp",         # 暫存
        "http://127.0.0.1:8188/view?filename=..%2Fa.png&subfolder=&type=output",  # 路徑逃逸
        "http://127.0.0.1:8188/api/userdata/x.png?filename=a.png&type=output",    # 不是 /view
    ]
    for uri in bad_uris:
        with pytest.raises(RuntimeError, match="COMFYUI_DELIVERY_REJECTED"):
            await adapter.deliver(_conn(), ProviderResult(status="succeeded", usage={"output_type": "image"},
                                                          assets=(ProviderAsset(uri=uri, media_type="image/png"),)))
    with pytest.raises(RuntimeError, match="COMFYUI_DELIVERY_REJECTED"):  # 沒有契約的輸出類型
        await adapter.deliver(_conn(), ProviderResult(status="succeeded", assets=(good,), usage={}))
    with pytest.raises(RuntimeError, match="COMFYUI_DELIVERY_REJECTED"):  # 影片契約不接受圖片
        await adapter.deliver(_conn(), ProviderResult(status="succeeded", assets=(good,), usage={"output_type": "video"}))


async def test_retry_is_pinned_to_the_saved_template_version_and_detects_changes(monkeypatch):
    fake = _FakeComfy()
    adapter = _adapter(fake)
    await adapter.submit(_conn(), _request("op-pin"))
    registry = get_workflow_registry()
    original = registry.get("minimax-h3-image.t2i", "1.0.0")
    tampered = dataclasses.replace(original, data={**original.data, "outputs": [{"node": "5", "kind": "image"}]})
    monkeypatch.setattr(type(registry), "get", lambda self, wid, version=None: tampered)
    with pytest.raises(WorkflowError) as exc:
        await adapter.submit(_conn(), _request("op-pin"))
    assert exc.value.code == "WORKFLOW_VERSION_CHANGED" and len(fake.submitted) == 1


async def test_retry_does_not_switch_to_a_newer_template_version(monkeypatch):
    """新版本上線後，既有任務重試仍以提交當時的版本交付（契約鎖版本），而不是重新挑最新版。"""
    fake = _FakeComfy()
    adapter = _adapter(fake)
    first = await adapter.submit(_conn(), _request("op-v1"))
    registry = get_workflow_registry()
    v1 = registry.get("minimax-h3-image.t2i", "1.0.0")
    v2 = dataclasses.replace(v1, data={**v1.data, "version": "2.0.0"})
    monkeypatch.setattr(type(registry), "select", lambda self, *a, **k: v2)
    again = await adapter.submit(_conn(), _request("op-v1"))
    assert again.metadata["workflow"] == "minimax-h3-image.t2i@1.0.0" and len(fake.submitted) == 1
    assert first.result.usage["workflow"] == again.result.usage["workflow"]


# ---------------------------------------------------------------- SEC-03 冪等性、所有權、租約


async def test_same_operation_id_with_different_parameters_is_a_conflict():
    fake = _FakeComfy()
    adapter = _adapter(fake)
    await adapter.submit(_conn(), _request("op-conflict", seed=1))
    with pytest.raises(WorkflowError) as exc:
        await adapter.submit(_conn(), _request("op-conflict", seed=1, prompt="完全不同的提示詞"))
    assert exc.value.code == "IDEMPOTENCY_CONFLICT" and len(fake.submitted) == 1


async def test_concurrent_submissions_of_one_operation_post_exactly_once():
    fake = _FakeComfy()
    adapter = _adapter(fake)
    original = adapter._existing_contract

    async def slow(client, prompt_id):  # 放大「先查詢再送出」的競態窗口
        result = await original(client, prompt_id)
        await asyncio.sleep(0.05)
        return result
    adapter._existing_contract = slow  # type: ignore[method-assign]
    results = await asyncio.gather(*[adapter.submit(_conn(), _request("op-race", seed=5)) for _ in range(5)])
    assert len(fake.submitted) == 1 and all(r.status == "succeeded" for r in results)


async def test_foreign_job_with_the_same_prompt_id_is_not_adopted():
    fake = _FakeComfy()
    adapter = _adapter(fake)
    pid = prompt_id_for("op-foreign")
    fake.history[pid] = {"prompt": [0, pid, {}, {"client_id": "other-app"}, []], "outputs": {},
                         "status": {"status_str": "success", "completed": True, "messages": []}}
    with pytest.raises(WorkflowError) as exc:
        await adapter.submit(_conn(), _request("op-foreign"))
    assert exc.value.code == "IDEMPOTENCY_FOREIGN_JOB" and fake.submitted == []


async def test_post_succeeded_but_response_lost_then_retry_tracks_the_original_job():
    fake = _FakeComfy()
    real = fake.handler
    state = {"dropped": False}

    def lossy(request: httpx.Request) -> httpx.Response:
        response = real(request)
        if request.url.path == "/prompt" and not state["dropped"]:
            state["dropped"] = True
            raise httpx.ReadTimeout("回應遺失", request=request)  # ComfyUI 已入列，但回應沒回來
        return response
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(lossy), poll_interval=0)
    with pytest.raises(httpx.ReadTimeout):  # RequestError：呼叫端保留 GPU Lease
        await adapter.submit(_conn(), _request("op-lost", seed=3))
    retried = await adapter.submit(_conn(), _request("op-lost", seed=3))
    assert len(fake.submitted) == 1 and retried.metadata["resubmitted"] is True and retried.status == "succeeded"


async def test_http_500_after_submit_is_unconfirmed_and_keeps_the_gpu_lease():
    """/history 回 500：工作可能仍在 GPU 執行，必須以 httpx.TransportError 回報（呼叫端不得釋放 Lease）。"""
    fake = _FakeComfy()
    real = fake.handler

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/history/") and fake.submitted:
            return httpx.Response(500, json={"error": "boom"})
        return real(request)
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(flaky), poll_interval=0)
    with pytest.raises(ComfyUIUnconfirmedError) as exc:
        await adapter.submit(_conn(), _request("op-500", seed=4))
    assert isinstance(exc.value, httpx.RequestError) and not isinstance(exc.value, RuntimeError)


async def test_prompt_rejected_by_comfyui_is_definitive_and_releases_the_lease():
    fake = _FakeComfy()
    real = fake.handler

    def reject(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/prompt":
            return httpx.Response(400, json={"error": {"type": "prompt_outputs_failed_validation"}, "node_errors": {}})
        return real(request)
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(reject), poll_interval=0)
    with pytest.raises(RuntimeError, match="COMFYUI_PROMPT_INVALID") as exc:
        await adapter.submit(_conn(), _request("op-400", seed=4))
    assert not isinstance(exc.value, httpx.RequestError)


async def test_history_lost_after_restart_is_reported_as_lost_not_hung_and_not_unconfirmed():
    """ComfyUI 重啟後 /api/jobs、/queue、/history 都沒有此工作：確認沒有在執行，才允許釋放租約。"""
    fake = _FakeComfy()
    real = fake.handler

    def restarted(request: httpx.Request) -> httpx.Response:
        response = real(request)
        if request.url.path == "/prompt":
            fake.jobs.clear()
            fake.history.clear()
        return response
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(restarted), poll_interval=0)
    with pytest.raises(RuntimeError, match="COMFYUI_JOB_LOST") as exc:
        await adapter.submit(_conn(), _request("op-gone", seed=8))
    assert not isinstance(exc.value, httpx.RequestError)


async def test_timeout_without_confirmed_cancel_keeps_the_lease():
    fake = _FakeComfy()
    real = fake.handler

    def stuck(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/prompt":
            body = real(request)
            pid = fake.submitted[-1]["prompt_id"]
            fake.history.pop(pid, None)  # 一直在執行
            return body
        if request.url.path.endswith("/cancel"):
            return httpx.Response(200, json={"cancelled": False})
        if request.url.path.startswith("/api/jobs/") and not request.url.path.endswith("/cancel"):
            pid = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"id": pid, "status": "in_progress"}) if fake.submitted else httpx.Response(404)
        if request.url.path == "/queue" and fake.submitted:
            pid = fake.submitted[-1]["prompt_id"]
            return httpx.Response(200, json={"queue_running": [[0, pid, {}, fake.extras[pid], []]], "queue_pending": []})
        return real(request)
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(stuck), poll_interval=0)
    with pytest.raises(httpx.ReadTimeout):
        await adapter.submit(_conn(), _request("op-stuck", seed=9, timeout=0.01))


async def test_cancel_accepts_an_operation_id_because_ark_cancels_with_it():
    """ark._localai_image_once 在 CancelledError 時以 operation_id 呼叫 cancel；必須對應到同一個 prompt_id。"""
    fake = _FakeComfy()
    adapter = _adapter(fake)
    pid = prompt_id_for("op-cancel-by-op")
    fake.jobs[pid] = {"id": pid, "status": "pending"}
    fake.extras[pid] = {"client_id": CLIENT_ID, "filmprint": TaskContract(prompt_id=pid, operation_id="op-cancel-by-op", workflow="w@1",
                                                                          template_sha256="x", output_type="image", output_nodes=("9",),
                                                                          fingerprint="f").to_extra()}
    result = await adapter.cancel(_conn(), "op-cancel-by-op")
    assert result.status == "cancelled" and fake.cancelled == [pid]
    assert resolve_prompt_id(pid) == pid and resolve_prompt_id("op-cancel-by-op") == pid


async def test_cancel_refuses_same_client_id_job_without_valid_contract():
    fake = _FakeComfy()
    adapter = _adapter(fake)
    pid = prompt_id_for("op-nocontract")
    fake.jobs[pid] = {"id": pid, "status": "pending"}
    fake.extras[pid] = {"client_id": CLIENT_ID}
    result = await adapter.cancel(_conn(), pid)
    assert result.error_code == "COMFYUI_JOB_NOT_OWNED" and fake.cancelled == []


def test_request_fingerprint_ignores_runtime_fields_but_not_semantics():
    base = dict(model_id="m", capability="image", options={"seed": 1})
    a = request_fingerprint(parameters={"prompt": "x", "timeout": 10}, **base)
    assert a == request_fingerprint(parameters={"prompt": "x", "timeout": 99}, **base)
    assert a != request_fingerprint(parameters={"prompt": "y", "timeout": 10}, **base)
    assert a != request_fingerprint(parameters={"prompt": "x"}, model_id="m", capability="image", options={"seed": 2})


async def test_conflict_against_a_still_running_job_keeps_the_lease():
    fake = _FakeComfy()
    adapter = _adapter(fake)
    pid = prompt_id_for("op-busy")
    fake.jobs[pid] = {"id": pid, "status": "in_progress"}
    other = request_fingerprint(model_id="minimax-h3-image", capability="image", parameters={"prompt": "舊的", "size": "1024x1024"}, options={})
    fake.extras[pid] = {"client_id": CLIENT_ID, "filmprint": TaskContract(prompt_id=pid, operation_id="op-busy", workflow="minimax-h3-image.t2i@1.0.0",
                                                                          template_sha256="x", output_type="image", output_nodes=("9",),
                                                                          fingerprint=other).to_extra()}
    real = fake.handler

    def running(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/queue":
            return httpx.Response(200, json={"queue_running": [[0, pid, {}, fake.extras[pid], []]], "queue_pending": []})
        return real(request)
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(running), poll_interval=0)
    with pytest.raises(ComfyUIUnconfirmedError):
        await adapter.submit(_conn(), _request("op-busy"))  # 參數與正在執行的不同
    assert fake.submitted == []
