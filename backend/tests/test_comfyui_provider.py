"""ComfyUIProviderAdapter（httpx.MockTransport）：冪等 prompt_id、不重送、只回傳宣告輸出、owned cancel、失敗傳遞。

不啟動 ComfyUI、不連資料庫。
"""
from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest

from app.services.comfyui.contract import TaskContract
from app.services.comfyui.graph import WorkflowError
from app.services.comfyui.options import generation_options
from app.services.comfyui.provider import CLIENT_ID, ComfyUIProviderAdapter, prompt_id_for
from app.services.provider_adapters import ProviderConnection, ProviderRequest
from tests.comfyui_fixtures import PDMD, _object_info


# ---------------------------------------------------------------- ProviderAdapter（MockTransport）


class _FakeComfy:
    """模擬 ComfyUI 0.45 的 /prompt、/api/jobs、/history、/queue、/upload/image、/api/jobs/{id}/cancel。"""

    def __init__(self, *, fail: str = ""):
        self.jobs: dict[str, dict] = {}
        self.history: dict[str, dict] = {}
        self.submitted: list[dict] = []
        self.cancelled: list[str] = []
        self.fail = fail
        self.foreign: str | None = None
        self.extras: dict[str, dict] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json={"system": {"comfyui_version": "0.45.0"}, "devices": []})
        if path == "/object_info":
            return httpx.Response(200, json=_object_info())
        if path == "/upload/image":
            return httpx.Response(200, json={"name": "pf_ref.png", "subfolder": "filmprint", "type": "input"})
        if path == "/prompt":
            body = json.loads(request.content)
            self.submitted.append(body)
            pid = body["prompt_id"]
            extra = {**(body.get("extra_data") or {}), "client_id": body["client_id"]}  # ComfyUI 會把 client_id 併入 extra_data
            self.extras[pid] = extra
            self.jobs[pid] = {"id": pid, "status": "pending"}
            if self.fail:
                self.history[pid] = {"prompt": [0, pid, {}, extra, []], "outputs": {},
                                     "status": {"status_str": "error", "completed": False,
                                                "messages": [["execution_error", {"node_type": "KSampler", "exception_message": self.fail}]]}}
            else:
                self.history[pid] = {"prompt": [0, pid, {}, extra, []],
                                     "outputs": {"9": {"images": [{"filename": "h3_t2i_00001_.png", "subfolder": "filmprint", "type": "output"}]},
                                                 "99": {"images": [{"filename": "temp.png", "subfolder": "", "type": "temp"}]}},
                                     "status": {"status_str": "success", "completed": True,
                                                "messages": [["execution_start", {"timestamp": 1000}], ["execution_success", {"timestamp": 3500}]]}}
            return httpx.Response(200, json={"prompt_id": pid, "number": len(self.submitted), "node_errors": {}})
        if path.startswith("/api/jobs/") and path.endswith("/cancel"):
            pid = path.split("/")[3]
            self.cancelled.append(pid)
            self.jobs.pop(pid, None)
            return httpx.Response(200, json={"cancelled": True})
        if path.startswith("/api/jobs/"):
            pid = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json=self.jobs[pid]) if pid in self.jobs else httpx.Response(404, json={"error": "Job not found"})
        if path.startswith("/history/"):
            pid = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={pid: self.history[pid]} if pid in self.history else {})
        if path == "/queue":
            running = [[0, self.foreign, {}, {"client_id": "someone-else"}, []]] if self.foreign else []
            pending = [[1, pid, {}, self.extras.get(pid, {"client_id": CLIENT_ID}), []] for pid, job in self.jobs.items()
                       if job["status"] == "pending" and pid not in self.history]
            return httpx.Response(200, json={"queue_running": running, "queue_pending": pending})
        return httpx.Response(404)


def _png(size: int = 8) -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (size, size), (200, 30, 30)).save(buffer, "PNG")
    return buffer.getvalue()


def _contract(pid: str, op: str, *, nodes=("9",), output_type="image") -> TaskContract:
    return TaskContract(prompt_id=pid, operation_id=op, workflow="minimax-h3-image.t2i@1.0.0", template_sha256="x",
                        output_type=output_type, output_nodes=tuple(nodes), fingerprint="f")


def _conn() -> ProviderConnection:
    return ProviderConnection(provider_id="localai-image", protocol="comfyui", api_format="comfyui",
                              base_url="http://127.0.0.1:8188", upstream_model="minimax-h3-image")


def _request(op: str = "op-1", **params) -> ProviderRequest:
    return ProviderRequest(operation_id=op, capability="image", model_id="minimax-h3-image", idempotency_key=op,
                           parameters={"prompt": "紅色紙船", "size": "1024x1024", **params})


async def test_provider_submits_once_with_deterministic_prompt_id_and_returns_only_declared_outputs():
    fake = _FakeComfy()
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)
    with generation_options({"seed": 99, "lora_selections": [{"lora": PDMD, "strength_model": 1.0}]}):
        first = await adapter.submit(_conn(), _request())
        second = await adapter.submit(_conn(), _request())  # 同一操作重試：不得重送
    assert len(fake.submitted) == 1
    body = fake.submitted[0]
    assert body["prompt_id"] == prompt_id_for("op-1") and body["client_id"] == CLIENT_ID
    assert body["prompt"]["7"]["inputs"]["seed"] == 99
    assert any(node["class_type"] == "LoraLoaderModelOnly" and node["inputs"]["lora_name"] == PDMD for node in body["prompt"].values())
    assert first.status == "succeeded" and second.metadata["resubmitted"] is True
    assets = first.result.assets
    assert len(assets) == 1 and "filename=h3_t2i_00001_.png" in assets[0].uri and "type=output" in assets[0].uri
    usage = first.result.usage
    assert usage["workflow"] == "minimax-h3-image.t2i@1.0.0" and usage["seed"] == 99 and usage["execution_ms"] == 2500
    assert usage["loras"][0]["lora"] == PDMD
    delivery = await adapter.deliver(_conn(), first.result)
    assert delivery.assets == assets


async def test_provider_rejects_incompatible_lora_before_any_submission():
    fake = _FakeComfy()
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)
    with generation_options({"lora_selections": [{"lora": "sdxl_style.safetensors"}]}), pytest.raises(WorkflowError) as exc:
        await adapter.submit(_conn(), _request("op-2"))
    assert exc.value.code == "LORA_COMPATIBILITY_UNVERIFIED" and fake.submitted == []


async def test_provider_execution_error_raises_runtime_error_for_lease_release():
    fake = _FakeComfy(fail="CUDA out of memory")
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)
    with pytest.raises(RuntimeError, match="COMFYUI_FAILED: KSampler: CUDA out of memory"):
        await adapter.submit(_conn(), _request("op-3"))


async def test_provider_edit_uploads_reference_and_uses_edit_template(tmp_path):
    fake = _FakeComfy()
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)
    (tmp_path / "generated").mkdir()
    (tmp_path / "generated" / "ref.png").write_bytes(_png())
    with patch("app.services.storage.STATIC_ROOT", tmp_path):
        result = await adapter.submit(_conn(), _request("op-4", reference_images=["/static/generated/ref.png"]))
    assert fake.submitted[0]["prompt"]["45"]["inputs"]["image"] == "filmprint/pf_ref.png"
    assert result.result.usage["workflow"] == "minimax-h3-image.edit@1.0.0"


async def test_cancel_only_targets_owned_prompt_ids():
    fake = _FakeComfy()
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)
    fake.foreign = "11111111-1111-4111-8111-111111111111"
    result = await adapter.cancel(_conn(), fake.foreign)
    assert result.error_code == "COMFYUI_JOB_NOT_OWNED" and fake.cancelled == []
    mine = prompt_id_for("op-5")
    fake.jobs[mine] = {"id": mine, "status": "pending"}
    fake.extras[mine] = {"client_id": CLIENT_ID, "filmprint": _contract(mine, "op-5").to_extra()}
    result = await adapter.cancel(_conn(), mine)
    assert result.status == "cancelled" and fake.cancelled == [mine]
    missing = await adapter.cancel(_conn(), prompt_id_for("never"))
    assert missing.error_code == "COMFYUI_JOB_NOT_FOUND"


async def test_probe_reports_ready_only_with_compatible_template():
    fake = _FakeComfy()
    adapter = ComfyUIProviderAdapter(transport=httpx.MockTransport(fake.handler), poll_interval=0)
    probe = await adapter.probe(_conn())
    assert probe.reachable and probe.readiness_state == "READY" and probe.model_found
    other = ProviderConnection(provider_id="localai-image", protocol="comfyui", api_format="comfyui",
                               base_url="http://127.0.0.1:8189", upstream_model="unknown-model")
    probe = await adapter.probe(other)
    assert probe.model_found is False and probe.error_code == "WORKFLOW_REQUIRED"
