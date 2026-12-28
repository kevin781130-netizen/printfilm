"""Workflow Registry：版本化的 ComfyUI Workflow Template。

- 內建 Template 在 `comfyui/templates/*.json`；額外目錄由 `FILMPRINT_COMFYUI_WORKFLOW_DIRS`（`;` 分隔）提供。
- 鍵為 `workflow_id@version`，同 ID 取最新版本；任務送出時記錄確切版本。
- 以 Engine Manifest 的 served_model_id（例如 `minimax-h3-image`）對應模型，不另建模型資料庫。
- 相容性以實際 `/object_info` 判斷：節點、必要模型、LoRA Loader 是否存在；不以檔名猜架構。
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .graph import combo_options, validate_prompt_against_object_info
from .workflow_graph_convert import graph_to_template

logger = logging.getLogger(__name__)

BUILTIN_DIR = Path(__file__).with_name("templates")
TASK_CATEGORIES = frozenset({"text_to_image", "image_to_image", "image_edit", "text_to_video", "image_to_video"})
OUTPUT_TYPES = frozenset({"image", "video"})
VERIFICATION_STATES = frozenset({"UNVERIFIED", "COMPATIBLE", "INFERENCE_VERIFIED"})


class WorkflowRegistryError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class WorkflowTemplate:
    """一份已驗證結構的 Template（資料本身仍是 dict，套用時深拷貝）。"""

    data: dict[str, Any]
    source: str
    enabled: bool = True  # False：不參與新任務的自動選擇，但已鎖定此版本的任務仍可依精確版本取回
    status: str = "BUILTIN"  # BUILTIN／APPROVED（管理員匯入並審核）

    @property
    def workflow_id(self) -> str:
        return str(self.data["workflow_id"])

    @property
    def version(self) -> str:
        return str(self.data["version"])

    @property
    def key(self) -> str:
        return f"{self.workflow_id}@{self.version}"

    @property
    def task_category(self) -> str:
        return str(self.data["task_category"])

    @property
    def output_type(self) -> str:
        return str(self.data["output_type"])

    @property
    def served_model_ids(self) -> list[str]:
        return [str(item) for item in self.data.get("served_model_ids") or []]

    def required_nodes(self) -> list[str]:
        return sorted({str(node.get("class_type")) for node in self.data["prompt"].values()})

    def public(self) -> dict[str, Any]:
        """給前端／管理端的描述（不含 API Prompt 內容與任何本機路徑）。"""
        data = self.data
        return {
            "key": self.key, "workflow_id": self.workflow_id, "version": self.version, "name": data.get("name") or self.workflow_id,
            "runtime": data.get("runtime"), "task_category": self.task_category, "output_type": self.output_type,
            "model_family": data.get("model_family"), "served_model_ids": self.served_model_ids,
            "required_nodes": self.required_nodes(),
            "required_models": [{k: v for k, v in item.items() if k in {"role", "folder", "input"}} | {"name": self.model_name(item)}
                                for item in data.get("required_models") or []],
            "parameters": {name: {k: v for k, v in spec.items() if k != "targets"} for name, spec in (data.get("parameters") or {}).items()},
            "reference_media": [{k: v for k, v in slot.items() if k in {"param", "required", "label"}} for slot in data.get("reference_media") or []],
            "lora_anchors": [{"id": a.get("id"), "kind": a.get("kind"), "label": a.get("label")} for a in data.get("lora_anchors") or []],
            "lora_policy": data.get("lora_policy") or {"mode": "declared", "compatible_loras": []},
            "verification": data.get("verification") or {"status": "UNVERIFIED"}, "source": self.source,
        }

    def model_name(self, item: dict[str, Any]) -> str:
        node = self.data["prompt"].get(str(item.get("node"))) or {}
        return str((node.get("inputs") or {}).get(str(item.get("input"))) or "")


def _check_template(raw: Any, source: str) -> WorkflowTemplate:
    if not isinstance(raw, dict):
        raise WorkflowRegistryError("TEMPLATE_INVALID", "Template 必須是 JSON 物件")
    for key in ("workflow_id", "version", "runtime", "task_category", "output_type", "prompt"):
        if key not in raw:
            raise WorkflowRegistryError("TEMPLATE_INVALID", f"Template 缺少欄位 {key}")
    if raw["runtime"] != "comfyui":
        raise WorkflowRegistryError("TEMPLATE_INVALID", "目前只支援 runtime=comfyui 的 Template")
    if raw["task_category"] not in TASK_CATEGORIES or raw["output_type"] not in OUTPUT_TYPES:
        raise WorkflowRegistryError("TEMPLATE_INVALID", "task_category 或 output_type 不在支援清單")
    prompt = raw["prompt"]
    if not isinstance(prompt, dict) or not prompt or not all(isinstance(v, dict) and v.get("class_type") for v in prompt.values()):
        raise WorkflowRegistryError("TEMPLATE_INVALID", "prompt 必須是 ComfyUI API Prompt（每個節點含 class_type）")
    ids = set(prompt)
    for name, spec in (raw.get("parameters") or {}).items():
        for target in spec.get("targets") or []:
            if not (isinstance(target, list) and len(target) == 2 and str(target[0]) in ids):
                raise WorkflowRegistryError("TEMPLATE_INVALID", f"參數 {name} 的錨點節點不存在")
    for slot in raw.get("reference_media") or []:
        if str(slot.get("node")) not in ids:
            raise WorkflowRegistryError("TEMPLATE_INVALID", "參考媒體錨點節點不存在")
    for anchor in raw.get("lora_anchors") or []:
        if anchor.get("kind") not in {"model_only", "model_clip"} or str((anchor.get("model") or [None])[0]) not in ids:
            raise WorkflowRegistryError("TEMPLATE_INVALID", "LoRA 錨點類型或節點不正確")
    for out in raw.get("outputs") or []:
        if str(out.get("node")) not in ids:
            raise WorkflowRegistryError("TEMPLATE_INVALID", "輸出節點不存在")
    status = (raw.get("verification") or {}).get("status", "UNVERIFIED")
    if status not in VERIFICATION_STATES:
        raise WorkflowRegistryError("TEMPLATE_INVALID", "verification.status 不合法")
    return WorkflowTemplate(data=raw, source=source)


def _version_key(version: str) -> tuple:
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in version.replace("-", ".").split("."))


class WorkflowRegistry:
    def __init__(self) -> None:
        self._templates: dict[str, WorkflowTemplate] = {}
        self.issues: list[dict[str, str]] = []

    def register(self, template: WorkflowTemplate) -> None:
        if template.key in self._templates:
            raise WorkflowRegistryError("TEMPLATE_DUPLICATE", f"Template 已存在：{template.key}")
        self._templates[template.key] = template

    def load_dir(self, directory: Path, *, source: str) -> None:
        if not directory.is_dir():
            return
        for path in sorted(directory.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                # H3 S3b-2: a ComfyUI UI graph (nodes/links, no workflow_id) is converted to a
                # Template first; anything underivable fails closed into issues (never guessed).
                if isinstance(raw, dict) and "workflow_id" not in raw \
                        and isinstance(raw.get("nodes"), list) and isinstance(raw.get("links"), list):
                    raw = graph_to_template(raw, filename=path.name, declared={})
                self.register(_check_template(raw, source))
            except (OSError, ValueError) as exc:
                self.issues.append({"file": path.name, "error": str(exc)[:300]})
                logger.warning("ComfyUI workflow template skipped: %s (%s)", path.name, type(exc).__name__)

    def templates(self) -> list[WorkflowTemplate]:
        """所有已登錄版本（含停用）；管理列表與精確版本取回使用。"""
        return sorted(self._templates.values(), key=lambda t: (t.workflow_id, _version_key(t.version)))

    def active_templates(self) -> list[WorkflowTemplate]:
        """可用於新任務的版本：已啟用。探測、能力判斷與自動選擇一律使用這份清單。"""
        return [t for t in self.templates() if t.enabled]

    def replace_persisted(self, templates: list[WorkflowTemplate]) -> None:
        """以資料庫內容取代「管理員匯入」的那一批（內建與目錄載入的不動）。"""
        for key in [k for k, t in self._templates.items() if t.status == "APPROVED"]:
            del self._templates[key]
        for template in templates:
            self._templates.setdefault(template.key, template)

    def get(self, workflow_id: str, version: str | None = None) -> WorkflowTemplate:
        if version:
            found = self._templates.get(f"{workflow_id}@{version}")  # 精確版本：不論啟用與否（任務鎖定版本後仍可重試）
        else:
            candidates = [t for t in self._templates.values() if t.workflow_id == workflow_id and t.enabled]
            found = max(candidates, key=lambda t: _version_key(t.version)) if candidates else None
        if found is None:
            raise WorkflowRegistryError("WORKFLOW_REQUIRED", f"找不到 Workflow Template：{workflow_id}")
        return found

    def select(self, served_model_id: str, *, output_type: str, has_reference: bool, workflow_id: str | None = None) -> WorkflowTemplate:
        """依模型與是否有參考媒體選 Template；明確指定 workflow_id 時必須相符，否則 WORKFLOW_REQUIRED。"""
        if workflow_id:
            pinned_id, _, pinned_version = str(workflow_id).partition("@")  # 允許 "id@version" 精確鎖定
            template = self.get(pinned_id, pinned_version or None)
            if served_model_id not in template.served_model_ids or template.output_type != output_type:
                raise WorkflowRegistryError("WORKFLOW_MODEL_MISMATCH", "指定的 Workflow 不適用於此模型或輸出類型")
            return template
        wanted = ({"image_edit", "image_to_image"} if has_reference else {"text_to_image"}) if output_type == "image" \
            else ({"image_to_video"} if has_reference else {"text_to_video"})
        latest: dict[str, WorkflowTemplate] = {}
        for template in self.active_templates():
            if served_model_id in template.served_model_ids and template.output_type == output_type and template.task_category in wanted:
                latest[template.workflow_id] = template
        if not latest:
            mode = "參考圖" if has_reference else "純文字"
            raise WorkflowRegistryError("WORKFLOW_REQUIRED", f"模型 {served_model_id} 沒有可用的{mode}{'圖片' if output_type == 'image' else '影片'} Workflow")
        return sorted(latest.values(), key=lambda t: t.workflow_id)[0]


def compatibility(template: WorkflowTemplate, object_info: dict[str, Any] | None) -> dict[str, Any]:
    """以目前 ComfyUI 的 object_info 判斷 Template 能否執行：COMPATIBLE／MISSING_DEPENDENCY／NOT_CHECKED。"""
    if not object_info:
        return {"status": "NOT_CHECKED", "problems": [], "available_loras": []}
    model_nodes = {str(item.get("node")) for item in template.data.get("required_models") or []}
    problems = [p for p in validate_prompt_against_object_info(template.data["prompt"], object_info)
                if not (p["code"] == "VALUE_NOT_AVAILABLE" and "LoadImage" in p["message"])]
    for problem in problems:
        if problem["code"] == "VALUE_NOT_AVAILABLE" and problem["node"] in model_nodes:
            problem["code"] = "MISSING_MODEL"  # 權重不在 ComfyUI 的模型清單 = 缺少依賴
    for item in template.data.get("required_models") or []:
        node = template.data["prompt"].get(str(item.get("node"))) or {}
        spec = object_info.get(node.get("class_type")) or {}
        inputs = (spec.get("input") or {})
        options = combo_options((inputs.get("required") or {}).get(item.get("input")) or (inputs.get("optional") or {}).get(item.get("input")))
        name = template.model_name(item)
        if options is not None and name not in options and not any(p["node"] == str(item.get("node")) for p in problems):
            problems.append({"code": "MISSING_MODEL", "node": str(item.get("node")), "message": f"缺少模型 {name}"})
    available_loras: list[str] = []
    anchors = template.data.get("lora_anchors") or []
    for anchor in anchors:
        loader = "LoraLoaderModelOnly" if anchor.get("kind") == "model_only" else "LoraLoader"
        spec = object_info.get(loader)
        if spec is None:
            problems.append({"code": "MISSING_NODE", "node": "lora", "message": f"ComfyUI 沒有 {loader}，無法注入 LoRA"})
            continue
        options = combo_options(((spec.get("input") or {}).get("required") or {}).get("lora_name")) or []
        available_loras = sorted(set(available_loras) | {str(o) for o in options})
    missing = [p for p in problems if p["code"] in {"MISSING_NODE", "MISSING_MODEL", "DYNAMIC_INPUT_UNSUPPORTED", "MISSING_INPUT", "DANGLING_LINK"}]
    return {"status": "MISSING_DEPENDENCY" if missing else ("INCOMPATIBLE" if problems else "COMPATIBLE"),
            "problems": problems, "available_loras": available_loras}


_REGISTRY: WorkflowRegistry | None = None


def get_workflow_registry() -> WorkflowRegistry:
    """全站唯一 Workflow Registry（內建 + 設定的額外目錄）。"""
    global _REGISTRY
    if _REGISTRY is None:
        registry = WorkflowRegistry()
        registry.load_dir(BUILTIN_DIR, source="builtin")
        for raw in (os.environ.get("FILMPRINT_COMFYUI_WORKFLOW_DIRS") or "").split(";"):
            if raw.strip():
                registry.load_dir(Path(raw.strip()), source="configured")
        _REGISTRY = registry
    return _REGISTRY


def template_from_row(row: Any) -> WorkflowTemplate:
    """資料庫列 → Template（內容雜湊與保存時不符就丟棄，避免被竄改的資料進入 Registry）。"""
    from .contract import template_digest

    template = _check_template(row.data, "imported")
    if row.template_sha256 and template_digest(row.data) != row.template_sha256:
        raise WorkflowRegistryError("TEMPLATE_TAMPERED", f"Template {row.workflow_id}@{row.version} 內容與審核時的雜湊不符")
    return WorkflowTemplate(data=template.data, source="imported", enabled=bool(row.enabled and row.status == "APPROVED"), status="APPROVED")


async def reload_persisted_templates(db: Any) -> int:
    """從資料庫載入已審核通過的 Template（啟動與每次管理操作後呼叫）；回傳載入數量。"""
    from sqlalchemy import select

    from app.models_engines import ComfyWorkflowTemplateRow

    rows = (await db.execute(select(ComfyWorkflowTemplateRow).where(ComfyWorkflowTemplateRow.status == "APPROVED"))).scalars().all()
    loaded: list[WorkflowTemplate] = []
    for row in rows:
        try:
            loaded.append(template_from_row(row))
        except (WorkflowRegistryError, ValueError, KeyError) as exc:
            logger.warning("persisted workflow skipped: %s@%s (%s)", row.workflow_id, row.version, type(exc).__name__)
    get_workflow_registry().replace_persisted(loaded)
    return len(loaded)


def reset_workflow_registry() -> None:
    global _REGISTRY
    _REGISTRY = None
