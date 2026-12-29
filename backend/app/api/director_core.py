"""KNIFE 01-D：/api/director-core（新 router，不覆蓋任何既有路由）。

端點：GET /modules、POST /shots/validate、POST /commands、GET /shots/{id}/history。
錯誤碼：revision 衝突／欄位鎖定／idempotency 重用 → 409；驗證失敗 → 422；找不到 → 404；
上游（K01-A/C）尚未接上 → 503。回應錯誤格式：``{"detail": {"code", "message", "details"}}``。
整合者只需在 main.py 加 ``include_router(director_core.router, prefix="/api")``。
"""
from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# K01-P1-2-FIX-3（P2-1）：所有「shot 不可用」情境（不存在／無授權／專案查無／無歸屬）
# 回完全相同的 404 body；不含 shot_id、專案名或任何可推測資訊（防存在性枚舉）。
_SHOT_NOT_FOUND_DETAIL: dict[str, Any] = {"code": "NOT_FOUND", "message": "shot not found"}


def _raise_shot_not_found() -> None:
    raise HTTPException(status_code=404, detail=dict(_SHOT_NOT_FOUND_DETAIL))

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_user
from app.director_core import events as core_events
from app.director_core.dispatcher import (
    BackendUnavailable,
    CommandDispatcher,
    CommandEnvelope,
    DispatchError,
    NotFoundError,
    ShotRevisionStore,
    ShotValidator,
    ValidationFailed,
)
from app.director_core.registry import registry_view

router = APIRouter(prefix="/director-core", tags=["director-core"])


class CoreServices:
    """路由所需服務；以 ``get_core_services`` 依賴注入，測試用 dependency_overrides 換成 fake。"""

    def __init__(self, store: ShotRevisionStore, validator: Optional[ShotValidator],
                 dispatcher: CommandDispatcher, engine_getter: Any = None,
                 *, project_access: Optional[Any] = None) -> None:
        self.store = store
        self.validator = validator
        self.dispatcher = dispatcher
        self.engine_getter = engine_getter
        # K01-P1-2-FIX：shot 專案授權鉤子 async (user, db, project_id) -> None（拒絕時拋 HTTPException）。
        # None = 未接授权（僅測試 wire 允許；production 由 get_core_services 補上）。
        self.project_access = project_access


class _UnwiredStore:
    """K01-C 尚未接上時的預設：一律 503，不假裝成功。"""

    def _fail(self, *a: Any, **kw: Any) -> Any:
        raise BackendUnavailable("revision backend (K01-C) is not wired yet")

    get = apply_change = history = _fail  # type: ignore[assignment]


class _LazyContractValidator:
    """K01-A 對接：延後 import ``app.director_core.contract.ShotContract``；不存在則 503。"""

    def validate(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            from app.director_core.contract import ShotContract
        except ImportError as exc:
            raise BackendUnavailable("ShotContract (K01-A) is not available") from exc
        from pydantic import ValidationError

        try:
            return ShotContract.model_validate(data).model_dump(mode="json")
        except ValidationError as exc:
            raise ValidationFailed("shot contract validation failed", details=exc.errors(include_url=False,
                                   include_context=False)) from exc


_default: Optional[CoreServices] = None


async def _require_drama_project_access(user: Any, db: AsyncSession, project_id: Any) -> None:
    """K01-P1-2-FIX：沿用既有專案權限檢查（不另創模型）。

    規則：DramaProject 擁有者（``project.user_id``，見
    ``app.services.drama.access.require_drama_project_access``）、
    一般 Project（``projects`` 表，user_id 比對）或
    ``User.role == "admin"``（見 ``app.deps.get_current_admin`` 之 admin 規則）。
    任何不符或專案不存在 → 404（與既有 drama 檢查一致，不洩漏存在性）。
    """
    from app.models import Project
    from app.models_drama import DramaProject
    from app.services.drama.access import require_drama_project_access

    try:
        pid = int(project_id)
    except (TypeError, ValueError):
        _raise_shot_not_found()
        return
    try:
        project = await db.get(DramaProject, pid)
        if project is None:
            # W4123：一般專案（projects 表）同樣視為有效專案
            project = await db.get(Project, pid)
    except Exception as exc:
        # K01-P1-2-FIX-2：fail-closed——DB 查詢錯誤無法驗證所屬時一律拒絕（503，
        # 不洩漏專案存在性）並記錄日誌；絕不放行，否則攻擊者可制造 DB 錯誤繞過 IDOR。
        logger.warning(
            "director_core authz: drama project lookup failed (project_id=%s): %s",
            pid, exc,
        )
        raise HTTPException(status_code=503, detail="服務暫時無法驗證專案權限")
    if project is None:
        _raise_shot_not_found()
        return
    if (getattr(user, "role", None) or "user") == "admin":
        return
    if isinstance(project, DramaProject):
        try:
            await require_drama_project_access(db, project, int(getattr(user, "id", 0) or 0))
        except HTTPException:
            # 沿用既有檢查的拒絕結果，但 wire 層統一為相同 404 body（P2-1）。
            _raise_shot_not_found()
    else:
        # W4123：一般 Project（projects 表）擁有者才放行
        if int(getattr(project, "user_id", -1)) != int(getattr(user, "id", 0) or 0):
            _raise_shot_not_found()


async def _authorize_shot(user: Any, db: AsyncSession, svc: CoreServices,
                          shot: Optional[dict[str, Any]]) -> None:
    """對 shot 的 project_id 做授權檢查；無歸屬資訊或鉤子缺失一律拒絕（fail-closed）。"""
    if svc.project_access is None:
        # K01-P1-2-FIX-3（P3-2）：鉤子缺失＝無法驗證所屬 → fail-closed（503）＋記錄；
        # production 路徑由 get_core_services 每請求補上鉤子，測試以 fixture 注入。
        logger.warning(
            "director_core authz: project_access hook missing; denying request (fail-closed)"
        )
        raise HTTPException(status_code=503, detail="服務暫時無法驗證專案權限")
    pid = shot.get("project_id") if isinstance(shot, dict) else None
    if pid is None:
        _raise_shot_not_found()
        return
    await svc.project_access(user, db, pid)


async def _call_store(fn: Any, *a: Any) -> Any:
    out = fn(*a)
    import inspect

    return await out if inspect.isawaitable(out) else out


def get_core_services(db: AsyncSession = Depends(get_db)) -> CoreServices:
    global _default
    if _default is None:
        store, validator = _UnwiredStore(), _LazyContractValidator()
        _default = CoreServices(
            store, validator,
            CommandDispatcher(store, validator, emitter=core_events.emit),
            project_access=_require_drama_project_access,
        )
    if _default.project_access is None:
        # wiring.install()（K01-E）建立的 CoreServices 未帶授權鉤子：在此補上，
        # 確保 production 路徑一律经过 IDOR 檢查（不改 wiring.py）。
        _default.project_access = _require_drama_project_access
    return _default


def _raise(exc: DispatchError) -> None:
    raise HTTPException(status_code=exc.http_status, detail=exc.to_dict())


class ValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot: dict[str, Any]


@router.get("/modules", summary="16 個導演引擎與既有模組對照")
async def list_modules(
    _user=Depends(get_current_user), svc: CoreServices = Depends(get_core_services)
) -> dict[str, Any]:
    return registry_view(svc.engine_getter)


@router.post("/shots/validate", summary="以 ShotContract 驗證 Shot（不寫入）")
async def validate_shot(
    body: ValidateRequest, _user=Depends(get_current_user), svc: CoreServices = Depends(get_core_services)
) -> dict[str, Any]:
    if svc.validator is None:
        _raise(BackendUnavailable("validator not configured"))
    try:
        normalized = svc.validator.validate(body.shot)
    except DispatchError as exc:
        _raise(exc)
    return {"valid": True, "shot": normalized}


@router.post("/commands", summary="執行 command（shot.read / shot.update）")
async def post_command(
    command: CommandEnvelope, user=Depends(get_current_user),
    svc: CoreServices = Depends(get_core_services),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        # K01-P1-2-FIX：dispatch 前先用 shot.project_id 過既有專案權限檢查（IDOR）。
        # K01-P1-2-FIX-3（P2-1）：shot 不存在與被拒回完全相同的 404 body。
        shot = await _call_store(svc.store.get, command.target_object_id)
        if shot is None:
            _raise_shot_not_found()
            return
        await _authorize_shot(user, db, svc, shot)
        return await svc.dispatcher.dispatch(command, actor=f"user:{getattr(user, 'id', None)}")
    except DispatchError as exc:
        _raise(exc)


@router.get("/shots/{shot_id}/history", summary="Shot revision 歷史")
async def shot_history(
    shot_id: str, user=Depends(get_current_user),
    svc: CoreServices = Depends(get_core_services),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        shot = await _call_store(svc.store.get, shot_id)
        if shot is None:
            # K01-P1-2-FIX-3（P2-1）：與被拒路徑完全相同的 404 body，不洩漏存在性。
            _raise_shot_not_found()
            return
        # K01-P1-2-FIX：歷史讀取同樣過專案權限檢查（IDOR）；404 與「不存在」一致，不洩漏存在性。
        await _authorize_shot(user, db, svc, shot)
        history = await _call_store(svc.store.history, shot_id)
    except DispatchError as exc:
        _raise(exc)
    return {"shot_id": shot_id, "history": history}
