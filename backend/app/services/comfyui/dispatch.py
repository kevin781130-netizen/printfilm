"""LoRA 派發閘門：依實際路由的 Engine 能力與 Workflow 支援程度決定能否派發，而不是全域拒絕。

- 沒有選 LoRA（或全部停用）→ 不檢查。
- 非 image/video → LORA_UNSUPPORTED_KIND。
- 路由不是本機 ComfyUI（雲端、H3 sd.cpp 等）→ LORA_ENGINE_NO_INJECTION（該引擎沒有可驗證的 LoRA 注入）；
  H3 sd.cpp 的 LoRA 行為保持原樣，不套用 ComfyUI 的 Graph 注入。
- 本機 ComfyUI：Workflow 必須宣告 LoRA 錨點，且 LoRA 在 Template 的相容清單中。
- H3 S2：Template 屬 minimax-h3 家族時，啟用中的 LoRA 一律再經 H3 LoRA 適配器閘門
  （須登記於 H3 S1 清單、kind=loras、政策表有條目；restricted 預設拒、allow_restricted 須為真 bool；
  任一項被拒即整批拒）。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from app.services.workflow_readiness import visible_state

from app.services.engine_channels import LOCAL_ENGINE_CHANNEL_IDS

from .graph import WorkflowError, parse_lora_selections
from .workflow_registry import WorkflowRegistryError, get_workflow_registry

UNSUPPORTED_KIND = "LORA_UNSUPPORTED_KIND"
ENGINE_NO_INJECTION = "LORA_ENGINE_NO_INJECTION"
H3_FAMILY_PREFIX = "minimax-h3"


def resolve_media_route(kind: str, model_id: str | None):
    """取得本次會使用的路由（不發出網路請求）；找不到時回傳 None。"""
    from app.services.logical_model_router import resolve_logical_model, resolve_logical_model_id

    logical = resolve_logical_model_id(kind, model_id)  # type: ignore[arg-type]
    return resolve_logical_model(kind, logical) if logical else None  # type: ignore[arg-type]


def lora_dispatch_blocker(kind: str, model_id: str | None, raw_selections: Any, *, has_reference: bool = False,
                          workflow_id: str | None = None, route: Any = None,
                          allow_restricted: bool = False, restricted_ack_ids: Any = None) -> str | None:
    """回傳阻擋原因（錯誤碼: 說明），可派發時回傳 None。"""
    if not raw_selections or (isinstance(raw_selections, list)
                              and all(isinstance(i, dict) and i.get("enabled") is False for i in raw_selections)):
        return None
    if kind not in {"image", "video"}:
        return f"{UNSUPPORTED_KIND}: 此類型不支援 LoRA"
    if route is None:
        try:
            route = resolve_media_route(kind, model_id)
        except (ValueError, LookupError):
            route = None
    if route is None or getattr(route, "protocol", "") != "comfyui":
        return f"{ENGINE_NO_INJECTION}: 目前選用的推論引擎沒有可驗證的 LoRA 注入（只有本機 ComfyUI Workflow 支援）"
    try:
        selections = [item for item in parse_lora_selections(raw_selections) if item.enabled]
    except WorkflowError as exc:
        return f"{exc.code}: {exc}"
    if not selections:
        return None
    try:
        template = get_workflow_registry().select(route.upstream_model, output_type=kind, has_reference=has_reference,
                                                  workflow_id=workflow_id)
    except WorkflowRegistryError as exc:
        return f"{exc.code}: {exc}"
    if not template.data.get("lora_anchors"):
        return f"LORA_NOT_SUPPORTED_BY_WORKFLOW: Workflow {template.key} 沒有宣告 LoRA 注入錨點"
    policy = template.data.get("lora_policy") or {}
    if policy.get("mode", "declared") == "declared":
        allowed = set(policy.get("compatible_loras") or [])
        unknown = [item.name for item in selections if item.name not in allowed]
        if unknown:
            return "LORA_COMPATIBILITY_UNVERIFIED: " + "、".join(unknown) + f" 未列入 {template.key} 的相容清單"
    if str(template.data.get("model_family") or "").startswith(H3_FAMILY_PREFIX):
        return h3_lora_gate([item.name for item in selections], allow_restricted=allow_restricted,
                            restricted_ack_ids=restricted_ack_ids)
    return None


def h3_lora_gate(names: list[str], *, allow_restricted: Any = False, restricted_ack_ids: Any = None) -> str | None:
    """H3 S2：以檔名對應 H3 S1 清單的 LoRA，再交 h3_lora_adapter 整批驗證；回傳阻擋原因或 None。

    P3-2 操作員授權：restricted LoRA 除 allow_restricted 為真 bool 外，還須 restricted_ack_ids（list[str]）涵蓋每個
    restricted id，且決策檔有與清單 sha256 一致、由 user 確認的紀錄；否則整批 LORA_ACK_MISSING。之後仍走 sha 綁定。"""
    from app.printfilm_studio import h3_model_inventory as inventory
    from app.services.h3_lora_adapter import h3_lora_blocker

    if type(allow_restricted) is not bool:
        return "LORA_INVALID_FLAG: allow_restricted must be a bool"
    try:
        entries = inventory.load_h3_inventory()["entries"]
    except inventory.InventoryError as exc:
        return f"LORA_INVENTORY_INVALID: {exc}"
    by_name: dict[str, list[str]] = {}
    for entry in entries:
        if entry["kind"] == "loras":
            by_name.setdefault(entry["name"], []).append(entry["id"])
    ids: list[str] = []
    for name in names:
        found = by_name.get(name, [])
        if not found:
            return f"LORA_NOT_REGISTERED: {name} 不在 H3 S1 清單"
        if len(found) > 1:
            return f"LORA_AMBIGUOUS: {name} 在 H3 S1 清單中對應多個項目"
        ids.append(found[0])
    blocker = h3_lora_blocker(ids, allow_restricted=allow_restricted)
    if blocker:
        return blocker
    blocker = h3_lora_ack_blocker(ids, restricted_ack_ids)
    if blocker:
        return blocker
    return h3_lora_sha_blocker(ids)


RATING_DECISIONS_ENV = "FILMPRINT_H3_RATING_DECISIONS"
ALLOWED_CONTENT_RATINGS = frozenset({"general", "sensitive", "nsfw"})
_DECISION_KEYS = ("id", "sha256", "content_rating", "decided_at", "confirmer")


def _nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _confirmed_decisions() -> dict[str, str]:
    """決策檔（JSONL）中有效的使用者確認紀錄：{id: sha256}。檔案缺失／不可讀 → 空（fail-closed）；壞行略過。"""
    raw = os.environ.get(RATING_DECISIONS_ENV)
    if not isinstance(raw, str) or not raw.strip():
        return {}      # 沒有預設位置：未指定環境變數就不讀任何檔案（全部拒絕，fail-closed）
    path = Path(raw)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if (isinstance(rec, dict) and all(k in rec for k in _DECISION_KEYS) and rec["confirmer"] == "user"
                and _nonempty_str(rec["id"]) and isinstance(rec["content_rating"], str) and rec["content_rating"] in ALLOWED_CONTENT_RATINGS and _nonempty_str(rec["decided_at"])
                and isinstance(rec["sha256"], str)):
            out[rec["id"]] = rec["sha256"]
    return out


def h3_lora_ack_blocker(ids: list[str], restricted_ack_ids: Any) -> str | None:
    """restricted 的 LoRA 必須被明確 ack 且有決策檔紀錄（sha256 與清單一致）；無 restricted 則不需要。"""
    from app.printfilm_studio import h3_model_inventory as inventory
    from app.services.h3_lora_adapter import resolve_h3_lora

    restricted = [i for i in ids if resolve_h3_lora(i, allow_restricted=True)["restricted"]]
    if not restricted:
        return None
    missing = "LORA_ACK_MISSING: restricted LoRA 需要操作員授權（restricted_ack_ids 與決策檔紀錄）"
    if not isinstance(restricted_ack_ids, list) or not all(isinstance(i, str) for i in restricted_ack_ids):
        return missing
    try:
        sha_by_id = {e["id"]: e["sha256"] for e in inventory.load_h3_inventory()["entries"]}
    except inventory.InventoryError as exc:
        return f"LORA_INVENTORY_INVALID: {exc}"
    decisions = _confirmed_decisions()
    for lora_id in restricted:
        if lora_id not in restricted_ack_ids or decisions.get(lora_id) != sha_by_id.get(lora_id):
            return missing
    return None


LORA_ROOT_ENV = "FILMPRINT_H3_LORA_ROOT"
_HASH_CHUNK = 1024 * 1024


def _sha256_of_file(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(_HASH_CHUNK), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def resolve_loaded_lora_sha256(ids: list[str]) -> dict[str, str | None]:
    """H3 S2 P3-1b：實際讀取磁碟上的 LoRA 檔並計算 sha256（root 取自 FILMPRINT_H3_LORA_ROOT + 清單 rel_path）。

    無 root、id 不在清單、路徑逃出 root、非一般檔案、讀取失敗 → 該 id 為 None（呼叫端視為 UNKNOWN，fail-closed）。
    """
    from app.printfilm_studio import h3_model_inventory as inventory

    out: dict[str, str | None] = {i: None for i in ids}
    raw_root = os.environ.get(LORA_ROOT_ENV)
    if not raw_root:
        return out
    try:
        root = Path(raw_root).resolve(strict=True)
        entries = {e["id"]: e for e in inventory.load_h3_inventory()["entries"] if e["kind"] == "loras"}
    except (OSError, inventory.InventoryError):
        return out
    for lora_id in ids:
        entry = entries.get(lora_id)
        if entry is None:
            continue
        try:
            path = (root / entry["rel_path"]).resolve(strict=True)
            path.relative_to(root)
        except (OSError, ValueError):
            continue
        if path.is_file():
            out[lora_id] = _sha256_of_file(path)
    return out


def h3_lora_sha_blocker(ids: list[str]) -> str | None:
    """以實際載入檔 sha256 綁定 S1 清單；MISMATCH／UNKNOWN 整批拒。"""
    from app.printfilm_studio import h3_model_inventory as inventory
    from app.printfilm_studio.model_library_catalog import h3_lora_sha_binding

    try:
        by_id = {e["id"]: e["sha256"] for e in inventory.load_h3_inventory()["entries"] if e["kind"] == "loras"}
    except inventory.InventoryError as exc:
        return f"LORA_INVENTORY_INVALID: {exc}"
    loaded = resolve_loaded_lora_sha256(ids)
    result = h3_lora_sha_binding([{"id": i, "sha256": by_id.get(i)} for i in ids], loaded if isinstance(loaded, dict) else None)
    if result["blocker"]:
        return f"{result['blocker']}: 載入檔 sha256 與 H3 S1 清單不符或無法確認（{', '.join(ids)}）"
    return None


def pin_workflow_version(kind: str, model_id: str | None, *, has_reference: bool, workflow_id: str | None = None) -> str | None:
    """任務建立時鎖定 Workflow 版本：回傳 `workflow_id@version`（只在實際路由是本機 ComfyUI 時）。

    之後的重試、恢復都使用同一個精確版本，即使期間管理員匯入了更新的版本或停用了此版本。
    路由不是 ComfyUI 時回傳 None；ComfyUI 路由卻找不到可用 Template 時拋出 WorkflowError（建立任務當下就失敗，而不是排隊後才失敗）。
    """
    if kind not in {"image", "video"}:
        return None
    try:
        route = resolve_media_route(kind, model_id)
    except (ValueError, LookupError):
        return None
    if route is None or getattr(route, "protocol", "") != "comfyui":
        return None
    try:
        return get_workflow_registry().select(route.upstream_model, output_type=kind, has_reference=has_reference,
                                              workflow_id=workflow_id).key
    except WorkflowRegistryError as exc:
        raise WorkflowError(exc.code, str(exc)) from None


async def comfyui_lora_catalog(db: Any = None) -> dict[str, Any]:
    """本機 ComfyUI 路由可用的 LoRA（不含任何路徑），並明確區分三件事：

    - configurable：LoRA 在 Template 的相容清單中，且沒有確認缺檔 → 可以存進設定／選取。
    - dispatchable：現在可以派發。Runtime 在線且 /object_info 確認檔案存在、Template 相容（basis=LIVE_OBJECT_INFO），
      或 Runtime 離線但證據帳本顯示上次已驗證且沒有作廢證據（basis=LAST_VERIFIED_OFFLINE）。
      **Runtime 未啟動又從未驗證的 DECLARED 項目不可派發**（過去會被誤標為可派發）。
    - verification：證據帳本在目前環境脈絡下的狀態（INFERENCE_VERIFIED 代表這組模型檔案 × Runtime × Workflow 已有真實推論通過）。
    """
    from app.services import model_state as ms
    from app.services.model_settings import get_routing_snapshot

    from .client import ComfyUIClient
    from .model_evidence import current_context, lora_fingerprint, lora_subject_id, runtime_identity
    from .provider import cached_object_info
    from .workflow_registry import compatibility

    loras: list[dict[str, Any]] = []
    workflows: list[dict[str, Any]] = []
    try:
        snapshot = get_routing_snapshot()
    except Exception:  # noqa: BLE001 - 沒有路由設定時不提供本機 LoRA
        return {"loras": loras, "workflows": workflows}
    registry = get_workflow_registry()
    for channel in snapshot.channels:
        if channel.id not in LOCAL_ENGINE_CHANNEL_IDS or channel.protocol != "comfyui" or not channel.enabled:
            continue
        client = ComfyUIClient(channel.base_url)
        info: dict[str, Any] | None = None
        try:
            info = await cached_object_info(client)
        except Exception:  # noqa: BLE001 - Runtime 未啟動
            info = None
        online = info is not None
        runtime = await runtime_identity(client) if online else None
        for served in channel.models or []:
            logical_id = f"{channel.id}:{served}"
            for template in registry.active_templates():
                if served not in template.served_model_ids:
                    continue
                compat = compatibility(template, info)
                base_ctx = await current_context(client, template, online=online) if db is not None else None
                state = "UNKNOWN"
                if base_ctx is not None and online and base_ctx.runtime_identity and compat["status"] == "COMPATIBLE":
                    result = await ms.subject_state(db, "model", logical_id, base_ctx)
                    state = visible_state(online, compat["status"], base_ctx, result)
                workflows.append({**template.public(), "model_id": logical_id, "compatibility": compat["status"],
                                  "model_state": state, "problems": compat["problems"][:5]})
                if not template.data.get("lora_anchors"):
                    continue
                present = set(compat["available_loras"]) if online else None
                for name in (template.data.get("lora_policy") or {}).get("compatible_loras") or []:
                    entry_id = f"comfyui-lora:{name}"
                    status = "DECLARED" if present is None else ("PRESENT" if name in present else "MISSING")
                    configurable = status != "MISSING"
                    verification: dict[str, Any] = {"state": "UNKNOWN", "reached": [], "stale_levels": [], "last_known": None}
                    dispatchable, blocker, basis = False, ("MISSING_DEPENDENCY" if status == "MISSING" else "RUNTIME_NOT_VERIFIED"), "NONE"
                    if db is not None and base_ctx is not None and status != "MISSING":
                        lctx = ms.StateContext(await lora_fingerprint(client, name) if online else None, runtime,
                                               template.key, base_ctx.workflow_sha)
                        verification = await ms.subject_state(db, "lora", lora_subject_id(logical_id, name), lctx)
                        dispatchable, blocker, basis = ms.dispatch_gate(verification, runtime_online=online)
                    if status == "PRESENT" and compat["status"] == "COMPATIBLE" and verification["state"] not in ms.NEGATIVE_LEVELS:
                        dispatchable, blocker, basis = True, None, "LIVE_OBJECT_INFO"  # 目前 Runtime 親自確認檔案與節點都在
                    entry = ({"id": entry_id, "model_id": logical_id, "component_id": name, "name": name,
                                  "status": status, "compatible_capabilities": [template.output_type],
                                  "selectable": configurable, "configurable": configurable,
                                  "selection_blocker": None if configurable else "MISSING_DEPENDENCY",
                                  "dispatchable": dispatchable, "dispatch_blocker": blocker, "dispatch_basis": basis,
                                  "verification": {"state": verification["state"], "reached": verification.get("reached", []),
                                                   "last_known": verification.get("last_known"),
                                                   "stale_levels": verification.get("stale_levels", [])},
                                  "engine": "comfyui", "anchor": "model_only", "workflow": template.key})
                    # 同一個 LoRA 可能出現在多個 Template（例如文生圖與編輯）：保留「可派發且驗證等級最高」的那一筆
                    same = next((i for i, item in enumerate(loras) if item["id"] == entry_id and item["model_id"] == logical_id), None)
                    if same is None:
                        loras.append(entry)
                    elif _rank(entry) > _rank(loras[same]):
                        loras[same] = entry
    return {"loras": loras, "workflows": workflows}


def _rank(entry: dict[str, Any]) -> tuple[int, int]:
    from app.services import model_state as ms

    state = entry["verification"]["state"]
    return (1 if entry["dispatchable"] else 0, ms.LEVELS.index(state) if state in ms.LEVELS else -1)
