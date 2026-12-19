"""KNIFE 01-E 整合接線：把 D 的預設未接上 wiring 換成 C 的 RevisionManager 與 A 的 ShotContract。

- store：K01-C ``RevisionManager``（實作 D 的 ``ShotRevisionStore`` 介面）。
- validator：K01-A ``ShotContract``；pydantic ``ValidationError`` → D 的 ``ValidationFailed``。
- dispatcher：``CommandDispatcher(store, validator, emitter=core_events.emit)``。
- 注入點：``app.api.director_core._default = CoreServices(...)``（依 D 的 CORE_API_CONTRACT.md）。

匯入本模組會自動執行 ``install()``。
"""
from __future__ import annotations

from typing import Any

from app.api import director_core as api
from app.director_core import events as core_events
from app.director_core.contract import ShotContract
from app.director_core.dispatcher import CommandDispatcher, ValidationFailed
from app.director_core.revisions import RevisionManager
from pydantic import ValidationError


class _ContractValidator:
    """K01-A 的 ShotContract 驗證器：validate(dict) -> dict（model_dump(mode="json")）。"""

    def validate(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            return ShotContract.model_validate(data).model_dump(mode="json")
        except ValidationError as exc:
            raise ValidationFailed(
                "shot contract validation failed",
                details=exc.errors(include_url=False, include_context=False),
            ) from exc


def build_core_services() -> api.CoreServices:
    store = RevisionManager()
    validator = _ContractValidator()
    dispatcher = CommandDispatcher(store, validator, emitter=core_events.emit)
    return api.CoreServices(store, validator, dispatcher)


def install() -> api.CoreServices:
    svc = build_core_services()
    api._default = svc
    return svc


install()
