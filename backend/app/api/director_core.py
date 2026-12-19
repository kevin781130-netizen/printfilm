"""KNIFE 01-D：/api/director-core（新 router，不覆蓋任何既有路由）。

端點：GET /modules、POST /shots/validate、POST /commands、GET /shots/{id}/history。
錯誤碼：revision 衝突／欄位鎖定／idempotency 重用 → 409；驗證失敗 → 422；找不到 → 404；
上游（K01-A/C）尚未接上 → 503。回應錯誤格式：``{"detail": {"code", "message", "details"}}``。
整合者只需在 main.py 加 ``include_router(director_core.router, prefix="/api")``。
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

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
                 dispatcher: CommandDispatcher, engine_getter: Any = None) -> None:
        self.store = store
        self.validator = validator
        self.dispatcher = dispatcher
        self.engine_getter = engine_getter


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


def get_core_services() -> CoreServices:
    global _default
    if _default is None:
        store, validator = _UnwiredStore(), _LazyContractValidator()
        _default = CoreServices(
            store, validator,
            CommandDispatcher(store, validator, emitter=core_events.emit),
        )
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
    command: CommandEnvelope, user=Depends(get_current_user), svc: CoreServices = Depends(get_core_services)
) -> dict[str, Any]:
    try:
        return await svc.dispatcher.dispatch(command, actor=f"user:{getattr(user, 'id', None)}")
    except DispatchError as exc:
        _raise(exc)


@router.get("/shots/{shot_id}/history", summary="Shot revision 歷史")
async def shot_history(
    shot_id: str, _user=Depends(get_current_user), svc: CoreServices = Depends(get_core_services)
) -> dict[str, Any]:
    import inspect

    try:
        async def _c(fn, *a):
            out = fn(*a)
            return await out if inspect.isawaitable(out) else out

        if await _c(svc.store.get, shot_id) is None:
            raise NotFoundError(f"shot not found: {shot_id}")
        history = await _c(svc.store.history, shot_id)
    except DispatchError as exc:
        _raise(exc)
    return {"shot_id": shot_id, "history": history}
