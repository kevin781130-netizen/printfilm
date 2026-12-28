"""H3 S3-4｜FL2VA 生成器入口檢查點④：``preflight()``（純函式、fail-closed、不啟動任何東西）。

規格 V3：重查①政策表分級與②manifest 註冊（查 Fl2vaManifestRegistry），再驗 job 內的
``allow_restricted``／``restricted_ack_ids``／``lora_refs[].sha256``；ack 未涵蓋任一 restricted id → LORA_ACK_MISSING，
sha 與政策不符 → LORA_SHA_MISMATCH。任何失敗一律拋 ``Fl2vaPreflightError``（不啟動）。

P2-1 invariant：回傳的 ``gpu_enabled`` 只有在「manifest 已註冊（查得到才會走到這裡）＋路由日誌檔存在＋job 帶真 bool True 的
用戶 GPU 授權旗標」三者同時成立才為 True；本模組自身從不呼叫 GPU、子行程或網路，只回報旗標。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from app.services import h3_lora_adapter as adapter
from app.services.fl2va_manifest import MISMATCH, Fl2vaManifestError, Fl2vaManifestRegistry, _normalise_sha, _read_decisions
from app.services.h3_lora_grant import check_allow_restricted

_JOB_KEYS = {"manifest_id", "lora_refs", "allow_restricted", "restricted_ack_ids", "gpu_authorized", "route_log"}
_REF_KEYS = {"id", "sha256"}


class Fl2vaPreflightError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _invalid(message: str) -> Fl2vaPreflightError:
    return Fl2vaPreflightError("PREFLIGHT_JOB_INVALID", message)


def _route_log_exists(value: Any) -> bool:
    if value is None:
        return False
    if not isinstance(value, str):
        raise _invalid("route_log must be a path string")
    try:
        return Path(value).is_file()
    except (OSError, ValueError):
        return False


def preflight(job: Any, *, registry: Any, policy: Mapping[str, Mapping[str, Any]] | None = None,
              decisions_path: Path | str | None = None, inventory_path: Path | str | None = None) -> dict[str, Any]:
    if not isinstance(registry, Fl2vaManifestRegistry):
        raise Fl2vaPreflightError("PREFLIGHT_REGISTRY_INVALID", "a Fl2vaManifestRegistry is required")
    if not (isinstance(job, dict) and {"manifest_id", "lora_refs"} <= set(job) <= _JOB_KEYS):
        raise _invalid("job must be {manifest_id, lora_refs[, allow_restricted, restricted_ack_ids, gpu_authorized, route_log]}")
    manifest_id, job_refs = job["manifest_id"], job["lora_refs"]
    if not isinstance(manifest_id, str):
        raise _invalid("manifest_id must be a string")
    if not isinstance(job_refs, list) or not all(isinstance(r, dict) and set(r) == _REF_KEYS and isinstance(r["id"], str) for r in job_refs):
        raise _invalid("lora_refs must be a list of {id, sha256}")
    if "gpu_authorized" in job and type(job["gpu_authorized"]) is not bool:
        raise _invalid("gpu_authorized must be a bool")
    log_exists = _route_log_exists(job.get("route_log"))

    # ② manifest 註冊（未註冊 fail-closed）
    entry = registry.get(manifest_id)
    if entry is None:
        raise Fl2vaPreflightError("MANIFEST_NOT_REGISTERED", f"{manifest_id!r} is not a registered manifest")

    # ① 重查政策表：註冊後政策被改（分級、restricted、缺分級）一律拒
    live: dict[str, dict[str, Any]] = {}
    for ref in entry["lora_refs"]:
        try:
            info = adapter.resolve_h3_lora({"id": ref["id"], "sha256": ref["sha256"]}, allow_restricted=True,
                                           policy=policy, inventory_path=inventory_path)
        except adapter.LoraAdapterError as exc:
            raise Fl2vaPreflightError(MISMATCH if exc.code == "LORA_RATING_MISSING" else exc.code, str(exc)) from None
        if info["content_rating"] != ref["content_rating"]:
            raise Fl2vaPreflightError(MISMATCH, f"{ref['id']} rating changed since registration")
        live[ref["id"]] = info
    if any(i["restricted"] for i in live.values()) is not entry["requires_restricted_ack"]:
        raise Fl2vaPreflightError(MISMATCH, "requires_restricted_ack no longer matches the policy table")

    # job 內的 lora_refs
    if len(job_refs) > adapter.MAX_ACTIVE_LORAS:
        raise Fl2vaPreflightError("LORA_TOO_MANY", f"at most {adapter.MAX_ACTIVE_LORAS} LoRAs")
    if len({r["id"] for r in job_refs}) != len(job_refs):
        raise Fl2vaPreflightError("LORA_DUPLICATE", "a LoRA id is listed twice")
    chosen: list[dict[str, Any]] = []
    for ref in job_refs:
        try:
            sha = _normalise_sha(ref["sha256"])
        except Fl2vaManifestError as exc:
            raise Fl2vaPreflightError(exc.code, str(exc)) from None
        info = live.get(ref["id"])
        if info is None:
            raise Fl2vaPreflightError("LORA_REF_NOT_IN_MANIFEST", f"{ref['id']} is not part of {manifest_id}")
        if sha != info["sha256"]:
            raise Fl2vaPreflightError("LORA_SHA_MISMATCH", f"{ref['id']} sha256 differs from the policy/inventory")
        chosen.append(info)

    # job 授權
    if "allow_restricted" in job:
        try:
            check_allow_restricted(job["allow_restricted"])
        except ValueError as exc:
            raise Fl2vaPreflightError("LORA_ALLOW_RESTRICTED_INVALID", str(exc)) from None
    restricted = [i for i in chosen if i["restricted"]]
    if restricted:
        if job.get("allow_restricted") is not True:
            raise Fl2vaPreflightError("LORA_RESTRICTED", "restricted LoRA needs allow_restricted=True")
        acks = job.get("restricted_ack_ids")
        missing = Fl2vaPreflightError("LORA_ACK_MISSING", "restricted_ack_ids must cover every restricted LoRA and match a decision record")
        if not (isinstance(acks, list) and all(isinstance(a, str) for a in acks)) or any(i["id"] not in acks for i in restricted):
            raise missing
        try:
            rows = _read_decisions(decisions_path)
        except Fl2vaManifestError:
            raise missing from None
        for info in restricted:
            mine = [r for r in rows if r.get("id") == info["id"]]
            if not mine or not all(r.get("confirmer") == "user" and r.get("sha256") == info["sha256"]
                                   and r.get("content_rating") == info["content_rating"] for r in mine):
                raise missing

    gpu_enabled = log_exists and job.get("gpu_authorized") is True
    return {"ok": True, "manifest_id": manifest_id, "requires_restricted_ack": bool(restricted), "gpu_enabled": gpu_enabled,
            "lora_refs": [{"id": i["id"], "sha256": i["sha256"], "content_rating": i["content_rating"]} for i in chosen]}
