"""S3：正式影片派發服務（REST 與 MCP 共用，唯一入口）。

流程（單一交易，由呼叫端提交；任何錯誤由呼叫端回滾，Pending 與 TaskRun 不會單獨留下）：
  專案存取驗證 → 確認 Project Owner → 鎖定 Canvas 文件 → 驗證 Shot／Previs SHA256／分鏡修訂
  → prepare_video_generation（能力檢查）→ 既有 enqueue_generation 建立 TaskRun（帶 payload.production）
  → mark_video_pending → 文件版本 CAS → 審計事件。

計費歸屬（已確認的架構決策，不信任前端傳入）：
  * Billing Owner = DramaProject.user_id（Project Owner）。既有計費流程以 TaskRun.requested_by 的個人錢包
    為準，故以 Project Owner 作為建立任務的使用者；沿用既有預算檢查／預扣／結算，不另建計費引擎。
  * Operator = 已認證且通過專案權限驗證的使用者，記錄於 payload.production.operator_user_id 與審計事件。
  * Admin 僅是管理角色：既不自動取得專案權限，也不會成為計費主體（計費主體恆為專案所有者）。
  * 無法確認 Project Owner（不存在或已停用）時拒絕派發。
"""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models_drama import DramaProject
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.models_tasks import TaskRun
from app.printfilm_studio.project_paths import (
    PROJECT_FILE_REQUIRED_MESSAGE,
    ProjectPathError,
    resolve_project_file,
    resolve_project_reference,
)
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    VIDEO_TASK_ACTIVE,
    get_dispatchable_shots,
    first_frame_is_approved,
    mark_video_pending,
    prepare_video_generation,
    resolve_storyboard_gate,
    validate_shot_id,
)
from app.services import storage
from app.services.production_writeback import build_production_payload, production_task_id
from app.services.tasks.service import append_task_event

logger = logging.getLogger("app.printfilm_studio.production_dispatch")

# ProductionPipelineError.code → HTTP 狀態：過期綁定／互斥為 409，其餘輸入問題為 422，找不到為 404。
_STATUS_BY_CODE = {
    "SHOT_NOT_FOUND": 404,
    "STALE_VIDEO_TASK": 409,
    "STALE_UPSTREAM_ASSET": 409,
    "STALE_PREVIS": 409,
    "SHOT_TASK_IN_FLIGHT": 409,
    "ASSET_REVISION_MISMATCH": 409,
    # G3-S3：首幀綁定（S2 於 production_pipeline 擲出；此處僅補狀態碼映射）
    "STALE_FIRST_FRAME": 409,
    "FIRST_FRAME_REQUIRED": 409,
    # K02-S2：劇本版本→分鏡來源閘門（S1 於 story_source_tracking 擲出；此處僅補狀態碼映射）
    "STALE_STORYBOARD": 409,
    "SHOT_NEEDS_UPDATE": 409,
    # H3-1：節拍表（未建表／節拍仍被鏡頭引用）
    "BEATS_NOT_BUILT": 409,
    "BEAT_IN_USE": 409,
    # H3-2：六段 prompt（未建／鏡頭不可回溯）
    "SIX_SECTION_NOT_BUILT": 409,
    "SHOT_NOT_TRACEABLE": 409,
    # H3-3：對白須掛在已綁節拍的鏡頭；連戲目標失效／已存對白損壞（皆不輸出 prompt）
    "SHOT_BEAT_REQUIRED": 409,
    "CONTINUITY_BROKEN": 409,
    "DIALOGUE_INVALID_STORED": 409,
    "CONTINUITY_INVALID_STORED": 409,
    # H3-4：參考槽位——已存 bundle 損壞（渲染層重驗）
    "SLOT_INVALID_STORED": 409,
    "INCOMPLETE_BINDING": 422,
    "INVALID_SCRIPT_SHA": 422,
    "SCRIPT_NOT_FOUND": 422,
}


class ProductionDispatchError(Exception):
    """派發被拒絕：code 為穩定機器碼，status 為對應 HTTP 狀態（MCP 轉為 JSON-RPC 錯誤）。"""

    def __init__(self, code: str, message: str, status: int = 422):
        self.code, self.status, self.message = code, status, message
        super().__init__(f"{code}: {message}")


def _from_pipeline(exc: ProductionPipelineError) -> ProductionDispatchError:
    return ProductionDispatchError(exc.code, str(exc).split(": ", 1)[-1], _STATUS_BY_CODE.get(exc.code, 422))


# ---------------------------------------------------------------------------
# 角色參考圖實掛（審計 P0-1：派發丟掉角色參考）
#
# prepare_video_generation 每資產只取一張 media_url；此處改由派發層從角色資產的
# reference_slots 完整提取、去重、上限 9 張，組裝 <Subject N> 綁定後隨派發參數
# 送出，並於回傳結果回報 attached_reference_images（實掛清單）。
# 宣告需要角色一致性卻無參考圖、或目標 provider 不支援參考圖時一律 fail-closed
# 拒發，絕不靜默丟棄參考圖。
# ---------------------------------------------------------------------------

from app.services.media_ref_limits import MAX_REFERENCE_IMAGES, cap_url_list


def _reference_urls_from_slots(slots) -> list[str]:
    """接受多種 reference_slots 形狀（list[str] / list[{url|media_url|path|image}] / dict），抽出 URL 清單。"""
    out: list[str] = []
    if isinstance(slots, dict):
        for value in slots.values():
            out.extend(_reference_urls_from_slots(value))
    elif isinstance(slots, (list, tuple)):
        for item in slots:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict):
                for key in ("url", "media_url", "path", "image", "image_url", "href"):
                    value = item.get(key)
                    if isinstance(value, str) and value.strip():
                        out.append(value.strip())
                        break
    return out


def shot_requires_character_consistency(shot: dict[str, Any]) -> bool:
    """鏡頭是否宣告需要角色一致性（多種旗標皆視為需要，缺省不算需要）。"""
    if not isinstance(shot, dict):
        return False
    for key in ("requires_character_consistency", "character_consistency", "require_character_refs"):
        if shot.get(key) is True:
            return True
    characters = shot.get("characters") or shot.get("character_ids")
    if isinstance(characters, (list, tuple)) and len(characters) > 0:
        return True
    return False


def extract_character_reference_images(shot: dict[str, Any], assets: dict[str, Any],
                                       *, limit: int = MAX_REFERENCE_IMAGES) -> list[str]:
    """從 shot 綁定資產的 reference_slots 完整提取參考圖（去重、上限 limit=9）。

    每個綁定資產依 locked revision 存在即提取；缺 reference_slots 時退回該資產
    的 media_url（單張）以維持舊行為，但不憑空產生參考圖。
    """
    if not isinstance(shot, dict) or not isinstance(assets, dict):
        return []
    urls: list[str] = []
    for aid in (shot.get("asset_revisions") or {}):
        asset = assets.get(aid)
        if not isinstance(asset, dict):
            continue
        slot_urls = _reference_urls_from_slots(asset.get("reference_slots"))
        if not slot_urls and isinstance(asset.get("media_url"), str) and asset["media_url"].strip():
            slot_urls = [asset["media_url"].strip()]
        urls.extend(slot_urls)
    return cap_url_list(urls, limit=limit)


def build_subject_bindings(shot: dict[str, Any], assets: dict[str, Any]) -> list[dict[str, Any]]:
    """組裝 <Subject N> 角色綁定資訊（供提示詞與音色綁定）。"""
    if not isinstance(shot, dict) or not isinstance(assets, dict):
        return []
    bindings: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for index, aid in enumerate(sorted((shot.get("asset_revisions") or {}).keys()), start=1):
        asset = assets.get(aid)
        if not isinstance(asset, dict):
            continue
        character_id = str(asset.get("character_id") or asset.get("kind") or "")
        key = (character_id, aid)
        if key in seen:
            continue
        seen.add(key)
        bindings.append({
            "index": index,
            "subject": f"<Subject {index}>",
            "character_id": character_id,
            "asset_id": aid,
            "label": str(asset.get("name") or ""),
        })
    return bindings


def _assert_references_belong_to_project(urls: list[str], project_id: Any) -> None:
    """下游（ark／adapters）會把本機 URL 映射成檔案讀取並轉送外部供應商：每一張都必須屬於目前專案。

    真正的外部 http(s) URL（下游不讀本機檔）維持原行為；其餘一律 fail-closed，訊息一致。
    """
    try:
        pid = int(project_id)
    except (TypeError, ValueError):
        pid = -1  # 無法判定專案：本機參考一律不屬於任何專案（fail-closed），外部 URL 維持原行為
    for url in urls:
        try:
            resolve_project_reference(pid, url)
        except ProjectPathError:
            raise ProductionDispatchError(
                "MISSING_LOCKFACE_IMAGE", PROJECT_FILE_REQUIRED_MESSAGE, 422
            ) from None


def resolve_character_references(document: dict[str, Any], shot: dict[str, Any],
                                 plan: dict[str, Any], model_id: str,
                                 *, project_id: int | None = None) -> dict[str, Any]:
    """派發層角色參考圖解析：實掛清單＋<Subject N> 綁定；不符條件 fail-closed。

    回傳 {"reference_images": [...], "subject_bindings": [...], "attached_reference_images": [...]}
    擲出 ProductionDispatchError：
      * MISSING_CHARACTER_REFERENCE：宣告需要一致性但實際參考圖為空
      * REFERENCE_IMAGES_UNSUPPORTED：有參考圖但目標 provider 不支援（如 sd.cpp）
      * INVALID_VIDEO_MODEL：無法取得模型策略
      * MISSING_LOCKFACE_IMAGE：參考圖指向本機檔案但不屬於目前專案（他專案、路徑跳轉、符號連結、缺檔、file:// 等）
        project_id 未提供時取 document.production.project_id；仍無法判定即 fail-closed 拒發。
    """
    from app.services.media_models import get_strategy

    production = document.get("production") if isinstance(document, dict) else None
    assets = (production or {}).get("assets") or {}
    try:
        strategy = get_strategy(model_id)
    except Exception as exc:  # noqa: BLE001 - 未知模型一律拒發
        raise ProductionDispatchError("INVALID_VIDEO_MODEL", f"model {model_id!r} is not a usable video strategy", 422) from exc
    max_ref = int(getattr(strategy, "max_reference_images", 0) or 0)
    requires = shot_requires_character_consistency(shot)
    refs = extract_character_reference_images(shot, assets)

    if requires and not refs:
        raise ProductionDispatchError(
            "MISSING_CHARACTER_REFERENCE",
            f"shot requires character consistency but no reference images are available",
            422,
        )
    if refs and max_ref <= 0:
        raise ProductionDispatchError(
            "REFERENCE_IMAGES_UNSUPPORTED",
            f"video model {model_id!r} does not support reference images; refusing to drop character refs",
            422,
        )

    params = plan.get("parameters") if isinstance(plan, dict) else None
    base = list((params or {}).get("reference_images") or [])
    merged = cap_url_list(base + refs, limit=max_ref if max_ref > 0 else MAX_REFERENCE_IMAGES)
    _assert_references_belong_to_project(merged, project_id if project_id is not None else (production or {}).get("project_id"))
    return {
        "reference_images": merged,
        "subject_bindings": build_subject_bindings(shot, assets),
        "attached_reference_images": list(merged),
    }


async def _project_and_owner(
    db: AsyncSession, project_id: int, operator: User, *, lock: bool = True
) -> tuple[DramaProject, User]:
    """載入專案（lock=True 時以行鎖序列化同專案派發）、驗證 Operator 專案權限、確認 Project Owner。"""
    from fastapi import HTTPException

    from app.printfilm_studio import ensure_enabled
    from app.printfilm_studio.sharing import require_canvas_access

    ensure_enabled()
    stmt = select(DramaProject).where(DramaProject.id == int(project_id)).execution_options(populate_existing=True)
    project = await db.scalar(stmt.with_for_update() if lock else stmt)
    if project is None:
        raise ProductionDispatchError("PROJECT_NOT_FOUND", "project does not exist", 404)
    try:
        await require_canvas_access(db, project, operator.id)
    except HTTPException:
        raise ProductionDispatchError("PERMISSION_DENIED", "operator has no access to this project", 403) from None
    owner = await db.get(User, int(project.user_id)) if project.user_id is not None else None
    if owner is None or getattr(owner, "closed_at", None) is not None:
        raise ProductionDispatchError("BILLING_OWNER_UNRESOLVED", "project owner cannot be confirmed; dispatch rejected", 409)
    return project, owner


def _verified_previs_file(shot: dict[str, Any], shot_id: str, project_id: int) -> Path:
    """Previs 必須存在、未過期、位於「目前專案」媒體目錄（非他專案／符號連結），且檔案雜湊與登記一致。

    路徑歸屬由 project_paths 先行判定；路徑不合法與檔案不存在回傳同一錯誤，不透露他專案檔案是否存在。
    """
    previs = shot.get("previs")
    if not isinstance(previs, dict) or not previs.get("sha256") or previs.get("stale"):
        raise ProductionDispatchError("PREVIS_REQUIRED", f"shot {shot_id!r} requires a current previs before video generation", 422)
    try:
        resolved = resolve_project_file(project_id, str(previs.get("artifact_path") or ""))
    except ProjectPathError:
        raise ProductionDispatchError(
            "MISSING_LOCKFACE_IMAGE", PROJECT_FILE_REQUIRED_MESSAGE, 422
        ) from None
    try:
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    except OSError:
        digest = ""
    if digest != previs["sha256"]:
        raise ProductionDispatchError("PREVIS_ARTIFACT_MISMATCH", f"previs artifact of shot {shot_id!r} is missing or altered", 409)
    return resolved


# ---------------------------------------------------------------------------
# G3-S3：首幀閘門與注入（設計 G3_DESIGN_V1_1 §1/§2）
#
# shot.first_frame 存在（S2 約定：存在即強制綁定；舊文件無此欄，行為完全不變）時：
#   stale → STALE_FIRST_FRAME 409
#   expected_first_frame_sha256 缺 → INCOMPLETE_BINDING 422
#   未核准（first_frame_is_approved：approved 且 approved_sha256==sha256）→ FIRST_FRAME_NOT_APPROVED 409
#   expected 與目前 sha256 不符 → STALE_FIRST_FRAME 409
#   檔案缺失/路徑不屬本專案 → MISSING_FIRST_FRAME_ASSET 422；雜湊與登記不符 → FIRST_FRAME_ARTIFACT_MISMATCH 409
# 全部在 enqueue_generation 之前完成；通過後 files=[first_frame_file] 取代 [previs_file]
# （previs 仍須通過驗證，因其 sha 是 video_task／record 的綁定錨）。
# first_frame.artifact_path：專案相對路徑（與 previs.artifact_path 同慣例；假設見 G3_S3_REPORT）。
# ---------------------------------------------------------------------------


def _verified_first_frame_file(first_frame: dict[str, Any], shot_id: str, project_id: int) -> Path:
    """首幀檔必須存在、位於「目前專案」媒體目錄，且雜湊與登記 sha256 一致（仿 _verified_previs_file）。

    路徑不合法與檔案不存在回傳同一錯誤，不透露他專案檔案是否存在。
    """
    try:
        resolved = resolve_project_file(project_id, str(first_frame.get("artifact_path") or ""))
    except ProjectPathError:
        raise ProductionDispatchError(
            "MISSING_FIRST_FRAME_ASSET", f"first frame file of shot {shot_id!r} is missing", 422
        ) from None
    try:
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    except OSError:
        raise ProductionDispatchError(
            "MISSING_FIRST_FRAME_ASSET", f"first frame file of shot {shot_id!r} is missing", 422
        ) from None
    if digest != first_frame.get("sha256"):
        raise ProductionDispatchError(
            "FIRST_FRAME_ARTIFACT_MISMATCH", f"first frame artifact of shot {shot_id!r} is altered", 409
        )
    return resolved


def _reverify_first_frame_file(path: Path, expected_sha256: str, shot_id: str) -> None:
    """TOCTOU：驗檔後、enqueue 前（及 enqueue 後）再算一次雜湊；不符即拒（呼叫端交易回滾）。"""
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        digest = ""
    if digest != expected_sha256:
        raise ProductionDispatchError(
            "FIRST_FRAME_ARTIFACT_MISMATCH", f"first frame artifact of shot {shot_id!r} changed during dispatch", 409
        )


def _read_turnaround_lock(project_id: int, character_id: Any) -> Any:
    """預設鎖讀取器：自 turnaround 服務讀取角色鎖臉／三視圖鎖定記錄（lazy import 避免模組載入副作用）。"""
    from app.services.character_turnaround_service import _read_lock
    return _read_lock(project_id, character_id)


def _character_lock_key(raw: Any) -> str | None:
    """正規化角色參照：只收數字（int ≥ 0 或純 ASCII 數字字串）——S-x2 P3：鎖檔路徑由
    拼接構成，拼接前必經數字驗證（非法參照 fail-closed，防路徑注入）；dict 取
    character_id/id；bool／float／其餘型別一律不識別（None，呼叫端拒發）。"""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return str(raw) if raw >= 0 else None
    if isinstance(raw, str):
        return raw if raw and raw.isascii() and raw.isdigit() else None
    if isinstance(raw, dict):
        for key in ("character_id", "id"):
            value = raw.get(key)
            if isinstance(value, bool):
                continue
            if isinstance(value, int) and value >= 0:
                return str(value)
            if isinstance(value, str) and value and value.isascii() and value.isdigit():
                return value
    return None


def resolve_character_lock_gate(
    shot: dict[str, Any], shot_id: str, project_id: int,
    *, lock_reader: Callable[[int, Any], Any] | None = None,
) -> list[dict[str, Any]]:
    """S-x2 W2：角色鎖臉證據閘——shot 宣告的每個角色必須有已鎖定的鎖臉／三視圖證據
    （LockRecord 存在、屬該角色、含至少一張帶 sha256 的核准影像）；任一缺漏即
    fail-closed 拒發（全部在 enqueue_generation 之前完成）。

    角色參照由伺服端正規化（shot.characters／character_ids 聯集去重；dict 取
    character_id/id；只收數字，P3），不 trusting 前端自報鎖；lock_reader 為可注入樁
    （測試用），預設讀 turnaround 服務鎖檔。
    錯誤碼：CHARACTER_LOCK_MISSING 422（無證據／無核准影像）、CHARACTER_LOCK_MISMATCH 409
    （證據屬他角色）、CHARACTER_LOCK_EVIDENCE_INVALID 422（參照不識別／核准影像缺 sha256）。
    """
    # S-x2 P2：characters／character_ids 兩欄位聯集去重（保序）——任一欄位存在即逐一驗證；
    # characters=[] 不再因 is-None 判斷跳過 character_ids。
    merged: list[Any] = []
    for field in ("characters", "character_ids"):
        value = shot.get(field)
        if value is None:
            continue
        if not isinstance(value, (list, tuple)):
            raise ProductionDispatchError("CHARACTER_LOCK_EVIDENCE_INVALID", f"shot {shot_id!r} declares non-list {field}", 422)
        merged.extend(value)
    if shot.get("characters") is None and shot.get("character_ids") is None:
        return []
    reader = lock_reader if lock_reader is not None else _read_turnaround_lock
    refs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in merged:
        cid = _character_lock_key(raw)
        if cid is None:
            raise ProductionDispatchError("CHARACTER_LOCK_EVIDENCE_INVALID", f"shot {shot_id!r} has an unrecognized character reference", 422)
        if cid in seen:
            continue
        seen.add(cid)
        record = reader(project_id, cid)
        if record is None:
            raise ProductionDispatchError("CHARACTER_LOCK_MISSING", f"character {cid!r} of shot {shot_id!r} has no locked face-lock/turnaround evidence", 422)
        record_cid = getattr(record, "character_id", None)
        if record_cid is None and isinstance(record, dict):
            record_cid = record.get("character_id")
        if record_cid is None or str(record_cid) != cid:
            raise ProductionDispatchError("CHARACTER_LOCK_MISMATCH", f"lock evidence of shot {shot_id!r} does not belong to character {cid!r}", 409)
        images = getattr(record, "approved_images", None)
        if images is None and isinstance(record, dict):
            images = record.get("approved_images")
        if not isinstance(images, (list, tuple)) or not images:
            raise ProductionDispatchError("CHARACTER_LOCK_MISSING", f"character {cid!r} of shot {shot_id!r} has no approved lockface image", 422)
        for image in images:
            digest = image.get("sha256") if isinstance(image, dict) else None
            if not isinstance(digest, str) or not digest:
                raise ProductionDispatchError("CHARACTER_LOCK_EVIDENCE_INVALID", f"approved image of character {cid!r} lacks sha256", 422)
        refs.append({"character_id": cid, "locked": True})
    return refs


def resolve_first_frame_gate(
    shot: dict[str, Any], shot_id: str, project_id: int, expected_first_frame_sha256: str | None
) -> dict[str, Any] | None:
    """依序執行首幀閘門。通過回 {"path": Path, "sha256": str}。

    S-x2 W3：首幀綁定必填——無 first_frame 的舊鏡頭不再放行（FIRST_FRAME_REQUIRED 409，
    fail-closed；不再是「存在才強制」的可選綁定）。
    """
    first_frame = shot.get("first_frame")
    if first_frame is None:
        raise ProductionDispatchError(
            "FIRST_FRAME_REQUIRED",
            f"shot {shot_id!r} has no bound first frame; video generation requires an approved first frame",
            409,
        )
    if not isinstance(first_frame, dict) or first_frame.get("stale"):
        raise ProductionDispatchError("STALE_FIRST_FRAME", f"first frame of shot {shot_id!r} is stale or invalid", 409)
    if not expected_first_frame_sha256:
        raise ProductionDispatchError(
            "INCOMPLETE_BINDING", "expected_first_frame_sha256 is required when the shot has a first frame", 422
        )
    if not first_frame_is_approved(shot):
        raise ProductionDispatchError(
            "FIRST_FRAME_NOT_APPROVED", f"first frame of shot {shot_id!r} is not approved for this sha256", 409
        )
    current = first_frame.get("sha256")
    if not current or expected_first_frame_sha256 != current:
        raise ProductionDispatchError("STALE_FIRST_FRAME", f"first frame of shot {shot_id!r} changed (stale expected SHA256)", 409)
    return {"path": _verified_first_frame_file(first_frame, shot_id, project_id), "sha256": current}


async def dispatch_production_video(
    db: AsyncSession,
    *,
    operator: User,
    project_id: int,
    shot_id: str,
    model_id: str,
    expected_previs_sha256: str,
    expected_storyboard_revision: int,
    resolution: str = "480p",
    aspect_ratio: str = "16:9",
    generate_audio: bool = False,
    client_request_id: str | None = None,
    retry_of: str | None = None,
    expected_first_frame_sha256: str | None = None,
    expected_script_revision: int | None = None,
    expected_script_sha256: str | None = None,
) -> dict[str, Any]:
    """派發單一 Shot 的影片生成（不提交交易）；成功回傳任務識別與歸屬。

    client_request_id：同一專案內相同請求識別碼的重送回放既有任務，不再建立 TaskRun／不重複計費。
    retry_of：正式重試（S4）。須為該 Shot 目前已終止且可重試的任務；以新 task_id 重新派發。
    """
    from app.services.studio_generation import enqueue_generation

    if not expected_previs_sha256 or expected_storyboard_revision is None:
        raise ProductionDispatchError("INCOMPLETE_BINDING", "expected_previs_sha256 and expected_storyboard_revision are required", 422)
    try:
        sid = validate_shot_id(shot_id)
    except ProductionPipelineError as exc:
        raise _from_pipeline(exc) from None

    project, owner = await _project_and_owner(db, project_id, operator)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument)
        .where(PrintfilmStudioCanvasDocument.project_id == project.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ProductionDispatchError("CANVAS_NOT_FOUND", "project has no production canvas", 404)
    document, version = dict(row.document or {}), int(row.document_version)
    shot = ((document.get("production") or {}).get("shots") or {}).get(sid)
    if not isinstance(shot, dict):
        raise ProductionDispatchError("SHOT_NOT_FOUND", f"shot {sid!r} does not exist", 404)
    # K02-S2：分鏡來源閘門（劇本版本）。置於審批閘門之前，使「未核准且受影響」得到明確的
    # SHOT_NEEDS_UPDATE 409；無 storyboard_source 的舊鏡頭放行（source_tracked=False，行為不變）。
    try:
        storyboard_gate = resolve_storyboard_gate(document, shot, expected_script_revision, expected_script_sha256)
    except ProductionPipelineError as exc:
        raise _from_pipeline(exc) from None
    # 審批與派發閘門：只允許派發 approval_status == 'approved' 且 execution_mode != 'skip' 的鏡頭。
    if shot.get("approval_status") != "approved":
        raise ProductionDispatchError(
            "SHOT_NOT_APPROVED",
            f"shot {sid!r} is not approved (approval_status={shot.get('approval_status')!r}); 僅可派發已核准鏡頭",
            403,
        )
    if shot.get("execution_mode") == "skip":
        raise ProductionDispatchError(
            "SHOT_SKIPPED",
            f"shot {sid!r} is marked execution_mode='skip'; 跳過鏡頭不得派發影片生成",
            422,
        )
    request_key = (client_request_id or "").strip()[:128] or None
    if request_key:
        replay = await db.scalar(
            select(TaskRun).where(
                TaskRun.drama_project_id == project.id, TaskRun.domain == "studio", TaskRun.task_type == "tool_video",
                TaskRun.client_request_id == request_key,
            )
        )
        if replay is not None:
            prod = (replay.payload or {}).get("production") or {}
            if prod.get("shot_id") != sid:
                raise ProductionDispatchError("REQUEST_ID_CONFLICT", "client_request_id was used for another shot", 409)
            return {
                "task_id": prod.get("task_id"), "platform_task_id": int(replay.id), "status": replay.status, "replayed": True,
                "project_id": project.id, "shot_id": sid, "previs_sha256": prod.get("previs_sha256"),
                "storyboard_revision": prod.get("storyboard_revision"), "billing_owner_id": prod.get("billing_owner_id"),
                "operator_user_id": prod.get("operator_user_id"), "document_version": version,
                "first_frame_sha256": prod.get("first_frame_sha256"),
            }
    attempt = 1
    if retry_of:
        from app.printfilm_studio.production_lifecycle import apply_retry_preconditions

        document, attempt = await apply_retry_preconditions(db, document, project_id=project.id, shot_id=sid, retry_of=retry_of)
        shot = document["production"]["shots"][sid]
    current = shot.get("video_task")
    if isinstance(current, dict) and current.get("status") in VIDEO_TASK_ACTIVE:
        raise ProductionDispatchError(
            "SHOT_TASK_IN_FLIGHT", f"shot {sid!r} already has an active video task {current.get('task_id')!r}", 409
        )
    previs_file = _verified_previs_file(shot, sid, project.id)
    previs_sha = shot["previs"]["sha256"]
    if expected_previs_sha256 != previs_sha:
        raise ProductionDispatchError("STALE_VIDEO_TASK", f"previs of shot {sid!r} changed (stale expected SHA256)", 409)
    if int(expected_storyboard_revision) != int(shot["revision"]):
        raise ProductionDispatchError("STALE_VIDEO_TASK", f"storyboard revision of shot {sid!r} changed", 409)
    # S-x2 W2：角色鎖臉證據閘（先於首幀閘；全部在 enqueue_generation 之前）。
    resolve_character_lock_gate(shot, sid, project.id)
    # G3-S3：首幀閘門（全部在 enqueue_generation 之前）；S-x2 W3：無 first_frame 一律拒（FIRST_FRAME_REQUIRED）。
    first_frame_gate = resolve_first_frame_gate(shot, sid, project.id, expected_first_frame_sha256)
    first_frame_sha = first_frame_gate["sha256"] if first_frame_gate else None

    try:
        plan = prepare_video_generation(
            document, project_id=project.id, shot_id=sid, model_id=model_id,
            resolution=resolution, aspect_ratio=aspect_ratio, generate_audio=generate_audio,
        )
    except ProductionPipelineError as exc:
        raise _from_pipeline(exc) from None
    params = plan["parameters"]

    # 審計 P0-1：從角色資產 reference_slots 完整提取參考圖並 <Subject N> 綁定，
    # 不符條件（缺圖／provider 不支援）一律 fail-closed 拒發，不靜默丟棄。
    binding = resolve_character_references(document, shot, plan, model_id, project_id=project.id)
    params = dict(params)
    params["reference_images"] = binding["reference_images"]
    params["subject_bindings"] = binding["subject_bindings"]
    attached_reference_images = list(binding["attached_reference_images"])
    subject_bindings = list(binding["subject_bindings"])

    production = build_production_payload(
        project_id=project.id, shot_id=sid, previs_sha256=previs_sha, storyboard_revision=int(shot["revision"])
    )
    production.update({"billing_owner_id": int(owner.id), "operator_user_id": int(operator.id), "attempt": attempt})
    if storyboard_gate.get("source_tracked"):  # 無追蹤（舊檔）時不改 payload 形狀
        production["storyboard_source"] = {
            "script_id": storyboard_gate["script_id"],
            "script_revision": storyboard_gate["script_revision"],
            "source_sha256": storyboard_gate["source_sha256"],
        }
    if first_frame_sha:  # 無首幀時不改 TaskRun.payload.production 的既有形狀（舊路徑不變）
        production["first_frame_sha256"] = first_frame_sha
    if retry_of:
        production["retry_of"] = retry_of
    # 有已核准首幀：以首幀取代 previs 作為 I2V 首幀（reference_images／<Subject N> 不變）。
    if first_frame_gate is not None:
        _reverify_first_frame_file(first_frame_gate["path"], first_frame_sha, sid)  # TOCTOU：enqueue 前重驗
    dispatch_files = [first_frame_gate["path"]] if first_frame_gate is not None else [previs_file]
    try:
        # 既有 Studio 生成入口（I2V：Previs 作為首幀；有已核准首幀時改以首幀）；以 Project Owner 作為既有個人錢包流程的主體。
        queued = await enqueue_generation(
            db, owner, tool_id="v2v", prompt=str(params["prompt"]),
            params={
                "model_id": model_id, "duration": str(params["duration"]), "resolution": params["resolution"],
                "ratio": params["aspect_ratio"], "generate_audio": bool(params.get("generate_audio", False)),
                "reference_images": params.get("reference_images", []),
                "subject_bindings": params.get("subject_bindings", []),
                "production": production,
            },
            files=dispatch_files, drama_project_id=project.id,
        )
    except ValueError as exc:
        message = str(exc)
        raise ProductionDispatchError(
            "INSUFFICIENT_BALANCE" if "余额" in message else getattr(exc, "code", "DISPATCH_REJECTED"), message,
            402 if "余额" in message else 422
        ) from None

    if first_frame_gate is not None:
        _reverify_first_frame_file(first_frame_gate["path"], first_frame_sha, sid)  # enqueue 後再驗：不符→呼叫端回滾
    task = await db.get(TaskRun, int(queued["platform_task_id"]))
    tid = production_task_id(task.id)
    production["task_id"] = tid
    task.payload = {**(task.payload or {}), "production": production}
    task.cancelable = True  # S4：production 影片任務支援正式取消（沿用既有 cancel_requested 流程）
    if request_key:
        task.client_request_id = request_key
    try:
        new_doc, record = mark_video_pending(
            document, project_id=project.id, shot_id=sid, task_id=tid,
            expected_previs_sha256=previs_sha, expected_storyboard_revision=int(shot["revision"]),
            expected_first_frame_sha256=expected_first_frame_sha256 if first_frame_gate is not None else None,
        )
    except ProductionPipelineError as exc:
        raise _from_pipeline(exc) from None
    saved = await db.scalar(
        update(PrintfilmStudioCanvasDocument)
        .where(PrintfilmStudioCanvasDocument.id == row.id, PrintfilmStudioCanvasDocument.document_version == version)
        .values(document=new_doc, document_version=version + 1, updated_by=operator.id)
        .returning(PrintfilmStudioCanvasDocument.id)
        .execution_options(synchronize_session=False)
    )
    if saved is None:
        raise ProductionDispatchError("CANVAS_VERSION_CONFLICT", "canvas changed concurrently; retry", 409)
    await append_task_event(
        db, task.id, event_type="production.dispatched", status=task.status,
        message="Production 影片任务已派发",
        payload={
            "project_id": project.id, "shot_id": sid, "task_id": tid, "billing_owner_id": int(owner.id),
            "operator_user_id": int(operator.id), "billing_subject": "project_owner",
            "previs_sha256": previs_sha, "storyboard_revision": int(shot["revision"]), "model_id": model_id,
            "attempt": attempt, "retry_of": retry_of, "first_frame_sha256": first_frame_sha,
            "script_revision": storyboard_gate.get("script_revision"),
            "script_sha256": storyboard_gate.get("source_sha256"),
        },
    )
    await db.flush()
    return {
        "task_id": tid, "platform_task_id": int(task.id), "run_id": queued["run_id"], "status": record["status"],
        "project_id": project.id, "shot_id": sid, "previs_sha256": previs_sha,
        "storyboard_revision": int(shot["revision"]), "billing_owner_id": int(owner.id),
        "operator_user_id": int(operator.id), "document_version": version + 1, "attempt": attempt, "retry_of": retry_of,
        "attached_reference_images": attached_reference_images,
        "subject_bindings": subject_bindings,
        "first_frame_sha256": first_frame_sha, "first_frame_used": first_frame_gate is not None,
    }
