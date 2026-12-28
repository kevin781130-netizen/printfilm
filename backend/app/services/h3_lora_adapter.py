"""H3 S2｜H3 LoRA 運行適配器：派發前驗證＋restricted 綁定（純函式、fail-closed）。

派發前必須同時成立：LoRA 已登記於 H3 S1 清單、kind=loras、sha256 為 64 位小寫十六進位
且（若呼叫端提供）與清單一致、在政策表有明確條目。restricted 項目僅在
``allow_restricted is True``（真正的 bool）時放行；政策表沒列到的 LoRA 一律拒絕。
不搬移、不載入、不下載任何模型檔。
"""
from __future__ import annotations

import re
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.printfilm_studio import h3_model_inventory as inventory

MAX_ACTIVE_LORAS = 8
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_POLICY_KEYS = {"restricted", "reason"}                       # 必填
_RATING_KEYS = {"content_rating", "rating_source", "rating_decision_id"}   # S3-1：缺漏/不合法 → LORA_RATING_MISSING（逐條目、不論 allow_restricted）
_CONTENT_RATINGS = frozenset({"general", "sensitive", "nsfw"})
_RATING_SOURCE = "operator_review"
RATING_DECISIONS_ENV = "FILMPRINT_H3_RATING_DECISIONS"

# 以 sha256 綁定內容（換檔即失效）。未明確放行者一律 restricted。
# S3-1：每筆必須有操作員分級（content_rating／rating_source／rating_decision_id）；nsfw／sensitive 一律 restricted，
# restricted=False 只允許 general。分級來源是操作員決策檔（FILMPRINT_H3_RATING_DECISIONS），見 audit_policy_against_decisions。
H3_LORA_POLICY: Mapping[str, Mapping[str, Any]] = {
    "8f2c3c3eba161df8d0c6099598b4730f641f5ce01e04cd16d2427cff8a35218f": {"restricted": True, "content_rating": "general", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-008", "reason": "h3s1-008 h3_character_swap_v1.5.safetensors: unclassified: default restricted until the operator clears it"},
    "5feaeef13df31f98f36364a95e7ce9e8ff0afd71570d1c53d7c3be599e3a0f22": {"restricted": False, "content_rating": "general", "rating_source": "operator_review", "rating_decision_id": "policy-baseline:h3s1-009", "reason": "h3s1-009 minimax_h3_pdmd_2nfe_comfyui.safetensors: distill (pdmd 2-NFE); name-based, same class as in-repo unrestricted dmad distill slot"},
    "fd5f15c163ffd4c31fffa71643c7f87aaec3959fefef2407ff7db8bc0ea3e1ad": {"restricted": True, "content_rating": "general", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-057", "reason": "h3s1-057 FeiHou_H3_Remix_Enhancer_v1.safetensors: unclassified: default restricted until the operator clears it"},
    "5b3edb09e9d6029439badf9bc9db4ba4a355ae679b0810888de82c4793c0bac8": {"restricted": True, "content_rating": "sensitive", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-058", "reason": "h3s1-058 H3_Combat_V2.safetensors: unclassified: default restricted until the operator clears it"},
    "579e8eca67b6d70f4db94b2db67cd938751d576ee3d72aba875dae3d911f7398": {"restricted": True, "content_rating": "sensitive", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-059", "reason": "h3s1-059 H3_Fight_Flow_V1.safetensors: unclassified: default restricted until the operator clears it"},
    "4d4ea608992d72303e4971f78728f587f43ecb72490f365a042ed82e37a907ce": {"restricted": False, "content_rating": "general", "rating_source": "operator_review", "rating_decision_id": "policy-baseline:h3s1-060", "reason": "h3s1-060 minimax_h3_dmad_full_dareties_v4_step600: distill (dmad); in-repo h3_motion_lora marks dmad as unrestricted"},
    "edfa0e2858caeba7be9108883f61da8525d3c58af998c94ac7a449d9603d7574": {"restricted": True, "content_rating": "general", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-061", "reason": "h3s1-061 Motion_Repair_V2.safetensors: unclassified: default restricted until the operator clears it"},
    "e5970e97f8a5aa69e3ddc8d2ec4018e6c493cf8c7d0f1f1aa5c17d16e01270b1": {"restricted": True, "content_rating": "general", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-062", "reason": "h3s1-062 motion_speed_slider_mmh3_v1.1.safetensor: unclassified: default restricted until the operator clears it"},
    "7dd837f4c5420d4ec59f3ff1757b3f9d264a6c0f120d65d9c4f59c77584dd0be": {"restricted": True, "content_rating": "nsfw", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-063", "reason": "h3s1-063 MysticXXX_MMH3-V1.safetensors: NSFW by name (MysticXXX)"},
    "0da22de386d09e6818f617b4cf64d64bf5bfdeafca3b232e8d5773b4ea0d8723": {"restricted": True, "content_rating": "nsfw", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-064", "reason": "h3s1-064 viggle_remake_swap_comfyui_rank128.safet: unclassified: default restricted until the operator clears it"},
    "9a133e9b1db7a135516b8747ea4cf4e95c70d5fdec0e4e89bb5765504b8eb9dc": {"restricted": True, "content_rating": "nsfw", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-065", "reason": "h3s1-065 feverdream-epoch-07.safetensors: unclassified: default restricted until the operator clears it"},
    "e5c0c3efd05e4269207a39de6005798f14c90c6687c89c54eaffe4b76c43a763": {"restricted": True, "content_rating": "general", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-066", "reason": "h3s1-066 moss_image_color_depth_control.safetenso: unclassified: default restricted until the operator clears it"},
    "1c08050f20869c0be01102118caeeaf9b3d405bd1ec529f67d80495924cbe51d": {"restricted": True, "content_rating": "general", "rating_source": "operator_review", "rating_decision_id": "card-direct:h3s1-067", "reason": "h3s1-067 TJFilmMoss_V1.safetensors: unclassified: default restricted until the operator clears it"},
}


class LoraAdapterError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _check_policy(policy: Any) -> Mapping[str, Mapping[str, Any]]:
    if not isinstance(policy, Mapping):
        raise LoraAdapterError("LORA_POLICY_INVALID", "policy must be a mapping")
    for sha, item in policy.items():
        if not (isinstance(sha, str) and _SHA256.match(sha)):
            raise LoraAdapterError("LORA_POLICY_INVALID", "policy key must be a sha256")
        if not (isinstance(item, Mapping) and _POLICY_KEYS <= set(item) <= _POLICY_KEYS | _RATING_KEYS and type(item["restricted"]) is bool
                and isinstance(item["reason"], str) and item["reason"].strip()):
            raise LoraAdapterError("LORA_POLICY_INVALID", "policy entry malformed")
        rating = item.get("content_rating")
        if item["restricted"] is False and isinstance(rating, str) and rating in _CONTENT_RATINGS and rating != "general":
            raise LoraAdapterError("LORA_POLICY_INVALID", "an unrestricted entry may only be rated general")
    return policy


def _require_rating(lora_id: str, item: Mapping[str, Any]) -> None:
    """S3-1：明確分級才可能放行；缺欄位／不在列舉／缺 rating_decision_id → LORA_RATING_MISSING（與 allow_restricted 無關）。"""
    rating, source, decision_id = item.get("content_rating"), item.get("rating_source"), item.get("rating_decision_id")
    if not (isinstance(rating, str) and rating in _CONTENT_RATINGS):
        raise LoraAdapterError("LORA_RATING_MISSING", f"{lora_id} has no valid content_rating")
    if source != _RATING_SOURCE:
        raise LoraAdapterError("LORA_RATING_MISSING", f"{lora_id} rating_source must be {_RATING_SOURCE}")
    if not (isinstance(decision_id, str) and decision_id.strip()):
        raise LoraAdapterError("LORA_RATING_MISSING", f"{lora_id} has no rating_decision_id")


def _parse_ref(ref: Any) -> tuple[str, bool, Any]:
    """回傳 (id, 是否提供 sha256, sha256 值)。"""
    if isinstance(ref, str):
        return ref, False, None
    if isinstance(ref, Mapping) and type(ref.get("id")) is str and set(ref) <= {"id", "sha256"}:
        return ref["id"], "sha256" in ref, ref.get("sha256")
    raise LoraAdapterError("LORA_REF_INVALID", "a LoRA ref must be an id string or {id[, sha256]}")


def resolve_h3_lora(
    ref: Any,
    *,
    allow_restricted: bool = False,
    inventory_path: Path | str | None = None,
    policy: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """驗證單一 LoRA 並回傳綁定資訊；任何不符即拋 ``LoraAdapterError``。"""
    if type(allow_restricted) is not bool:
        raise LoraAdapterError("LORA_INVALID_FLAG", "allow_restricted must be a bool")
    lora_id, has_sha, claimed = _parse_ref(ref)
    table = _check_policy(H3_LORA_POLICY if policy is None else policy)
    try:
        doc = inventory.load_h3_inventory(inventory_path)
    except inventory.InventoryError as exc:
        raise LoraAdapterError("LORA_INVENTORY_INVALID", str(exc)) from exc
    entry = next((e for e in doc["entries"] if e["id"] == lora_id), None)
    if entry is None:
        raise LoraAdapterError("LORA_NOT_REGISTERED", "LoRA is not in the H3 inventory")
    if entry["kind"] != "loras":
        raise LoraAdapterError("LORA_KIND_MISMATCH", f"{lora_id} is not a LoRA")
    if has_sha:
        if not (isinstance(claimed, str) and _SHA256.match(claimed)):
            raise LoraAdapterError("LORA_SHA256_INVALID", "sha256 must be 64 lowercase hex")
        if claimed != entry["sha256"]:
            raise LoraAdapterError("LORA_SHA256_MISMATCH", f"{lora_id} sha256 differs from the inventory")
    item = table.get(entry["sha256"])
    if item is None:
        raise LoraAdapterError("LORA_POLICY_MISSING", f"{lora_id} has no policy entry")
    _require_rating(lora_id, item)
    if item["restricted"] and not allow_restricted:
        raise LoraAdapterError("LORA_RESTRICTED", f"{lora_id} is restricted; explicit allow_restricted=True required")
    return {
        "id": entry["id"], "name": entry["name"], "source": entry["source"], "sha256": entry["sha256"],
        "size_bytes": entry["size_bytes"], "restricted": item["restricted"], "rel_path": entry["rel_path"],
        "content_rating": item["content_rating"], "rating_decision_id": item["rating_decision_id"],
    }


def resolve_h3_loras(refs: Any, **kwargs: Any) -> list[dict[str, Any]]:
    """批次驗證；任一項被拒就整批拒絕。"""
    if not isinstance(refs, Sequence) or isinstance(refs, (str, bytes)):
        raise LoraAdapterError("LORA_REF_INVALID", "refs must be a list")
    if len(refs) > MAX_ACTIVE_LORAS:
        raise LoraAdapterError("LORA_TOO_MANY", f"at most {MAX_ACTIVE_LORAS} LoRAs")
    seen: set[str] = set()
    out = []
    for ref in refs:
        lora_id = _parse_ref(ref)[0]
        if lora_id in seen:
            raise LoraAdapterError("LORA_DUPLICATE", f"{lora_id} listed twice")
        seen.add(lora_id)
        out.append(resolve_h3_lora(ref, **kwargs))
    return out


def h3_lora_blocker(refs: Any, **kwargs: Any) -> str | None:
    """可派發回傳 None，否則回傳 ``錯誤碼: 說明``（與 comfyui.dispatch 相同格式）。"""
    try:
        resolve_h3_loras(refs, **kwargs)
    except LoraAdapterError as exc:
        return str(exc)
    return None


def audit_policy_against_decisions(path: Path | str | None = None, *, policy: Mapping[str, Mapping[str, Any]] | None = None) -> list[str]:
    """唯讀稽核：每個 restricted 政策條目在操作員決策檔都要有 confirmer=user 的紀錄，且 sha256 與 S1 清單一致、
    content_rating 與 rating_decision_id 與政策表相同。回傳問題清單（空清單＝一致）；不寫檔、不改變任何閘門行為。
    path 省略時讀 FILMPRINT_H3_RATING_DECISIONS；未設定、讀不到都視為問題（不會當作通過）。"""
    raw = os.environ.get(RATING_DECISIONS_ENV) if path is None else str(path)
    if not raw or not raw.strip():
        return ["decision file path is not set"]
    try:
        text = Path(raw).read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return ["decision file is unreadable"]
    records: dict[str, list[dict[str, Any]]] = {}
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and isinstance(rec.get("id"), str):
            records.setdefault(rec["id"], []).append(rec)
    table = _check_policy(H3_LORA_POLICY if policy is None else policy)
    try:
        entries = {e["sha256"]: e for e in inventory.load_h3_inventory()["entries"] if e["kind"] == "loras"}
    except inventory.InventoryError as exc:
        return [f"inventory invalid: {exc}"]
    issues: list[str] = []
    for sha, item in sorted(table.items(), key=lambda kv: entries.get(kv[0], {}).get("id", kv[0])):
        entry = entries.get(sha)
        if entry is None or not item["restricted"]:
            continue
        lora_id = entry["id"]
        recs = records.get(lora_id, [])
        if not recs:
            issues.append(f"{lora_id}: no decision record")
            continue
        good = [r for r in recs if r.get("confirmer") == "user" and r.get("sha256") == entry["sha256"]
                and r.get("content_rating") == item.get("content_rating") and r.get("rating_decision_id") == item.get("rating_decision_id")]
        if not good:
            issues.append(f"{lora_id}: decision record differs from the policy or the S1 inventory (sha256/rating/rating_decision_id/confirmer)")
    return issues
