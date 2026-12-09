"""管理員匯入 Workflow 的持久化與審核流程（沿用既有 Workflow Registry，不另建平行系統）。

流程：匯入（PENDING_REVIEW）→ 依賴與節點信任檢查 → 管理員核准（APPROVED，需 Runtime 在線以即時檢查）→ 啟用／停用。
版本不可變：內容寫入後不再修改，變更一律新版本；舊版本永遠保留。Registry 只會自動選擇「已核准且啟用」的版本，
已鎖定某版本的任務仍可依精確版本取回（見 WorkflowRegistry.get）。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_engines import ComfyWorkflowTemplateRow

from .contract import canonical_json, template_digest
from .graph import validate_prompt_against_object_info
from .trust import check_node_trust, trusted_custom_nodes
from .workflow_registry import (
    OUTPUT_TYPES,
    TASK_CATEGORIES,
    WorkflowRegistryError,
    _check_template,
    _version_key,
    get_workflow_registry,
    reload_persisted_templates,
)

MAX_PROMPT_BYTES = 2 * 1024 * 1024
MAX_NODES = 400
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
_VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
_ALLOWED_PARAM_TYPES = {"string", "int", "float", "enum", "seed"}


class WorkflowStoreError(ValueError):
    def __init__(self, code: str, message: str, *, status_code: int = 400, detail: Any = None):
        self.code = code
        self.status_code = status_code
        self.detail = detail
        super().__init__(message)


def _is_link(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and isinstance(value[0], str) and isinstance(value[1], int)


def build_template(body: dict[str, Any], version: str) -> dict[str, Any]:
    """把管理員的映射（錨點、模型、LoRA、輸出）組成 Template；只複製已知欄位，其餘一律丟棄。"""
    workflow_id = str(body.get("workflow_id") or "").strip()
    if not _ID_RE.fullmatch(workflow_id):
        raise WorkflowStoreError("WORKFLOW_ID_INVALID", "Workflow ID 只能使用小寫英數與 . _ -，長度 3～64")
    mapping = body.get("mapping") or {}
    if not isinstance(mapping, dict):
        raise WorkflowStoreError("MAPPING_INVALID", "mapping 必須是物件")
    prompt = body.get("prompt")
    if not isinstance(prompt, dict) or not prompt:
        raise WorkflowStoreError("PROMPT_INVALID", "缺少 API Prompt")
    if len(prompt) > MAX_NODES or len(canonical_json(prompt)) > MAX_PROMPT_BYTES:
        raise WorkflowStoreError("PROMPT_TOO_LARGE", f"Workflow 超過上限（{MAX_NODES} 個節點／2 MiB）")
    parameters: dict[str, Any] = {}
    for name, spec in (mapping.get("parameters") or {}).items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", str(name)) or not isinstance(spec, dict) or spec.get("type") not in _ALLOWED_PARAM_TYPES:
            raise WorkflowStoreError("MAPPING_INVALID", f"參數 {str(name)[:40]!r} 的名稱或型別不合法")
        keep = {k: spec[k] for k in ("type", "label", "required", "default", "min", "max", "multiple_of", "choices", "max_length", "advanced")
                if k in spec}
        keep["targets"] = [[str(t[0]), str(t[1])] for t in spec.get("targets") or [] if isinstance(t, (list, tuple)) and len(t) == 2]
        parameters[str(name)] = keep
    data = {
        "schema_version": 1, "workflow_id": workflow_id, "version": version,
        "name": str(body.get("name") or workflow_id)[:120], "runtime": "comfyui",
        "task_category": mapping.get("task_category"), "output_type": mapping.get("output_type"),
        "model_family": str(mapping.get("model_family") or "")[:80],
        "served_model_ids": [str(i)[:120] for i in mapping.get("served_model_ids") or []][:16],
        "source": f"管理員匯入（{body.get('import_format') or 'api'}）",
        "required_models": [{k: str(v) for k, v in item.items() if k in {"node", "input", "role", "folder"}} for item in mapping.get("required_models") or []][:16],
        "parameters": parameters,
        "reference_media": [{k: item[k] for k in ("param", "node", "input", "required", "label") if k in item} for item in mapping.get("reference_media") or []][:16],
        "lora_anchors": [{k: item[k] for k in ("id", "kind", "model", "clip", "label") if k in item} for item in mapping.get("lora_anchors") or []][:4],
        "lora_policy": {"mode": "declared", "compatible_loras": [str(n)[:255] for n in (mapping.get("lora_policy") or {}).get("compatible_loras") or []][:64]},
        "outputs": [{"node": str(item.get("node")), "kind": str(item.get("kind") or mapping.get("output_type"))} for item in mapping.get("outputs") or []][:8],
        "verification": {"status": "UNVERIFIED"},
        "prompt": prompt,
    }
    if data["task_category"] not in TASK_CATEGORIES or data["output_type"] not in OUTPUT_TYPES:
        raise WorkflowStoreError("MAPPING_INVALID", "task_category 或 output_type 不在支援清單")
    if not data["served_model_ids"]:
        raise WorkflowStoreError("MAPPING_INVALID", "至少需要一個 served_model_id（對應的本機模型）")
    if not data["outputs"]:
        raise WorkflowStoreError("MAPPING_INVALID", "必須選擇至少一個輸出節點")
    if not data["required_models"]:
        raise WorkflowStoreError("MAPPING_INVALID", "必須標示至少一個必要模型（用於依賴檢查與模型庫狀態）")
    if "prompt" in parameters and not parameters["prompt"].get("targets"):
        raise WorkflowStoreError("MAPPING_INVALID", "提示詞參數沒有指定錨點")
    # 錨點必須指向「存在、非連線」的純量輸入；不猜測、不覆寫連線
    for name, spec in parameters.items():
        for node_id, input_name in spec["targets"]:
            node = prompt.get(node_id)
            if not isinstance(node, dict) or input_name not in (node.get("inputs") or {}) or _is_link(node["inputs"][input_name]):
                raise WorkflowStoreError("ANCHOR_INVALID", f"參數 {name} 的錨點 {node_id}.{input_name} 不存在或是連線")
    for item in data["required_models"]:
        node = prompt.get(item.get("node"))
        if not isinstance(node, dict) or _is_link((node.get("inputs") or {}).get(item.get("input"))) or item.get("input") not in (node.get("inputs") or {}):
            raise WorkflowStoreError("ANCHOR_INVALID", f"必要模型 {item.get('node')}.{item.get('input')} 不存在或是連線")
    for slot in data["reference_media"]:
        node = prompt.get(str(slot.get("node")))
        if not isinstance(node, dict) or node.get("class_type") != "LoadImage":
            raise WorkflowStoreError("ANCHOR_INVALID", "參考媒體錨點必須是 LoadImage 節點")
        slot["node"] = str(slot["node"])
    return data


def inspect_template(data: dict[str, Any], object_info: dict[str, Any] | None) -> dict[str, Any]:
    """依賴與信任檢查報告；object_info 為 None（Runtime 離線）時 checked=False，不能核准。"""
    if not object_info:
        return {"checked": False, "problems": [], "trusted_custom_nodes": sorted(trusted_custom_nodes())}
    problems = [p for p in validate_prompt_against_object_info(data["prompt"], object_info)
                if not (p["code"] == "VALUE_NOT_AVAILABLE" and "LoadImage" in p["message"])]
    problems += check_node_trust(data["prompt"], object_info)
    for out in data.get("outputs") or []:
        cls = (data["prompt"].get(out["node"]) or {}).get("class_type")
        spec = object_info.get(cls) or {}
        if cls and spec and not spec.get("output_node"):
            problems.append({"code": "OUTPUT_NODE_INVALID", "node": out["node"], "message": f"{cls} 不是輸出節點"})
    return {"checked": True, "problems": problems[:50], "trusted_custom_nodes": sorted(trusted_custom_nodes()),
            "node_count": len(data["prompt"])}


async def _existing_versions(db: AsyncSession, workflow_id: str) -> list[str]:
    rows = (await db.execute(select(ComfyWorkflowTemplateRow.version).where(ComfyWorkflowTemplateRow.workflow_id == workflow_id))).scalars().all()
    builtin = [t.version for t in get_workflow_registry().templates() if t.workflow_id == workflow_id and t.status == "BUILTIN"]
    return [*rows, *builtin]


def _next_version(existing: list[str]) -> str:
    if not existing:
        return "1.0.0"
    latest = max(existing, key=_version_key)
    parts = latest.split(".")
    return ".".join([*parts[:-1], str(int(parts[-1]) + 1)]) if parts[-1].isdigit() else "1.0.0"


async def import_template(db: AsyncSession, body: dict[str, Any], object_info: dict[str, Any] | None, *, actor_id: int | None) -> ComfyWorkflowTemplateRow:
    workflow_id = str(body.get("workflow_id") or "").strip()
    registry = get_workflow_registry()
    if any(t.workflow_id == workflow_id and t.status == "BUILTIN" for t in registry.templates()):
        raise WorkflowStoreError("WORKFLOW_ID_RESERVED", "此 Workflow ID 屬於內建 Template，請使用新的 ID", status_code=409)
    existing = await _existing_versions(db, workflow_id)
    version = str(body.get("version") or "").strip() or _next_version(existing)
    if not _VERSION_RE.fullmatch(version):
        raise WorkflowStoreError("VERSION_INVALID", "版本必須是 x.y.z")
    if version in existing:
        raise WorkflowStoreError("VERSION_EXISTS", f"{workflow_id}@{version} 已存在；版本不可覆寫，請使用新版本", status_code=409)
    data = build_template(body, version)
    try:
        _check_template(data, "imported")
    except WorkflowRegistryError as exc:
        raise WorkflowStoreError(exc.code, str(exc)) from None
    report = inspect_template(data, object_info)
    if report["problems"]:
        raise WorkflowStoreError("WORKFLOW_CHECK_FAILED", "Workflow 未通過依賴或節點信任檢查", status_code=422, detail=report["problems"])
    fmt = "litegraph" if body.get("import_format") == "litegraph" else "api"
    row = ComfyWorkflowTemplateRow(workflow_id=workflow_id, version=version, status="PENDING_REVIEW", enabled=False, data=data,
                                   template_sha256=template_digest(data), import_format=fmt,
                                   import_report={**report, "checked_at": datetime.now().astimezone().isoformat()}, imported_by=actor_id)
    db.add(row)
    await db.flush()
    return row


async def get_row(db: AsyncSession, workflow_id: str, version: str) -> ComfyWorkflowTemplateRow:
    row = (await db.execute(select(ComfyWorkflowTemplateRow).where(ComfyWorkflowTemplateRow.workflow_id == workflow_id,
                                                                    ComfyWorkflowTemplateRow.version == version).with_for_update())).scalar_one_or_none()
    if row is None:
        raise WorkflowStoreError("WORKFLOW_NOT_FOUND", "找不到此 Workflow 版本", status_code=404)
    return row


async def approve(db: AsyncSession, workflow_id: str, version: str, object_info: dict[str, Any] | None, *, actor_id: int | None,
                  note: str = "", enable: bool = True) -> ComfyWorkflowTemplateRow:
    row = await get_row(db, workflow_id, version)
    if row.status != "PENDING_REVIEW":
        raise WorkflowStoreError("WORKFLOW_STATE_INVALID", f"狀態為 {row.status}，無法核准", status_code=409)
    if template_digest(row.data) != row.template_sha256:
        raise WorkflowStoreError("TEMPLATE_TAMPERED", "Template 內容與匯入時的雜湊不符，拒絕核准", status_code=409)
    report = inspect_template(row.data, object_info)
    if not report["checked"]:
        raise WorkflowStoreError("RUNTIME_OFFLINE", "核准需要即時的依賴與節點信任檢查：請先啟動 ComfyUI 再核准", status_code=409)
    if report["problems"]:
        raise WorkflowStoreError("WORKFLOW_CHECK_FAILED", "Workflow 未通過依賴或節點信任檢查", status_code=422, detail=report["problems"])
    row.status, row.enabled = "APPROVED", bool(enable)
    row.reviewed_by, row.reviewed_at, row.review_note = actor_id, datetime.now().astimezone(), note[:500]
    row.import_report = {**(row.import_report or {}), "approval_check": {**report, "checked_at": datetime.now().astimezone().isoformat()}}
    await db.flush()
    await reload_persisted_templates(db)
    return row


async def reject(db: AsyncSession, workflow_id: str, version: str, *, actor_id: int | None, note: str = "") -> ComfyWorkflowTemplateRow:
    row = await get_row(db, workflow_id, version)
    if row.status != "PENDING_REVIEW":
        raise WorkflowStoreError("WORKFLOW_STATE_INVALID", f"狀態為 {row.status}，無法拒絕", status_code=409)
    row.status, row.enabled, row.reviewed_by, row.reviewed_at, row.review_note = "REJECTED", False, actor_id, datetime.now().astimezone(), note[:500]
    await db.flush()
    return row


async def set_enabled(db: AsyncSession, workflow_id: str, version: str, enabled: bool) -> ComfyWorkflowTemplateRow:
    row = await get_row(db, workflow_id, version)
    if row.status != "APPROVED":
        raise WorkflowStoreError("WORKFLOW_STATE_INVALID", "只有已核准的版本可以啟用或停用", status_code=409)
    row.enabled = bool(enabled)
    await db.flush()
    await reload_persisted_templates(db)
    return row


def row_summary(row: ComfyWorkflowTemplateRow, *, with_prompt: bool = False) -> dict[str, Any]:
    data = row.data or {}
    out = {"key": f"{row.workflow_id}@{row.version}", "workflow_id": row.workflow_id, "version": row.version, "name": data.get("name"),
           "status": row.status, "enabled": bool(row.enabled), "task_category": data.get("task_category"), "output_type": data.get("output_type"),
           "served_model_ids": data.get("served_model_ids"), "import_format": row.import_format, "template_sha256": row.template_sha256,
           "parameters": {n: {k: v for k, v in s.items() if k != "targets"} for n, s in (data.get("parameters") or {}).items()},
           "lora_policy": data.get("lora_policy"), "outputs": data.get("outputs"), "required_models": data.get("required_models"),
           "import_report": row.import_report, "review_note": row.review_note, "imported_by": row.imported_by, "reviewed_by": row.reviewed_by,
           "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None, "created_at": row.created_at.isoformat() if row.created_at else None,
           "source": "imported"}
    if with_prompt:
        out["prompt"] = data.get("prompt")
    return out
