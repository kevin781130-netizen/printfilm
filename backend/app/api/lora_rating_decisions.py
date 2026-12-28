"""H3 S2 P3-2-B｜POST /api/lora/rating-decisions：操作員分級決策表單（只在本機單人自用情境）。

- 本機綁定：僅信任 ASGI 直接對端位址（request.client.host）；任何 proxy 標頭（X-Forwarded-*、X-Real-IP、Forwarded）
  代表前面還有代理、來源可能非本機，一律當作非本機拒絕（fail-closed）。不依賴部署設定；來源由 ``get_client_host`` 依賴提供，測試可覆寫。
- 瀏覽器跨站防護（P2）：本機對端檢查之後、解析 body 之前依序檢查 Host 白名單（缺失即拒）、Origin（有則 host 必須是本機）、
  Sec-Fetch-Site（存在則只允許 same-origin／none；same-site 也拒）、Content-Type 必須是 application/json（可帶參數）。
  text/plain 之類的「簡單請求」不會觸發預檢，故不能只靠 CORS。
- 沒有登入／認證：這是規格明定的本機單人自用前提；無簽章、無外部使用者情境。
- 成功 {status:"recorded", id, sha256, content_rating}；失敗 {code, message}（message 為固定通用文字，不含路徑）。
- decided_at 一律由伺服器產生（客戶端不得提供）；confirmer 必須是 "user"。
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.services.h3_rating_cards import CardError, cancel_card, confirm_card, open_card
from app.services.h3_rating_decisions import RatingDecisionError, record_rating_decision

router = APIRouter(prefix="/lora", tags=["lora-rating-decisions"])

LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip", "forwarded")
_FIELDS = ("id", "sha256", "content_rating", "confirmer", "rating_source", "rating_decision_id")

_STATUS = {
    "LORA_LOCAL_ONLY": 403, "LORA_CONTENT_TYPE_INVALID": 415, "LORA_INVALID_FLAG": 400, "LORA_FIELD_INVALID": 422, "LORA_RATING_INVALID": 422,
    "LORA_SHA_MISMATCH": 422, "LORA_NOT_REGISTERED": 404, "LORA_DUPLICATE_ID": 409, "LORA_DECISIONS_PATH_UNSET": 503,
    "LORA_DECISIONS_WRITE_FAILED": 500, "LORA_INVENTORY_INVALID": 500,
    "LORA_AMBIGUOUS": 409, "LORA_SHA_UNKNOWN": 422,
    "LORA_ACK_MISSING": 422, "LORA_CARD_NOT_FOUND": 404, "LORA_CARD_CLOSED": 409, "LORA_TOO_MANY_CARDS": 429,
}
_MESSAGES = {
    "LORA_LOCAL_ONLY": "only local requests are accepted",
    "LORA_CONTENT_TYPE_INVALID": "content-type must be application/json",
    "LORA_INVALID_FLAG": "confirmer must be \"user\"",
    "LORA_FIELD_INVALID": "request body is missing a field, has an unknown field, or a field is malformed",
    "LORA_RATING_INVALID": "content_rating must be one of general/sensitive/nsfw",
    "LORA_SHA_MISMATCH": "sha256 does not match the H3 inventory",
    "LORA_NOT_REGISTERED": "LoRA is not in the H3 inventory",
    "LORA_DUPLICATE_ID": "a decision for this LoRA already exists",
    "LORA_DECISIONS_PATH_UNSET": "the decisions file is not configured",
    "LORA_DECISIONS_WRITE_FAILED": "the decision could not be recorded",
    "LORA_INVENTORY_INVALID": "the H3 inventory is invalid",
    "LORA_AMBIGUOUS": "LoRA filename matches multiple inventory entries",
    "LORA_SHA_UNKNOWN": "LoRA inventory entry has no valid checksum",
    "LORA_ACK_MISSING": "every item must be ticked with an explicit content_rating",
    "LORA_CARD_NOT_FOUND": "the confirmation card does not exist",
    "LORA_CARD_CLOSED": "the confirmation card is already closed",
    "LORA_TOO_MANY_CARDS": "too many open confirmation cards",
}


def _valid_port(text: str) -> bool:
    return text.isascii() and text.isdigit() and 1 <= len(text) <= 5 and int(text) <= 65535


def _host_header_is_local(value: str | None) -> bool:
    """Host 白名單：127.0.0.1／localhost／[::1]，可帶 :port；缺失或其他一律否。"""
    if value is None:
        return False
    value = value.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        if end == -1 or value[: end + 1] != "[::1]":
            return False
        rest = value[end + 1:]
        return rest == "" or (rest.startswith(":") and _valid_port(rest[1:]))
    name, sep, port = value.partition(":")
    if name not in {"127.0.0.1", "localhost"}:
        return False
    return not sep or _valid_port(port)


def _origin_is_local(value: str) -> bool:
    if value.strip().lower() == "null":
        return False                      # 沙箱 iframe／跨站表單常見的不透明來源
    try:
        parts = urlsplit(value.strip())
        _ = parts.port                    # 非法 port 會丟 ValueError
    except ValueError:
        return False
    return (parts.scheme in {"http", "https"} and "@" not in parts.netloc
            and parts.hostname in {"127.0.0.1", "localhost", "::1"})


def _browser_guard_refuses(request: Request) -> bool:
    if not _host_header_is_local(request.headers.get("host")):
        return True
    origins = request.headers.getlist("origin")
    if len(origins) > 1 or (origins and not _origin_is_local(origins[0])):
        return True
    sites = request.headers.getlist("sec-fetch-site")
    if len(sites) > 1 or (sites and sites[0].strip().lower() not in {"same-origin", "none"}):
        return True
    return False


def _is_json_content_type(request: Request) -> bool:
    values = request.headers.getlist("content-type")
    return len(values) == 1 and values[0].split(";")[0].strip().lower() == "application/json"


def get_client_host(request: Request) -> str | None:
    return request.client.host if request.client else None


def _error(code: str) -> JSONResponse:
    return JSONResponse(status_code=_STATUS.get(code, 500), content={"code": code, "message": _MESSAGES.get(code, "request failed")})


def _guard(request: Request, host: str | None) -> JSONResponse | None:
    """所有寫入型路由共用的 P2 防護：本機對端／無 proxy 標頭 → Host／Origin／Sec-Fetch-Site → Content-Type。"""
    if host not in LOCAL_HOSTS or any(h in request.headers for h in _PROXY_HEADERS):
        return _error("LORA_LOCAL_ONLY")
    if _browser_guard_refuses(request):
        return _error("LORA_LOCAL_ONLY")
    if not _is_json_content_type(request):
        return _error("LORA_CONTENT_TYPE_INVALID")
    return None


async def _json_object(request: Request, allowed: set[str], required: set[str]) -> dict[str, Any] | None:
    try:
        payload = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or set(payload) - allowed or required - set(payload):
        return None
    return payload


@router.post("/rating-decisions", summary="記錄操作員對 restricted H3 LoRA 的分級決策（僅本機）")
async def create_rating_decision(request: Request, host: str | None = Depends(get_client_host)) -> Any:
    refused = _guard(request, host)
    if refused is not None:
        return refused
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


_CARD_PATH = "/rating-cards"


async def _card_call(fn: Any, *args: Any) -> Any:
    try:
        return await run_in_threadpool(fn, *args)
    except CardError as exc:
        return _error(exc.code)


def _resolve_rating_target(filename: str) -> dict[str, Any]:
    from app.printfilm_studio import h3_model_inventory as inventory
    from app.services.h3_lora_adapter import LoraAdapterError, resolve_h3_lora

    parts = filename.replace(chr(92), "/").split("/")
    if any(part in ("", ".", "..") for part in parts) or ":" in filename:
        raise CardError("LORA_FIELD_INVALID", "invalid LoRA filename")
    try:
        entries = inventory.load_h3_inventory()["entries"]
    except inventory.InventoryError as exc:
        raise CardError("LORA_INVENTORY_INVALID", "cannot load H3 inventory") from exc
    matches = [entry for entry in entries if entry["kind"] == "loras"
               and entry["rel_path"].split("/")[-len(parts):] == parts]
    if not matches:
        raise CardError("LORA_NOT_REGISTERED", "no matching inventory entry")
    if len(matches) != 1:
        raise CardError("LORA_AMBIGUOUS", "multiple matching inventory entries")
    entry = matches[0]
    sha = entry.get("sha256")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise CardError("LORA_SHA_UNKNOWN", "invalid inventory checksum")
    try:
        info = resolve_h3_lora({"id": entry["id"], "sha256": sha}, allow_restricted=True)
    except LoraAdapterError as exc:
        code = exc.code if exc.code in _STATUS else "LORA_INVENTORY_INVALID"
        raise CardError(code, "cannot resolve H3 rating target") from exc
    return {"id": info["id"], "restricted": info["restricted"]}


@router.post("/rating-target", summary="Resolve a local ComfyUI LoRA filename without recording a decision")
async def lookup_rating_target(request: Request, host: str | None = Depends(get_client_host)) -> Any:
    refused = _guard(request, host)
    if refused is not None:
        return refused
    body = await _json_object(request, {"filename"}, {"filename"})
    filename = body["filename"] if body else None
    if not isinstance(filename, str) or not 0 < len(filename) <= 512 or any(ord(c) < 32 for c in filename):
        return _error("LORA_FIELD_INVALID")
    return await _card_call(_resolve_rating_target, filename)


@router.post(_CARD_PATH, summary="開啟 restricted LoRA 的分級確認卡（僅本機；不寫檔）")
async def open_rating_card(request: Request, host: str | None = Depends(get_client_host)) -> Any:
    refused = _guard(request, host)
    if refused is not None:
        return refused
    payload = await _json_object(request, {"ids"}, {"ids"})
    if payload is None:
        return _error("LORA_FIELD_INVALID")
    return await _card_call(open_card, payload["ids"])


@router.post(_CARD_PATH + "/{card_id}/confirm", summary="確認卡：逐項勾選＋明確分級後才寫決策檔（僅本機）")
async def confirm_rating_card(card_id: str, request: Request, host: str | None = Depends(get_client_host)) -> Any:
    refused = _guard(request, host)
    if refused is not None:
        return refused
    payload = await _json_object(request, {"items"}, {"items"})
    if payload is None:
        return _error("LORA_FIELD_INVALID")
    return await _card_call(confirm_card, card_id, payload["items"])


@router.post(_CARD_PATH + "/{card_id}/cancel", summary="取消確認卡：不寫任何決策（僅本機）")
async def cancel_rating_card(card_id: str, request: Request, host: str | None = Depends(get_client_host)) -> Any:
    refused = _guard(request, host)
    if refused is not None:
        return refused
    if await _json_object(request, set(), set()) is None:
        return _error("LORA_FIELD_INVALID")
    return await _card_call(cancel_card, card_id)
