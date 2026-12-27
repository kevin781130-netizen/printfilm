"""H3 S2 P3-2-A｜操作員分級決策檔寫入端（append-only JSONL，fail-closed，先到優先）。

讀取端是 comfyui.dispatch 的閘門（只讀 FILMPRINT_H3_RATING_DECISIONS 指定的檔）；本模組只負責「寫入」那一行：
- 路徑只來自同一個環境變數；未設／空白 → 拒寫（不猜預設位置、不建目錄）。
- 欄位全部驗證：id／sha256 須與 H3 S1 清單（kind=loras）一致、content_rating ∈ 列舉、decided_at 為 UTC ISO-8601、
  confirmer 固定 "user"（不是參數）、rating_source／rating_decision_id 為非空字串。
- 同一 id 先到優先：檔內已有任何以該 id 命名的行（含無效或無法解析但文字上含此 id 的壞行）→ LORA_DUPLICATE_ID。
- 寫入失敗一律拋 RatingDecisionError，不吞錯。進程內以鎖保護「掃描＋附加」；跨進程競態不在保證範圍。
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.printfilm_studio import h3_model_inventory as inventory
from app.services.comfyui.dispatch import ALLOWED_CONTENT_RATINGS, RATING_DECISIONS_ENV

CONFIRMER = "user"
DEFAULT_RATING_SOURCE = "operator_review"
_UTC_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_LOCK = threading.Lock()


class RatingDecisionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_utc(value: Any) -> bool:
    if not isinstance(value, str) or _UTC_RE.fullmatch(value) is None:
        return False
    try:
        datetime.strptime(value[:-1].split(".")[0], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return False
    return True


def _decisions_path() -> Path:
    raw = os.environ.get(RATING_DECISIONS_ENV)
    if not isinstance(raw, str) or not raw.strip():
        raise RatingDecisionError("LORA_DECISIONS_PATH_UNSET", f"{RATING_DECISIONS_ENV} is not set; refusing to write")
    return Path(raw)


def _existing_text(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise RatingDecisionError("LORA_DECISIONS_WRITE_FAILED", "existing decisions file cannot be read") from exc


def _already_decided(text: str, lora_id: str) -> bool:
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            if lora_id in line:
                return True          # an unparsable line that names the id must not let a duplicate through
            continue
        if isinstance(rec, dict) and rec.get("id") == lora_id:
            return True              # any record for this id (valid or not) counts: first write wins
    return False


def record_rating_decision(*, lora_id: Any, sha256: Any, content_rating: Any, rating_decision_id: Any,
                           rating_source: Any = DEFAULT_RATING_SOURCE, decided_at: Any = None) -> dict[str, str]:
    path = _decisions_path()
    if not isinstance(lora_id, str):
        raise RatingDecisionError("LORA_NOT_REGISTERED", "LoRA id must be a string")
    try:
        entries = inventory.load_h3_inventory()["entries"]
    except inventory.InventoryError as exc:
        raise RatingDecisionError("LORA_INVENTORY_INVALID", str(exc)) from exc
    entry = next((e for e in entries if e["kind"] == "loras" and e["id"] == lora_id), None)
    if entry is None:
        raise RatingDecisionError("LORA_NOT_REGISTERED", "LoRA is not in the H3 inventory")
    if not (isinstance(sha256, str) and _SHA_RE.match(sha256) and sha256 == entry["sha256"]):
        raise RatingDecisionError("LORA_SHA_MISMATCH", "sha256 does not match the H3 inventory")
    if not (isinstance(content_rating, str) and content_rating in ALLOWED_CONTENT_RATINGS):
        raise RatingDecisionError("LORA_RATING_INVALID", "content_rating must be one of general/sensitive/nsfw")
    if decided_at is None:
        decided_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not (_valid_utc(decided_at) and _nonempty(rating_source) and _nonempty(rating_decision_id)):
        raise RatingDecisionError("LORA_FIELD_INVALID", "decided_at must be UTC ISO-8601; rating_source and rating_decision_id must be non-empty")
    record = {"id": lora_id, "sha256": sha256, "content_rating": content_rating, "decided_at": decided_at,
              "confirmer": CONFIRMER, "rating_source": rating_source, "rating_decision_id": rating_decision_id}
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _LOCK:
        text = _existing_text(path)
        if _already_decided(text, lora_id):
            raise RatingDecisionError("LORA_DUPLICATE_ID", "a decision for this LoRA already exists (first write wins)")
        prefix = "\n" if text and not text.endswith("\n") else ""
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, (prefix + line).encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            raise RatingDecisionError("LORA_DECISIONS_WRITE_FAILED", "decisions file cannot be written") from exc
    return record


def precheck_ids(lora_ids: list[str]) -> None:
    """寫入前的唯讀預檢（不寫檔）：環境變數已設、檔案可讀、這些 id 都還沒有決策。任一不符即拋 RatingDecisionError。"""
    path = _decisions_path()
    with _LOCK:
        text = _existing_text(path)
    for lora_id in lora_ids:
        if _already_decided(text, lora_id):
            raise RatingDecisionError("LORA_DUPLICATE_ID", "a decision for this LoRA already exists (first write wins)")
