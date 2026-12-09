"""Workflow 節點信任檢查：管理員審核 Template 時，所有節點都必須來自受信任來源。

依 ComfyUI `/object_info` 的 `python_module` 分類：
- 核心節點：`nodes`、`comfy_extras.*`、`comfy_api.*`（ComfyUI 本體）→ 信任。
- 雲端 API 節點：`comfy_api_nodes.*`（會把資料送到第三方雲端並產生費用）→ 一律拒絕，本機 Workflow 不得外送。
- 自訂節點：`custom_nodes.<名稱>.*` → 只有名稱在受信任清單時才信任。清單來自環境變數
  `FILMPRINT_COMFYUI_TRUSTED_CUSTOM_NODES`（逗號分隔，預設 `ph3_image_wash`），與 Controller 的
  `--whitelist-custom-nodes` 白名單保持一致；Template 內容本身不能宣告自己可信。
- 找不到、或 python_module 無法判斷的節點 → 拒絕（fail closed）。
"""
from __future__ import annotations

import os
from typing import Any

DEFAULT_TRUSTED_CUSTOM = "ph3_image_wash"
_CORE_PREFIXES = ("comfy_extras", "comfy_api")


def trusted_custom_nodes() -> frozenset[str]:
    raw = os.environ.get("FILMPRINT_COMFYUI_TRUSTED_CUSTOM_NODES", DEFAULT_TRUSTED_CUSTOM)
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


def classify_module(module: str) -> tuple[str, str]:
    """python_module → (類別, 名稱)；類別：core／cloud_api／custom／unknown。"""
    head = (module or "").split(".")
    if not module:
        return "unknown", ""
    if head[0] == "nodes" and len(head) == 1:
        return "core", "nodes"
    if head[0] == "comfy_api_nodes":
        return "cloud_api", head[0]
    if head[0] in _CORE_PREFIXES:
        return "core", head[0]
    if head[0] == "custom_nodes" and len(head) >= 2:
        return "custom", head[1]
    return "unknown", head[0]


def check_node_trust(prompt: dict[str, Any], object_info: dict[str, Any], *, trusted_custom: frozenset[str] | None = None) -> list[dict[str, str]]:
    """回傳問題清單（空代表所有節點皆受信任）。"""
    allowed = trusted_custom_nodes() if trusted_custom is None else trusted_custom
    problems: list[dict[str, str]] = []
    seen: set[str] = set()
    for node_id, node in prompt.items():
        cls = str((node or {}).get("class_type") or "")
        if not cls or cls in seen:
            continue
        seen.add(cls)
        spec = object_info.get(cls)
        if spec is None:
            problems.append({"code": "MISSING_NODE", "node": str(node_id), "message": f"ComfyUI 沒有節點類型 {cls}"})
            continue
        kind, name = classify_module(str(spec.get("python_module") or ""))
        if kind == "core":
            continue
        if kind == "custom" and name in allowed:
            continue
        reason = {"cloud_api": "會把資料送到雲端 API 的節點", "custom": f"未列入受信任清單的自訂節點（{name}）"}.get(kind, "來源無法判斷的節點")
        problems.append({"code": "NODE_NOT_TRUSTED", "node": str(node_id), "message": f"{cls}：{reason}，已拒絕"})
    return problems
