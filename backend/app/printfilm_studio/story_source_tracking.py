"""K02-S1 劇本版本 → 分鏡來源追蹤（純函式；無 DB migration、無 I/O）。

資料全部放在 canvas ``doc["production"]`` JSON 內：

* ``production["scripts"][script_id] = {script_id, title, revision, source_sha256, updated_at, updated_by}``
* ``production["shots"][sid]["storyboard_source"] = {script_id, script_revision, source_sha256}``（可選；缺＝未追蹤）
* 開關 ``features.story_source_tracking``（文件頂層 ``doc["features"]``，亦接受 ``production["features"]``），預設 True；
  任一處明確為 False 即關閉：register／apply／rebind 不寫入，gate 不阻擋。

所有函式皆**不修改輸入文件**（先 deepcopy）。錯誤一律拋 ``ProductionPipelineError``，
``details["http_status"]`` 帶建議 HTTP 狀態（422／409），供 S2/S3 的呼叫端映射。

本檔刻意**不在模組載入時** import ``production_pipeline``（該檔底部會匯出本檔函式），
以避免循環匯入；錯誤類別於需要時才延遲匯入。
"""
from __future__ import annotations

import hashlib
import re
import time
from copy import deepcopy
from typing import Any

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

REASON_SOURCE_REBIND = "source rebind required"


def _err(code: str, message: str, status: int, **details: Any) -> Exception:
    from app.printfilm_studio.production_pipeline import ProductionPipelineError

    return ProductionPipelineError(code, message, details={"http_status": status, **details})


def compute_script_sha256(text: str) -> str:
    """``\\r\\n``、``\\r`` 正規化為 ``\\n``（不 strip），UTF-8 無 BOM，回傳小寫 64 hex SHA-256。"""
    if not isinstance(text, str):
        raise _err("INVALID_SCRIPT_TEXT", "script text must be a str", 422)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- helpers
def _is_sha(value: Any) -> bool:
    return isinstance(value, str) and _SHA256_RE.fullmatch(value) is not None


def _is_rev(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _flag_off(container: Any) -> bool:
    if not isinstance(container, dict):
        return False
    features = container.get("features")
    return isinstance(features, dict) and features.get("story_source_tracking") is False


def tracking_enabled(doc: Any) -> bool:
    """預設 True；文件頂層或 production 內任一處 ``features.story_source_tracking is False`` 即關閉。"""
    if not isinstance(doc, dict):
        return True
    return not (_flag_off(doc) or _flag_off(doc.get("production")))


def _validate_id(value: Any, what: str) -> str:
    sid = value.strip() if isinstance(value, str) else ""
    if not sid or not _SAFE_ID_RE.fullmatch(sid):
        raise _err(
            "INVALID_SCRIPT_ID" if what == "script_id" else "INVALID_SHOT_ID",
            f"{what} must match [A-Za-z0-9][A-Za-z0-9_-]{{0,63}}",
            422,
        )
    return sid


def _prod(doc: dict[str, Any]) -> dict[str, Any]:
    prod = doc.get("production")
    if not isinstance(prod, dict):
        prod = {}
        doc["production"] = prod
    return prod


def _scripts(doc: dict[str, Any]) -> dict[str, Any]:
    prod = _prod(doc)
    scripts = prod.get("scripts")
    if not isinstance(scripts, dict):
        scripts = {}
        prod["scripts"] = scripts
    return scripts


def _shots(doc: dict[str, Any]) -> dict[str, Any]:
    shots = _prod(doc).get("shots")
    if not isinstance(shots, dict):
        shots = {}
        _prod(doc)["shots"] = shots
    return shots


def _require_doc(document: Any) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise _err("INVALID_DOCUMENT", "document must be a dict", 422)
    return deepcopy(document)


def _current_script(doc: dict[str, Any], script_id: str) -> dict[str, Any]:
    scripts = (doc.get("production") or {}).get("scripts") if isinstance(doc.get("production"), dict) else None
    script = scripts.get(script_id) if isinstance(scripts, dict) else None
    if not isinstance(script, dict) or not _is_rev(script.get("revision")) or not _is_sha(script.get("source_sha256")):
        raise _err("INCOMPLETE_BINDING", f"script {script_id!r} is not registered", 422, script_id=script_id)
    return script


# ---------------------------------------------------------------- register
def register_script_revision(
    document: dict[str, Any],
    script_id: str,
    title: str,
    text: str,
    updated_by: str,
    *,
    now: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """登錄劇本版本，回傳 ``(new_doc, info)``。

    * 新 script → revision=1；文字（正規化後）sha 與現行相同 → **不遞增**（info["changed"]=False）；
      不同 → revision+1。
    * 文件只存 sha，不存劇本全文。
    * 開關關閉 → 不寫入，info["enabled"]=False。
    """
    doc = _require_doc(document)
    sid = _validate_id(script_id, "script_id")
    ttl = title.strip() if isinstance(title, str) else ""
    if not ttl or len(ttl) > 200:
        raise _err("INVALID_SCRIPT_TITLE", "title is required (1-200 chars)", 422)
    who = updated_by.strip() if isinstance(updated_by, str) else ""
    if not who or len(who) > 128:
        raise _err("INVALID_UPDATED_BY", "updated_by is required (1-128 chars)", 422)
    sha = compute_script_sha256(text)
    if not tracking_enabled(doc):
        return doc, {"enabled": False, "changed": False, "script": None}

    ts = time.time() if now is None else float(now)
    scripts = _scripts(doc)
    existing = scripts.get(sid)
    if isinstance(existing, dict) and _is_rev(existing.get("revision")) and _is_sha(existing.get("source_sha256")):
        previous = int(existing["revision"])
        if existing["source_sha256"] == sha:
            if existing.get("title") != ttl:
                existing["title"] = ttl
            return doc, {"enabled": True, "changed": False, "previous_revision": previous, "script": deepcopy(existing)}
        revision = previous + 1
    else:
        previous = None
        revision = 1
    entry = {
        "script_id": sid,
        "title": ttl,
        "revision": revision,
        "source_sha256": sha,
        "updated_at": ts,
        "updated_by": who,
    }
    scripts[sid] = entry
    return doc, {"enabled": True, "changed": True, "previous_revision": previous, "script": deepcopy(entry)}


# ---------------------------------------------------------------- apply
def apply_script_revision(
    document: dict[str, Any],
    script_id: str,
    affected_shot_ids: Any,
    *,
    now: float | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """依劇本現行 revision 標記受影響鏡頭，回傳 ``(new_doc, summary)``。

    * 未核准（approval_status != approved）且受影響：``stale=True, needs_update=True,
      stale_reason="script rev N affects shot"``；prompt／previs／approval_status 保留不動。
    * 已核准且受影響：僅 ``needs_update=True, stale_reason="source rebind required"``；
      approval_status／previs／video／first_frame 逐欄不變。
    * 未列入者完全不動。全部驗證在寫入前完成（任一 id 不存在 → 整批不套用）。
    """
    doc = _require_doc(document)
    sid = _validate_id(script_id, "script_id")
    if not tracking_enabled(doc):
        return doc, {"enabled": False, "script_id": sid, "script_revision": None, "marked_unapproved": [],
                     "marked_approved": [], "unchanged": []}
    script = _current_script(doc, sid)
    rev = int(script["revision"])
    if isinstance(affected_shot_ids, (str, bytes)) or not hasattr(affected_shot_ids, "__iter__"):
        raise _err("INVALID_AFFECTED_SHOTS", "affected_shot_ids must be a list of shot ids", 422)
    ordered: list[str] = []
    for raw in affected_shot_ids:
        shot_id = _validate_id(raw, "shot_id")
        if shot_id not in ordered:
            ordered.append(shot_id)
    shots = _shots(doc)
    for shot_id in ordered:
        shot = shots.get(shot_id)
        if not isinstance(shot, dict):
            raise _err("SHOT_NOT_FOUND", f"shot {shot_id!r} does not exist", 422, shot_id=shot_id)
        src = shot.get("storyboard_source")
        if isinstance(src, dict) and src.get("script_id") not in (None, sid):
            raise _err(
                "SCRIPT_MISMATCH",
                f"shot {shot_id!r} is bound to script {src.get('script_id')!r}, not {sid!r}",
                422,
                shot_id=shot_id,
            )
    ts = time.time() if now is None else float(now)
    marked_unapproved: list[str] = []
    marked_approved: list[str] = []
    for shot_id in ordered:
        shot = shots[shot_id]
        if shot.get("approval_status") == "approved":
            shot["needs_update"] = True
            shot["stale_reason"] = REASON_SOURCE_REBIND
            marked_approved.append(shot_id)
        else:
            shot["stale"] = True
            shot["needs_update"] = True
            shot["stale_reason"] = f"script rev {rev} affects shot"
            marked_unapproved.append(shot_id)
    return doc, {
        "enabled": True,
        "script_id": sid,
        "script_revision": rev,
        "source_sha256": script["source_sha256"],
        "marked_unapproved": marked_unapproved,
        "marked_approved": marked_approved,
        "unchanged": [s for s in shots if s not in ordered],
        "applied_at": ts,
    }


# ---------------------------------------------------------------- rebind
def rebind_shot_source(
    document: dict[str, Any],
    shot_id: str,
    script_id: str,
    expected_script_revision: Any,
    expected_script_sha256: Any,
    reapprove: bool = False,
) -> dict[str, Any]:
    """把鏡頭來源綁到劇本**現行**版本（人工重新綁定／首次綁定），回傳 new_doc。

    驗證：script_id 已登錄（否則 422 INCOMPLETE_BINDING）；expected sha 為 64 位小寫 hex
    （否則 422 INVALID_SCRIPT_SHA）；expected revision/sha 必須等於劇本現行值
    （否則 409 STALE_STORYBOARD，不得綁到過期版本）。成功後清除 needs_update 與本模組寫入的
    stale 標記（stale_reason 為 script rev…／source rebind required 才清；其他上游原因保留）。
    approval_status 只有 ``reapprove=True`` 才改為 approved；previs／video／first_frame 一律不動。
    """
    doc = _require_doc(document)
    shot_key = _validate_id(shot_id, "shot_id")
    sid = _validate_id(script_id, "script_id")
    if not tracking_enabled(doc):
        return doc
    script = _current_script(doc, sid)
    if not _is_sha(expected_script_sha256):
        raise _err("INVALID_SCRIPT_SHA", "expected_script_sha256 must be 64 lowercase hex", 422)
    if not _is_rev(expected_script_revision):
        raise _err("INCOMPLETE_BINDING", "expected_script_revision must be an integer >= 1", 422)
    shot = _shots(doc).get(shot_key)
    if not isinstance(shot, dict):
        raise _err("SHOT_NOT_FOUND", f"shot {shot_key!r} does not exist", 422, shot_id=shot_key)
    if int(expected_script_revision) != int(script["revision"]) or expected_script_sha256 != script["source_sha256"]:
        raise _err(
            "STALE_STORYBOARD",
            f"script {sid!r} is at rev {script['revision']}, rebind requested rev {expected_script_revision}",
            409,
            shot_id=shot_key,
        )
    shot["storyboard_source"] = {
        "script_id": sid,
        "script_revision": int(script["revision"]),
        "source_sha256": script["source_sha256"],
    }
    shot["needs_update"] = False
    reason = shot.get("stale_reason")
    if isinstance(reason, str) and (reason.startswith("script rev ") or reason == REASON_SOURCE_REBIND):
        shot["stale_reason"] = ""
        shot["stale"] = False
    if reapprove:
        shot["approval_status"] = "approved"
    return doc


# ---------------------------------------------------------------- gate
def resolve_storyboard_gate(
    document: dict[str, Any],
    shot: dict[str, Any],
    expected_script_revision: Any = None,
    expected_script_sha256: Any = None,
) -> dict[str, Any]:
    """派發前的分鏡來源閘門（唯讀）。放行回 dict，否則拋 ProductionPipelineError。

    * 開關關閉或舊檔（無 storyboard_source 且未被標待更新）→ ``{"source_tracked": False}`` 放行。
    * 已追蹤但 script_id／revision 缺或無效、script 未登錄 → 422 INCOMPLETE_BINDING；sha 非 64 hex → 422 INVALID_SCRIPT_SHA。
    * 已核准且（needs_update、或與現行劇本／請求不符）→ 409 STALE_STORYBOARD。
    * 未核准且（needs_update、或不符）→ 409 SHOT_NEEDS_UPDATE。
    * 已追蹤但請求未帶 expected_* → 422 INCOMPLETE_BINDING（不得推定）。
    * needs_update 檢查先於「請求缺 expected」檢查：已被標記的鏡頭無論呼叫端帶什麼都不放行。
    """
    if not tracking_enabled(document):
        return {"source_tracked": False, "tracking_disabled": True}
    if not isinstance(shot, dict):
        raise _err("SHOT_NOT_FOUND", "shot is required", 422)
    approved = shot.get("approval_status") == "approved"
    flagged = shot.get("needs_update") is True
    blocked_code = "STALE_STORYBOARD" if approved else "SHOT_NEEDS_UPDATE"

    def _blocked(message: str) -> Exception:
        return _err(blocked_code, message, 409)

    src = shot.get("storyboard_source")
    if src is None:
        if flagged:  # 未追蹤但已被明確標待更新：不得靜默放行
            raise _blocked("shot is flagged needs_update (no storyboard_source bound)")
        return {"source_tracked": False}
    if not isinstance(src, dict):
        raise _err("INCOMPLETE_BINDING", "storyboard_source must be an object", 422)
    script_id = src.get("script_id")
    if not isinstance(script_id, str) or not _SAFE_ID_RE.fullmatch(script_id):
        raise _err("INCOMPLETE_BINDING", "storyboard_source.script_id missing or invalid", 422)
    if not _is_rev(src.get("script_revision")):
        raise _err("INCOMPLETE_BINDING", "storyboard_source.script_revision missing or invalid", 422)
    if src.get("source_sha256") is None:
        raise _err("INCOMPLETE_BINDING", "storyboard_source.source_sha256 missing", 422)
    if not _is_sha(src.get("source_sha256")):
        raise _err("INVALID_SCRIPT_SHA", "storyboard_source.source_sha256 must be 64 lowercase hex", 422)
    script = _current_script(document, script_id)  # 未登錄 → 422 INCOMPLETE_BINDING

    if flagged:
        raise _blocked(f"shot needs update for script {script_id!r} (rev {script['revision']})")
    if expected_script_revision is None or expected_script_sha256 is None:
        raise _err("INCOMPLETE_BINDING", "expected_script_revision and expected_script_sha256 are required", 422)
    if not _is_sha(expected_script_sha256):
        raise _err("INVALID_SCRIPT_SHA", "expected_script_sha256 must be 64 lowercase hex", 422)
    if not _is_rev(expected_script_revision):
        raise _err("INCOMPLETE_BINDING", "expected_script_revision must be an integer >= 1", 422)
    if int(src["script_revision"]) != int(script["revision"]) or src["source_sha256"] != script["source_sha256"]:
        raise _blocked(
            f"shot bound to script {script_id!r} rev {src['script_revision']}, current is rev {script['revision']}"
        )
    if int(expected_script_revision) != int(src["script_revision"]) or expected_script_sha256 != src["source_sha256"]:
        raise _blocked("requested script binding does not match the shot's storyboard_source")
    return {
        "source_tracked": True,
        "script_id": script_id,
        "script_revision": int(src["script_revision"]),
        "source_sha256": src["source_sha256"],
    }
