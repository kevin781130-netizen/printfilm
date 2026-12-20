"""KNIFE 01-E 整合接線：把 D 的預設未接上 wiring 換成 C 的 RevisionManager 與 A 的 ShotContract。

- store：K01-C ``RevisionManager``（實作 D 的 ``ShotRevisionStore`` 介面）。
- validator：K01-A ``ShotContract``；pydantic ``ValidationError`` → D 的 ``ValidationFailed``。
- dispatcher：``CommandDispatcher(store, validator, emitter=core_events.emit)``。
- 注入點：``app.api.director_core._default = CoreServices(...)``（依 D 的 CORE_API_CONTRACT.md）。

匯入本模組會自動執行 ``install()``。
"""
from __future__ import annotations

import os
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


STORE_ENV = "DIRECTOR_CORE_STORE"            # memory（預設）| sqlite
DB_PATH_ENV = "DIRECTOR_CORE_DB_PATH"        # sqlite 時必填；缺少 → fail-closed（不退回記憶體）
IDEM_TTL_ENV = "DIRECTOR_CORE_IDEMPOTENCY_TTL_SECONDS"  # sqlite 冪等鍵 TTL（秒），預設 86400


def build_core_services() -> api.CoreServices:
    mode = (os.environ.get(STORE_ENV) or "memory").strip().lower()
    idem = None
    if mode == "memory":
        store = RevisionManager()
    elif mode == "sqlite":
        from app.director_core.persistence import DEFAULT_IDEMPOTENCY_TTL_SECONDS, SqliteIdempotencyStore, SqliteRevisionManager

        path = (os.environ.get(DB_PATH_ENV) or "").strip()
        if not path:
            raise RuntimeError(f"{DB_PATH_ENV} is required when {STORE_ENV}=sqlite (refusing to fall back to memory)")
        raw_ttl = (os.environ.get(IDEM_TTL_ENV) or "").strip()
        try:
            ttl = float(raw_ttl) if raw_ttl else DEFAULT_IDEMPOTENCY_TTL_SECONDS
        except ValueError:
            raise RuntimeError(f"{IDEM_TTL_ENV} must be a positive number") from None
        store = SqliteRevisionManager(path)
        idem = SqliteIdempotencyStore(path, ttl_seconds=ttl)
    else:
        raise RuntimeError(f"{STORE_ENV} must be 'memory' or 'sqlite', got {mode!r}")
    validator = _ContractValidator()
    dispatcher = CommandDispatcher(store, validator, idem, emitter=core_events.emit)
    return api.CoreServices(store, validator, dispatcher)


def install() -> api.CoreServices:
    svc = build_core_services()
    api._default = svc
    return svc


install()
