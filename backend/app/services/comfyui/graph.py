"""Workflow Template 套用：把 PRINTFILM 參數寫入 API Prompt 的明確錨點，並在 LoRA 錨點注入 Loader 鏈。

原則（fail closed）：
- 只寫入 Template 宣告的 (node, input) 目標；不猜測節點、不虛構連線、不刪除節點。
- LoRA 只在 Template 宣告的錨點注入，Loader 類型由錨點決定（LoraLoaderModelOnly／LoraLoader）。
- 套用後再以 object_info 驗證：節點存在、必要輸入齊全、連線指向存在的節點與輸出槽、列舉值合法。
"""
from __future__ import annotations

import copy
import math
import re
import secrets
from dataclasses import dataclass, field
from typing import Any

MAX_SEED = 2**53 - 1
MAX_LORAS = 8
_SIZE_RE = re.compile(r"^\s*(\d{2,5})\s*[xX*×]\s*(\d{2,5})\s*$")
_LORA_NAME_RE = re.compile(r"^[^\x00-\x1f<>:\"|?*]{1,255}$")
LORA_LOADERS = {"model_only": "LoraLoaderModelOnly", "model_clip": "LoraLoader"}


class WorkflowError(ValueError):
    """Template 無法套用；code 為穩定錯誤碼。"""

    def __init__(self, code: str, message: str, detail: Any = None):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class LoraSelection:
    """一個已排序的 LoRA 選擇；enabled=False 的項目保留在設定但不注入。"""

    name: str
    strength_model: float = 1.0
    strength_clip: float | None = None
    enabled: bool = True


@dataclass
class AppliedWorkflow:
    prompt: dict[str, Any]
    seed: int | None
    loras: list[dict[str, Any]] = field(default_factory=list)
    parameters: dict[str, Any] = field(default_factory=dict)


def parse_lora_selections(raw: Any) -> list[LoraSelection]:
    """接受 [{lora|name|id, strength_model|weight, strength_clip?, enabled?}]，依清單順序。"""
    if raw in (None, ""):
        return []
    if not isinstance(raw, list) or len(raw) > 32:
        raise WorkflowError("LORA_SELECTION_INVALID", "lora_selections 必須是最多 32 項的陣列")
    result: list[LoraSelection] = []
    for item in raw:
        if not isinstance(item, dict):
            raise WorkflowError("LORA_SELECTION_INVALID", "LoRA 選擇格式錯誤")
        name = str(item.get("lora") or item.get("name") or item.get("id") or "").strip()
        if name.startswith("comfyui-lora:"):
            name = name.split(":", 1)[1]
        if not name or not _LORA_NAME_RE.fullmatch(name) or ".." in name.replace("\\", "/").split("/"):
            raise WorkflowError("LORA_SELECTION_INVALID", f"LoRA 名稱不合法：{name[:80]!r}")
        strength = item.get("strength_model", item.get("weight", 1.0))
        clip = item.get("strength_clip")
        try:
            strength_f = float(strength)
            clip_f = None if clip is None else float(clip)
        except (TypeError, ValueError):
            raise WorkflowError("LORA_SELECTION_INVALID", f"LoRA {name} 的強度必須是數字") from None
        for value in (strength_f, clip_f):
            if value is not None and (not math.isfinite(value) or abs(value) > 4):
                raise WorkflowError("LORA_SELECTION_INVALID", f"LoRA {name} 的強度超出範圍（-4～4）")
        result.append(LoraSelection(name=name, strength_model=strength_f, strength_clip=clip_f,
                                    enabled=bool(item.get("enabled", True))))
    return result


def parse_size(raw: Any) -> tuple[int, int] | None:
    match = _SIZE_RE.match(str(raw or ""))
    return (int(match.group(1)), int(match.group(2))) if match else None


def _is_link(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and isinstance(value[0], str) and isinstance(value[1], int)


def _coerce(spec: dict[str, Any], value: Any, name: str) -> Any:
    kind = spec.get("type", "string")
    if kind == "int":
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise WorkflowError("PARAMETER_INVALID", f"參數 {name} 必須是整數") from None
        lo, hi = spec.get("min"), spec.get("max")
        if lo is not None and number < lo or hi is not None and number > hi:
            raise WorkflowError("PARAMETER_OUT_OF_RANGE", f"參數 {name} 超出範圍 {lo}～{hi}")
        multiple = int(spec.get("multiple_of") or 1)
        return int(round(number / multiple) * multiple) if multiple > 1 else number
    if kind == "float":
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise WorkflowError("PARAMETER_INVALID", f"參數 {name} 必須是數字") from None
        lo, hi = spec.get("min"), spec.get("max")
        if not math.isfinite(number) or lo is not None and number < lo or hi is not None and number > hi:
            raise WorkflowError("PARAMETER_OUT_OF_RANGE", f"參數 {name} 超出範圍 {lo}～{hi}")
        return number
    if kind == "enum":
        if value not in (spec.get("choices") or []):
            raise WorkflowError("PARAMETER_INVALID", f"參數 {name} 不在允許選項內")
        return value
    text = "" if value is None else str(value)
    if len(text) > int(spec.get("max_length") or 20000):
        raise WorkflowError("PARAMETER_OUT_OF_RANGE", f"參數 {name} 過長")
    return text


def _set_target(prompt: dict[str, Any], node_id: str, input_name: str, value: Any) -> None:
    node = prompt.get(node_id)
    if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
        raise WorkflowError("TEMPLATE_ANCHOR_MISSING", f"Template 錨點節點 {node_id} 不存在")
    if _is_link(node["inputs"].get(input_name)):
        raise WorkflowError("TEMPLATE_ANCHOR_IS_LINK", f"Template 錨點 {node_id}.{input_name} 是連線，不能直接寫值")
    node["inputs"][input_name] = value


def _prune_node(prompt: dict[str, Any], node_id: str) -> None:
    """移除未使用的（非必要）參考槽位節點，並拿掉其他節點上指向它的輸入。"""
    prompt.pop(node_id, None)
    for node in prompt.values():
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if isinstance(inputs, dict):
            for key in [k for k, v in inputs.items() if _is_link(v) and str(v[0]) == node_id]:
                del inputs[key]


def inject_loras(prompt: dict[str, Any], anchor: dict[str, Any], loras: list[LoraSelection]) -> list[dict[str, Any]]:
    """在錨點後串接 LoRA Loader，並把原本接在錨點輸出的節點改接到鏈尾；回傳注入紀錄。"""
    active = [item for item in loras if item.enabled]
    if not active:
        return []
    if len(active) > MAX_LORAS:
        raise WorkflowError("LORA_TOO_MANY", f"同時啟用的 LoRA 最多 {MAX_LORAS} 個")
    kind = anchor.get("kind")
    loader = LORA_LOADERS.get(str(kind))
    if loader is None:
        raise WorkflowError("LORA_ANCHOR_UNSUPPORTED", f"不支援的 LoRA 錨點類型：{kind}")
    model_src = anchor.get("model")
    clip_src = anchor.get("clip")
    if not (isinstance(model_src, list) and len(model_src) == 2 and str(model_src[0]) in prompt):
        raise WorkflowError("TEMPLATE_ANCHOR_MISSING", "LoRA 錨點的 MODEL 來源節點不存在")
    model_src = [str(model_src[0]), int(model_src[1])]
    if kind == "model_clip":
        if not (isinstance(clip_src, list) and len(clip_src) == 2 and str(clip_src[0]) in prompt):
            raise WorkflowError("TEMPLATE_ANCHOR_MISSING", "LoRA 錨點的 CLIP 來源節點不存在")
        clip_src = [str(clip_src[0]), int(clip_src[1])]
    consumers_model = [(nid, key) for nid, node in prompt.items() for key, val in (node.get("inputs") or {}).items()
                       if _is_link(val) and val == model_src]
    consumers_clip = [(nid, key) for nid, node in prompt.items() for key, val in (node.get("inputs") or {}).items()
                      if kind == "model_clip" and _is_link(val) and val == clip_src]
    if not consumers_model:
        raise WorkflowError("TEMPLATE_ANCHOR_MISSING", "LoRA 錨點沒有下游節點，無法注入")
    base = 9000
    while any(str(base + i) in prompt for i in range(len(active))):
        base += 100
    current_model, current_clip = model_src, clip_src
    records: list[dict[str, Any]] = []
    for index, item in enumerate(active):
        node_id = str(base + index)
        inputs: dict[str, Any] = {"model": current_model, "lora_name": item.name, "strength_model": item.strength_model}
        if kind == "model_clip":
            inputs["clip"] = current_clip
            inputs["strength_clip"] = item.strength_model if item.strength_clip is None else item.strength_clip
        prompt[node_id] = {"class_type": loader, "inputs": inputs, "_meta": {"title": f"PRINTFILM LoRA {index + 1}"}}
        current_model = [node_id, 0]
        if kind == "model_clip":
            current_clip = [node_id, 1]
        records.append({"node_id": node_id, "loader": loader, "lora": item.name, "order": index + 1,
                        "strength_model": item.strength_model,
                        **({"strength_clip": inputs["strength_clip"]} if kind == "model_clip" else {})})
    for nid, key in consumers_model:
        prompt[nid]["inputs"][key] = list(current_model)
    for nid, key in consumers_clip:
        prompt[nid]["inputs"][key] = list(current_clip)
    return records


def apply_template(template: dict[str, Any], params: dict[str, Any], *, reference_names: list[str | None] | None = None,
                   loras: list[LoraSelection] | None = None, lora_anchor: str | None = None) -> AppliedWorkflow:
    """依 Template 宣告寫入參數、參考媒體與 LoRA；不修改傳入的 Template。"""
    prompt = copy.deepcopy(template["prompt"])
    applied: dict[str, Any] = {}
    seed_value: int | None = None
    declared = template.get("parameters") or {}
    values = dict(params)
    size = parse_size(values.pop("size", None))
    if size and "width" in declared and "height" in declared and values.get("width") is None and values.get("height") is None:
        values["width"], values["height"] = size
    for name, spec in declared.items():
        raw = values.get(name)
        if spec.get("type") == "seed":
            seed_value = secrets.randbelow(MAX_SEED) if raw in (None, "", -1, "-1") else int(raw)
            if not 0 <= seed_value <= MAX_SEED:
                raise WorkflowError("PARAMETER_OUT_OF_RANGE", "seed 超出範圍")
            value: Any = seed_value
        elif raw in (None, ""):
            if spec.get("required"):
                raise WorkflowError("PARAMETER_REQUIRED", f"缺少必要參數 {name}")
            if "default" not in spec:
                continue
            value = spec["default"]
            if spec.get("type") in {"int", "float"}:
                value = _coerce(spec, value, name)
        else:
            value = _coerce(spec, raw, name)
        if spec.get("type") == "int" and name in {"width", "height"}:
            lo, hi = spec.get("min"), spec.get("max")
            value = max(lo or value, min(hi or value, value))
        for node_id, input_name in spec.get("targets") or []:
            _set_target(prompt, str(node_id), str(input_name), value)
        applied[name] = value
    refs = list(reference_names or [])  # 與 reference_media 槽位等長時，None 代表該（非必要）槽位不使用
    slots = template.get("reference_media") or []
    if len(refs) > len(slots):
        raise WorkflowError("REFERENCE_TOO_MANY", f"此 Workflow 最多接受 {len(slots)} 張參考圖")
    missing = [slot for index, slot in enumerate(slots) if slot.get("required") and (index >= len(refs) or refs[index] is None)]
    if missing:
        raise WorkflowError("REFERENCE_REQUIRED", f"此 Workflow 需要 {len([s for s in slots if s.get('required')])} 張參考圖")
    for index, slot in enumerate(slots):
        name = refs[index] if index < len(refs) else None
        if name is not None:
            _set_target(prompt, str(slot["node"]), str(slot.get("input") or "image"), name)
        elif slot.get("prune_when_unused") and not slot.get("required"):
            _prune_node(prompt, str(slot["node"]))
    records: list[dict[str, Any]] = []
    if loras:
        active = [item for item in loras if item.enabled]
        if active:
            anchors = {str(a.get("id")): a for a in template.get("lora_anchors") or []}
            anchor = anchors.get(lora_anchor or "") if lora_anchor else (next(iter(anchors.values())) if anchors else None)
            if anchor is None:
                raise WorkflowError("LORA_NOT_SUPPORTED_BY_WORKFLOW", "此 Workflow 沒有宣告 LoRA 注入錨點")
            policy = template.get("lora_policy") or {}
            compatible = set(policy.get("compatible_loras") or [])
            if policy.get("mode", "declared") == "declared":
                unknown = [item.name for item in active if item.name not in compatible]
                if unknown:
                    raise WorkflowError("LORA_COMPATIBILITY_UNVERIFIED",
                                        "LoRA 與此模型的相容性未經驗證：" + "、".join(unknown))
            records = inject_loras(prompt, anchor, active)
    return AppliedWorkflow(prompt=prompt, seed=seed_value, loras=records, parameters=applied)


def combo_options(definition: Any) -> list[Any] | None:
    """object_info 的列舉值：舊格式 [[a, b], {...}]、新格式 ["COMBO", {"options": [...]}]；
    image_upload 類（LoadImage）在上傳後才會出現新檔名，不做列舉檢查。"""
    if not isinstance(definition, list) or not definition:
        return None
    meta = definition[1] if len(definition) > 1 and isinstance(definition[1], dict) else {}
    if meta.get("image_upload") or meta.get("video_upload") or meta.get("audio_upload"):
        return None
    head = definition[0]
    if isinstance(head, list):
        return head
    if head == "COMBO" and isinstance(meta.get("options"), list):
        return meta["options"]
    return None


def validate_prompt_against_object_info(prompt: dict[str, Any], object_info: dict[str, Any]) -> list[dict[str, str]]:
    """以 /object_info 檢查 API Prompt；回傳問題清單（空清單代表可提交）。"""
    problems: list[dict[str, str]] = []
    for node_id, node in prompt.items():
        cls = node.get("class_type") if isinstance(node, dict) else None
        spec = object_info.get(cls) if cls else None
        if spec is None:
            problems.append({"code": "MISSING_NODE", "node": str(node_id), "message": f"ComfyUI 沒有節點類型 {cls}"})
            continue
        inputs = node.get("inputs") or {}
        required = (spec.get("input") or {}).get("required") or {}
        optional = (spec.get("input") or {}).get("optional") or {}
        for name, definition in required.items():
            if name not in inputs:
                head = definition[0] if isinstance(definition, list) and definition else None
                if isinstance(head, str) and head.startswith("COMFY_") and head.endswith("_V3"):
                    problems.append({"code": "DYNAMIC_INPUT_UNSUPPORTED", "node": str(node_id),
                                     "message": f"{cls}.{name} 是 V3 動態輸入，需以子欄位提供"})
                else:
                    problems.append({"code": "MISSING_INPUT", "node": str(node_id), "message": f"{cls} 缺少必要輸入 {name}"})
        for name, value in inputs.items():
            if _is_link(value):
                src = prompt.get(value[0])
                if src is None:
                    problems.append({"code": "DANGLING_LINK", "node": str(node_id), "message": f"{cls}.{name} 連到不存在的節點 {value[0]}"})
                    continue
                outputs = (object_info.get(src.get("class_type")) or {}).get("output") or []
                if value[1] >= len(outputs):
                    problems.append({"code": "DANGLING_LINK", "node": str(node_id), "message": f"{cls}.{name} 連到不存在的輸出槽 {value[1]}"})
                continue
            if name not in required and name not in optional:
                continue  # 動態子欄位（如 images.image_1）或 hidden 輸入：交由 ComfyUI 本身驗證
            options = combo_options(required.get(name) or optional.get(name))
            if options is not None and value not in options:
                problems.append({"code": "VALUE_NOT_AVAILABLE", "node": str(node_id),
                                 "message": f"{cls}.{name} 的值 {str(value)[:80]!r} 不在 ComfyUI 可用清單"})
    return problems
