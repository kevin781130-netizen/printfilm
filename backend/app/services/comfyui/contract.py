"""ComfyUI 任務契約：每個 TaskRun 在提交當下固定 Workflow 版本、輸出類型與合法輸出節點，之後的
Poll、重試、恢復與 Deliver 全部使用同一份契約，而不是重新挑選 Template。

契約隨 prompt 一起寫進 ComfyUI 的 `extra_data.filmprint`（ComfyUI 會在佇列與 history 保留它），並以平台
SECRET_KEY 簽章：
- 不是 PRINTFILM 提交的工作（沒有契約或簽章不符）不會被 Poll／Cancel／Deliver 當成自己的工作。
- 契約內容被改動（例如換掉輸出節點）時簽章失效，拒絕交付。
- 契約不含任何使用者資料、路徑或憑證。

`fingerprint` 是請求內容的正規化雜湊（不含系統產生的隨機 seed），用來偵測「同一個 operation_id 帶了不同參數」。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from typing import Any

PROMPT_ID_NAMESPACE = uuid.UUID("0f6b2a52-6c1d-5f6e-9a51-3f5c1f0e7a11")
CONTRACT_VERSION = 1
CLIENT_ID = "filmprint-printfilm"


def prompt_id_for(key: str) -> str:
    """同一個 PRINTFILM 操作永遠對應同一個 ComfyUI prompt_id（小寫連字號 UUID）。"""
    return str(uuid.uuid5(PROMPT_ID_NAMESPACE, key))


def resolve_prompt_id(value: str) -> str:
    """接受 prompt_id（UUID）或 operation／idempotency key；呼叫端（取消流程）可能只持有後者。"""
    text = str(value or "").strip()
    try:
        return str(uuid.UUID(text))
    except ValueError:
        return prompt_id_for(text)


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")


def template_digest(template_data: dict[str, Any]) -> str:
    """Template 全文的 SHA-256；同一個 workflow_id@version 的內容被改動就會不同。"""
    return hashlib.sha256(canonical_json(template_data)).hexdigest()


def request_fingerprint(*, model_id: str, capability: str, parameters: dict[str, Any], options: dict[str, Any]) -> str:
    """請求語意的雜湊：排除逾時等執行期欄位與（未指定時）隨機 seed。"""
    ignored = {"timeout", "wait"}
    body = {"model": model_id, "capability": capability,
            "parameters": {k: v for k, v in sorted(parameters.items()) if k not in ignored},
            "options": {k: v for k, v in sorted(options.items())}}
    return hashlib.sha256(canonical_json(body)).hexdigest()


@dataclass(frozen=True)
class TaskContract:
    prompt_id: str
    operation_id: str
    workflow: str  # workflow_id@version
    template_sha256: str
    output_type: str
    output_nodes: tuple[str, ...]
    fingerprint: str

    def payload(self) -> dict[str, Any]:
        return {"v": CONTRACT_VERSION, "prompt_id": self.prompt_id, "operation_id": self.operation_id, "workflow": self.workflow,
                "template_sha256": self.template_sha256, "output_type": self.output_type,
                "output_nodes": list(self.output_nodes), "fingerprint": self.fingerprint}

    def to_extra(self) -> dict[str, Any]:
        """寫入 extra_data.filmprint 的內容（含簽章）。"""
        return {**self.payload(), "sig": _sign(self.payload())}


def _secret() -> bytes:
    from app.config import get_settings

    return ("filmprint-comfyui-contract:" + str(get_settings().secret_key)).encode("utf-8")


def _sign(payload: dict[str, Any]) -> str:
    return hmac.new(_secret(), canonical_json(payload), hashlib.sha256).hexdigest()


def read_contract(extra: Any, *, prompt_id: str | None = None) -> TaskContract | None:
    """從 ComfyUI 的 extra_data 取出並驗證契約；任何不符都回傳 None（視為不是 PRINTFILM 的工作）。"""
    if not isinstance(extra, dict) or extra.get("client_id") != CLIENT_ID:
        return None
    raw = extra.get("filmprint")
    if not isinstance(raw, dict) or raw.get("v") != CONTRACT_VERSION:
        return None
    payload = {k: v for k, v in raw.items() if k != "sig"}
    if not hmac.compare_digest(str(raw.get("sig") or ""), _sign(payload)):
        return None
    try:
        contract = TaskContract(prompt_id=str(payload["prompt_id"]), operation_id=str(payload["operation_id"]),
                                workflow=str(payload["workflow"]), template_sha256=str(payload["template_sha256"]),
                                output_type=str(payload["output_type"]),
                                output_nodes=tuple(str(n) for n in payload["output_nodes"]), fingerprint=str(payload["fingerprint"]))
    except (KeyError, TypeError):
        return None
    if prompt_id is not None and contract.prompt_id != prompt_id:
        return None
    return contract
