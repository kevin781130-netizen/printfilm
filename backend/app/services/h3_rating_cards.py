"""H3 S2 P3-2-C｜操作員分級「確認卡」流程：open → 逐項勾選＋明確 content_rating → confirm｜cancel。

- 卡片只存在本進程記憶體（有上限與 TTL）；卡片 id 為 secrets.token_hex(16)。open 只收已登記且政策為 restricted 的 LoRA id。
- confirm 只在「卡上每一項都 checked 為嚴格 True、且帶明確合法 content_rating」時才寫檔：先全部驗證與預檢
  （環境變數、檔案可讀、無重複決策），才逐筆呼叫既有 record_rating_decision；任何驗證不過 → 一行都不寫、卡片維持 pending。
- cancel／過期／已確認 的卡片不能再 confirm（單次使用）。confirm 成功回傳 allow_restricted=True 與 restricted_ack_ids，
  供呼叫端交給 h3_lora_gate；本模組不放寬閘門，閘門仍會重驗決策檔與 sha。
- 稽核欄位由寫入端補齊：id／sha256／content_rating／decided_at（伺服器時間）／confirmer 固定 "user"／rating_source／rating_decision_id=card-<card>:<id>。
- 限制：逐筆附加無法在中途 I/O 失敗時回滾（append-only），失敗時已寫入的行會留下。
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any

from app.services.comfyui.dispatch import ALLOWED_CONTENT_RATINGS
from app.services.h3_lora_adapter import LoraAdapterError, resolve_h3_lora
from app.services.h3_rating_decisions import RatingDecisionError, precheck_ids, record_rating_decision

CARD_TTL_SECONDS = 900
MAX_OPEN_CARDS = 256
MAX_ITEMS_PER_CARD = 16
RATING_CHOICES = sorted(ALLOWED_CONTENT_RATINGS)
_ITEM_KEYS = frozenset({"id", "checked", "content_rating"})
_CARD_ID_CHARS = frozenset("0123456789abcdef")
_LOCK = threading.Lock()
_CARDS: dict[str, dict[str, Any]] = {}


class CardError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def reset_for_tests() -> None:
    with _LOCK:
        _CARDS.clear()


def _expired(card: dict[str, Any]) -> bool:
    return time.monotonic() - card["created"] > CARD_TTL_SECONDS


def _public(card_id: str, card: dict[str, Any]) -> dict[str, Any]:
    return {"card_id": card_id, "state": card["state"], "items": [dict(i) for i in card["items"]]}


def open_card(lora_ids: Any) -> dict[str, Any]:
    if not isinstance(lora_ids, list) or not lora_ids or len(lora_ids) > MAX_ITEMS_PER_CARD or not all(isinstance(i, str) for i in lora_ids):
        raise CardError("LORA_FIELD_INVALID", "ids must be a non-empty list of strings")
    if len(set(lora_ids)) != len(lora_ids):
        raise CardError("LORA_FIELD_INVALID", "duplicate id")
    items = []
    for lora_id in lora_ids:
        try:
            info = resolve_h3_lora(lora_id, allow_restricted=True)
        except LoraAdapterError as exc:
            raise CardError("LORA_NOT_REGISTERED" if exc.code == "LORA_NOT_REGISTERED" else "LORA_FIELD_INVALID", "LoRA cannot be rated") from exc
        if not info["restricted"]:
            raise CardError("LORA_FIELD_INVALID", "only restricted LoRAs need a rating card")
        items.append({"id": info["id"], "name": info["name"], "sha256": info["sha256"], "rating_choices": list(RATING_CHOICES)})
    with _LOCK:
        for cid in [c for c, v in _CARDS.items() if v["state"] != "pending" or _expired(v)]:
            del _CARDS[cid]
        if len(_CARDS) >= MAX_OPEN_CARDS:
            raise CardError("LORA_TOO_MANY_CARDS", "too many open cards")
        card_id = secrets.token_hex(16)
        card = {"state": "pending", "created": time.monotonic(), "items": items}
        _CARDS[card_id] = card
        return _public(card_id, card)


def _lookup_open(card_id: Any) -> dict[str, Any]:
    if not (isinstance(card_id, str) and len(card_id) == 32 and set(card_id) <= _CARD_ID_CHARS) or card_id not in _CARDS:
        raise CardError("LORA_CARD_NOT_FOUND", "unknown card")
    card = _CARDS[card_id]
    if card["state"] != "pending" or _expired(card):
        raise CardError("LORA_CARD_CLOSED", "card is closed")
    return card


def cancel_card(card_id: Any) -> dict[str, Any]:
    with _LOCK:
        card = _lookup_open(card_id)
        card["state"] = "cancelled"
        return {"status": "cancelled", "card_id": card_id, "state": "cancelled"}


def _validated_ratings(card: dict[str, Any], items: Any) -> dict[str, str]:
    missing = CardError("LORA_ACK_MISSING", "every item must be ticked with an explicit content_rating")
    if not isinstance(items, list):
        raise missing
    ratings: dict[str, str] = {}
    for item in items:
        if not (isinstance(item, dict) and set(item) == _ITEM_KEYS and isinstance(item["id"], str)):
            raise missing
        if item["checked"] is not True or item["id"] in ratings:
            raise missing
        rating = item["content_rating"]
        if not (isinstance(rating, str) and rating in ALLOWED_CONTENT_RATINGS):
            raise missing
        ratings[item["id"]] = rating
    if set(ratings) != {i["id"] for i in card["items"]}:
        raise missing
    return ratings


def confirm_card(card_id: Any, items: Any) -> dict[str, Any]:
    with _LOCK:
        card = _lookup_open(card_id)
        ratings = _validated_ratings(card, items)
        ids = [i["id"] for i in card["items"]]
        try:
            precheck_ids(ids)
            recorded = [
                record_rating_decision(lora_id=i["id"], sha256=i["sha256"], content_rating=ratings[i["id"]],
                                       rating_decision_id=f"card-{card_id}:{i['id']}")
                for i in card["items"]
            ]
        except RatingDecisionError as exc:
            raise CardError(exc.code, "decision could not be recorded") from exc
        card["state"] = "confirmed"
        return {"status": "confirmed", "card_id": card_id, "state": "confirmed", "allow_restricted": True,
                "restricted_ack_ids": ids, "recorded": recorded}
