"""管理員模型管理 API：本機模型設定檔、路徑驗證、引擎啟停、推論測試與運算來源切換。

全部端點需要管理員權限；不回傳任何雲端 API Key（雲端渠道只回 has_api_key）。
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_admin
from app.models import User
from app.services.engines import ops, service
from app.services.engines.service import EngineServiceError

router = APIRouter(prefix="/engines", tags=["admin-engines"])


def _raise(exc: EngineServiceError) -> None:
    raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)}) from exc


class ProfileCreateBody(BaseModel):
    """新增本機模型設定檔；未列出的欄位會原樣保存。"""

    model_config = ConfigDict(extra="allow")
    manifest_id: str = Field(max_length=80, description="Model Manifest ID，例如 minimax-h3-fl2va")
    manifest_version: str | None = Field(default=None, max_length=40, description="Manifest 版本；省略時使用最新版本")
    name: str | None = Field(default=None, max_length=120, description="顯示名稱")
    component_paths: dict[str, str] = Field(default_factory=dict, description="元件 ID → 本機絕對路徑")
    options: dict[str, Any] = Field(default_factory=dict, description="Runtime 選項（依 Manifest 的 options 定義）")
    runtime: dict[str, Any] = Field(default_factory=dict, description="Runtime 設定：executable、working_dir、port、log_file、extra_args")


class ProfileUpdateBody(BaseModel):
    """部分更新設定檔；expected_revision 用於避免覆蓋他人修改。"""

    model_config = ConfigDict(extra="allow")
    expected_revision: int | None = Field(default=None, ge=1, description="讀取時的 revision；不一致回傳 409")


class ComputeSourceBody(BaseModel):
    source: Literal["local", "cloud"] = Field(description="local 使用本機模型設定檔；cloud 使用既有雲端 API 模型")
    profile_id: str | None = Field(default=None, max_length=64, description="source=local 時必填")
    cloud_model_id: str | None = Field(default=None, max_length=256, description="source=cloud 時的雲端邏輯模型；省略時還原先前的雲端預設")


class TestInferenceBody(BaseModel):
    expected_pack_id: str = Field(default="", max_length=256)
    prompt: str = Field(default="", max_length=500, description="測試提示詞；留空使用內建測試提示詞")
    duration: int = Field(default=2, ge=2, le=5, description="影片秒數（2–5 秒）")


@router.get("/overview", summary="模型管理總覽",
            description="回傳 Manifest、Engine Adapter、Runtime Driver、本機設定檔、影片／圖片運算來源、雲端 Provider 摘要與 Engine Controller 狀態。不含任何 API Key。")
async def engines_overview(_admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    return await ops.overview(db)


@router.post("/profiles", summary="新增本機模型設定檔")
async def create_profile(body: ProfileCreateBody, admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        profile = await service.create_profile(db, body.model_dump(exclude_none=True), actor_id=admin.id)
        await db.commit()
    except EngineServiceError as exc:
        _raise(exc)
    return profile.model_dump(mode="json")


@router.patch("/profiles/{profile_id}", summary="更新本機模型設定檔",
              description="只覆寫有提交的欄位，巢狀的 component_paths／options／runtime 逐鍵合併；每次儲存 revision +1 並保留歷史。")
async def update_profile(profile_id: str, body: ProfileUpdateBody, admin: User = Depends(get_current_admin),
                         db: AsyncSession = Depends(get_db)) -> dict:
    try:
        profile = await service.update_profile(db, profile_id, body.model_dump(exclude_unset=True), actor_id=admin.id)
        await db.commit()
    except EngineServiceError as exc:
        _raise(exc)
    return profile.model_dump(mode="json")


@router.delete("/profiles/{profile_id}", summary="刪除本機模型設定檔")
async def delete_profile(profile_id: str, admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        await service.delete_profile(db, profile_id, actor_id=admin.id)
        await db.commit()
    except EngineServiceError as exc:
        _raise(exc)
    return {"ok": True}


@router.get("/profiles/{profile_id}/history", summary="設定檔修訂歷史")
async def profile_history(profile_id: str, _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    from app.services.engines import store
    return {"items": await store.profile_history(db, profile_id)}


@router.post("/profiles/import-controller", summary="從 Engine Controller 匯入現有設定",
             description="解析 Controller 目前的啟動命令並依 Manifest 建立設定檔；相同路徑不重複匯入，不覆蓋既有設定。")
async def import_controller(admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        items = await service.import_from_controller(db, actor_id=admin.id)
        await db.commit()
    except EngineServiceError as exc:
        _raise(exc)
    return {"imported": [item.model_dump(mode="json") for item in items]}


@router.post("/profiles/{profile_id}/validate", summary="驗證路徑與模型配置",
             description="檢查 Manifest 相容性、選項、必要元件，並由 Engine Controller 檢查檔案存在、副檔名與實際格式（GGUF／safetensors 檔頭）。")
async def validate_profile(profile_id: str, check_files: bool = Query(default=True, description="是否由 Controller 檢查檔案"),
                           _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await ops.validate(db, profile_id, check_files=check_files)
    except EngineServiceError as exc:
        _raise(exc)


@router.post("/profiles/{profile_id}/apply", summary="套用設定到 Engine Controller 與本機渠道",
             description="由 Controller 以受信任的 Runtime Driver 組出啟動命令並寫回設定檔，同時建立／更新本機渠道。不變更預設模型。")
async def apply_profile(profile_id: str, _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        result = await service.apply_profile(db, profile_id)
        await db.commit()
    except EngineServiceError as exc:
        _raise(exc)
    return result


@router.post("/profiles/{profile_id}/health", summary="測試連線（分項）",
             description="分別檢查 Controller、Token 驗證、GPU、Runtime 程序、Runtime API、模型清單與 GPU Lease；Controller 正常不代表模型已載入。")
async def profile_health(profile_id: str, _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await ops.health(db, profile_id)
    except EngineServiceError as exc:
        _raise(exc)


@router.post("/profiles/{profile_id}/load", summary="啟動引擎並載入模型",
             description="經 GPU Lease 觸發 Controller 啟動 Runtime；只有 Controller 回報 LOADED 且 /v1/models 列出模型才算成功。")
async def load_profile(profile_id: str, _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await ops.load(db, profile_id)
    except EngineServiceError as exc:
        _raise(exc)


@router.post("/profiles/{profile_id}/unload", summary="停止引擎並卸載模型", description="經 GPU Lease 卸載；進行中的推論會使租約忙碌而拒絕卸載。")
async def unload_profile(profile_id: str, _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await ops.unload(db, profile_id)
    except EngineServiceError as exc:
        _raise(exc)


@router.post("/profiles/{profile_id}/test-inference", summary="建立真實推論測試任務",
             description="以此設定建立影片或自動選模圖片任務，經任務系統 → GPU Lease → Controller → Runtime 執行；回傳任務 ID 供查詢。")
async def test_inference(profile_id: str, body: TestInferenceBody, admin: User = Depends(get_current_admin),
                         db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await ops.start_test_inference(db, profile_id, admin, prompt=body.prompt, duration=body.duration, expected_pack_id=body.expected_pack_id)
    except EngineServiceError as exc:
        _raise(exc)


@router.get("/test-tasks/{task_id}", summary="查詢推論測試任務")
async def test_task(task_id: int, _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await ops.test_task_status(db, task_id)
    except EngineServiceError as exc:
        _raise(exc)


@router.put("/compute-sources/{capability}", summary="切換影片或圖片的運算來源",
            description="影片與圖片各自獨立：local 會套用設定檔並把預設模型切到本機渠道；cloud 還原雲端預設模型。雲端渠道設定不會被修改。")
async def set_compute_source(capability: Literal["video", "image"], body: ComputeSourceBody,
                             _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        return await service.set_compute_source(db, capability, source=body.source, profile_id=body.profile_id,
                                                cloud_model_id=body.cloud_model_id)
    except EngineServiceError as exc:
        _raise(exc)


@router.get("/fs", summary="瀏覽本機允許目錄",
            description="由 Engine Controller 在允許目錄內列出資料夾與檔案（瀏覽器無法取得本機完整路徑）。路徑不在允許目錄內回傳 403。")
async def browse(path: str = Query(default="", max_length=1024, description="要列出的資料夾絕對路徑；留空列出允許的根目錄"),
                 extensions: str = Query(default="", max_length=200, description="只顯示這些副檔名，以逗號分隔，例如 .gguf,.safetensors"),
                 _admin: User = Depends(get_current_admin)) -> dict:
    try:
        return await ops.browse(path, [item for item in extensions.split(",") if item.strip()])
    except EngineServiceError as exc:
        _raise(exc)


@router.get("/model-states", summary="模型庫狀態（證據推導）",
            description="每個模型／LoRA 在「目前模型檔案版本 × Runtime 身分 × Workflow 版本」下的有效狀態（DISCOVERED→REGISTERED→COMPATIBLE→AVAILABLE→LOADED→INFERENCE_VERIFIED，"
                        "以及 INCOMPATIBLE／MISSING_DEPENDENCY）、被作廢的舊證據與派發閘門。唯讀，不載入模型、不啟動 Runtime。")
async def model_states(_admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    from app.services import model_state
    from app.services.comfyui import model_evidence

    return {"levels": list(model_state.LEVELS), "negative_levels": list(model_state.NEGATIVE_LEVELS),
            "states": await model_evidence.report(db)}


@router.post("/model-states/refresh", summary="重新評估模型庫狀態",
             description="讀取目前 ComfyUI（若在線）的 /object_info 與模型檔頭並記錄證據；不產生 GPU 工作。Runtime 離線時只記錄 Workflow 登錄。")
async def refresh_model_states(admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    from app.services.comfyui import model_evidence

    return await model_evidence.collect(db, actor_id=admin.id)


@router.post("/model-packs/sync", summary="同步管理員核准的模型包")
async def sync_packs(_admin: User = Depends(get_current_admin), evidence: bool = False) -> dict:
    import asyncio
    from app.config import get_settings
    from app.services.pack_sync import sync
    return await asyncio.to_thread(sync, get_settings(), evidence=evidence)
