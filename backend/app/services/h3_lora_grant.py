"""H3 S2 P3-2-C: parse the confirm-card result that the UI forwards as multipart form fields.

Strict and fail-closed: absent fields add nothing (the dispatch gate then refuses restricted LoRA); only the exact
strings "true"/"false" are flag spellings; ack ids must be a JSON list of short non-empty strings. This module never
authorises anything itself — h3_lora_gate still demands the decision-file record and the sha binding.
"""
from __future__ import annotations

import json

MAX_ACK_IDS = 32
MAX_ID_LEN = 64


def parse_lora_grant(allow_restricted: str, restricted_ack_ids: str) -> dict:
    grant: dict = {}
    if allow_restricted != "":
        if allow_restricted not in ("true", "false"):
            raise ValueError("LORA_INVALID_FLAG: allow_restricted must be exactly 'true' or 'false'")
        grant["allow_restricted"] = allow_restricted == "true"
    if restricted_ack_ids != "":
        bad = "LORA_ACK_MISSING: restricted_ack_ids must be a JSON array of non-empty id strings"
        try:
            ids = json.loads(restricted_ack_ids)
        except (TypeError, ValueError):
            raise ValueError(bad) from None
        if (not isinstance(ids, list) or len(ids) > MAX_ACK_IDS
                or not all(isinstance(i, str) and 0 < len(i) <= MAX_ID_LEN for i in ids)):
            raise ValueError(bad)
        grant["restricted_ack_ids"] = ids
    return grant
