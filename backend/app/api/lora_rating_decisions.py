"""H3 S2 P3-2-B｜POST /api/lora/rating-decisions：操作員分級決策表單（只在本機單人自用情境）。

- 本機綁定：僅信任 ASGI 直接對端位址（request.client.host）；任何 proxy 標頭（X-Forwarded-*、X-Real-IP、Forwarded）
  代表前面還有代理、來源可能非本機，一律當作非本機拒絕（fail-closed）。不依賴部署設定；來源由 ``get_client_host`` 依賴提供，測試可覆寫。
- 沒有登入／認證：這是規格明定的本機單人自用前提；無簽章、無外部使用者情境。
- 成功 {status:"recorded", id, sha256, content_rating}；失敗 {code, message}（message 為固定通用文字，不含路徑）。
- decided_at 一律由伺服器產生（客戶端不得提供）；confirmer 必須是 "user"。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.services.h3_rating_decisions import RatingDecisionError, record_rating_decision

router = APIRouter(prefix="/lora", tags=["lora-rating-decisions"])

LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip", "forwarded")
_FIELDS = ("id", "sha256", "content_rating", "confirmer", "rating_source", "rating_decision_id")

_STATUS = {
    "LORA_LOCAL_ONLY": 403, "LORA_INVALID_FLAG": 400, "LORA_FIELD_INVALID": 422, "LORA_RATING_INVALID": 422,
    "LORA_SHA_MISMATCH": 422, "LORA_NOT_REGISTERED": 404, "LORA_DUPLICATE_ID": 409, "LORA_DECISIONS_PATH_UNSET": 503,
    "LORA_DECISIONS_WRITE_FAILED": 500, "LORA_INVENTORY_INVALID": 500,
}
_MESSAGES = {
    "LORA_LOCAL_ONLY": "only local requests are accepted",
    "LORA_INVALID_FLAG": "confirmer must be \"user\"",
    "LORA_FIELD_INVALID": "request body is missing a field, has an unknown field, or a field is malformed",
    "LORA_RATING_INVALID": "content_rating must be one of general/sensitive/nsfw",
    "LORA_SHA_MISMATCH": "sha256 does not match the H3 inventory",
    "LORA_NOT_REGISTERED": "LoRA is not in the H3 inventory",
    "LORA_DUPLICATE_ID": "a decision for this LoRA already exists",
    "LORA_DECISIONS_PATH_UNSET": "the decisions file is not configured",
    "LORA_DECISIONS_WRITE_FAILED": "the decision could not be recorded",
    "LORA_INVENTORY_INVALID": "the H3 inventory is invalid",
}


def get_client_host(request: Request) -> str | None:
    return request.client.host if request.client else None


def _error(code: str) -> JSONResponse:
    return JSONResponse(status_code=_STATUS.get(code, 500), content={"code": code, "message": _MESSAGES.get(code, "request failed")})


@router.post("/rating-decisions", summary="記錄操作員對 restricted H3 LoRA 的分級決策（僅本機）")
async def create_rating_decision(request: Request, host: str | None = Depends(get_client_host)) -> Any:
    if host not in LOCAL_HOSTS or any(h in request.headers for h in _PROXY_HEADERS):
        return _error("LORA_LOCAL_ONLY")
    try:
        payload = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return _error("LORA_FIELD_INVALID")
    if not isinstance(payload, dict) or set(payload) - set(_FIELDS) or any(k not in payload for k in _FIELDS if k != "confirmer"):
        return _error("LORA_FIELD_INVALID")
    if payload.get("confirmer") != "user" or type(payload.get("confirmer")) is not str:
        return _error("LORA_INVALID_FLAG")
    try:
        record = await run_in_threadpool(
            lambda: record_rating_decision(
                lora_id=payload["id"], sha256=payload["sha256"], content_rating=payload["content_rating"],
                rating_decision_id=payload["rating_decision_id"], rating_source=payload["rating_source"]))
    except RatingDecisionError as exc:
        return _error(exc.code)
    return {"status": "recorded", "id": record["id"], "sha256": record["sha256"], "content_rating": record["content_rating"]}
