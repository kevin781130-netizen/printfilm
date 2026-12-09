"""模型庫狀態機（有證據來源、可持久化）。

整合既有 Model Pack 掃描、Engine Manifest／Runtime Profile、Workflow Registry 與 ComfyUI `/object_info`，
不新增第二套模型管理。狀態由「證據帳本」（`model_state_evidence`）與「目前環境脈絡」推導：

    DISCOVERED → REGISTERED → COMPATIBLE → AVAILABLE → LOADED → INFERENCE_VERIFIED
    旁支：INCOMPATIBLE（架構／Workflow 不相容）、MISSING_DEPENDENCY（缺節點或權重）

四個必須分開的概念：
    模型存在（DISCOVERED）／架構相容（COMPATIBLE）／Runtime 可用（AVAILABLE、LOADED）／真實推論通過（INFERENCE_VERIFIED）

每筆證據綁定三個維度：模型檔案版本（artifact_fp）、Runtime 身分（runtime_identity）、Workflow 版本（workflow_key + sha）。
評估時把證據與「目前脈絡」逐維度比對：
    CURRENT      全部相符 → 計入有效狀態
    STALE        任一維度與目前脈絡不同 → 模型檔案或 Workflow 已變更，舊驗收作廢，必須重新評估
    UNCONFIRMED  目前脈絡缺少該維度（例如 Runtime 沒啟動、無法讀取檔案身分）→ 只能當作「上次已知」，不宣稱有效

證據值為空字串代表「該維度不適用」，視為相符。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_engines import ModelStateEvidenceRow

LEVELS = ("DISCOVERED", "REGISTERED", "COMPATIBLE", "AVAILABLE", "LOADED", "INFERENCE_VERIFIED")
NEGATIVE_LEVELS = ("INCOMPATIBLE", "MISSING_DEPENDENCY")
ALL_STATES = (*LEVELS, *NEGATIVE_LEVELS)
_RANK = {name: index for index, name in enumerate(LEVELS)}
_DIMENSIONS = ("artifact_fp", "runtime_identity", "workflow_key", "workflow_sha")


@dataclass(frozen=True)
class StateContext:
    """目前環境脈絡；None 代表「此刻無法確認」，與空字串（不適用）不同。"""

    artifact_fp: str | None = None
    runtime_identity: str | None = None
    workflow_key: str | None = None
    workflow_sha: str | None = None

    def as_row_values(self) -> dict[str, str]:
        return {name: (getattr(self, name) or "") for name in _DIMENSIONS}


@dataclass
class Evidence:
    """帳本列的純資料版本（評估函式不依賴 ORM）。"""

    level: str
    artifact_fp: str = ""
    runtime_identity: str = ""
    workflow_key: str = ""
    workflow_sha: str = ""
    source: str = ""
    observed_at: datetime | None = None
    count: int = 1
    detail: dict[str, Any] = field(default_factory=dict)


def fingerprint(parts: Iterable[Any]) -> str:
    """把一組穩定識別資料（檔名、大小、檔頭雜湊…）收斂成 32 字元指紋；順序無關。"""
    normalized = sorted(json.dumps(part, sort_keys=True, ensure_ascii=False, default=str) for part in parts)
    return hashlib.sha256("\n".join(normalized).encode("utf-8")).hexdigest()[:32]


def _row_status(row: Evidence, ctx: StateContext) -> str:
    unconfirmed = False
    for name in _DIMENSIONS:
        recorded = getattr(row, name) or ""
        current = getattr(ctx, name)
        if not recorded:
            continue
        if current is None:
            unconfirmed = True
        elif current != recorded:
            return "STALE"
    return "UNCONFIRMED" if unconfirmed else "CURRENT"


def evaluate(rows: Iterable[Evidence], ctx: StateContext) -> dict[str, Any]:
    """證據 + 目前脈絡 → 有效狀態。

    - state：CURRENT 證據中達到的最高正向狀態；若同一脈絡下較新的負向證據（INCOMPATIBLE／MISSING_DEPENDENCY）
      晚於它，則回報負向狀態（最近一次檢查發現問題）。沒有任何有效證據時為 UNKNOWN。
    - last_known：沒有 CURRENT 證據時，UNCONFIRMED 證據中最高的狀態（例如 Runtime 離線），只供顯示。
    - stale_levels：因模型檔案／Workflow／Runtime 變更而作廢的狀態，需重新評估。
    """
    items = list(rows)
    classified = [(row, _row_status(row, ctx)) for row in items]
    current = [row for row, status in classified if status == "CURRENT"]
    positives = [row for row in current if row.level in _RANK]
    negatives = [row for row in current if row.level in NEGATIVE_LEVELS]
    top = max(positives, key=lambda row: _RANK[row.level], default=None)
    state = top.level if top else "UNKNOWN"
    if negatives:
        newest_negative = max(negatives, key=lambda row: row.observed_at or datetime.min)
        if top is None or (newest_negative.observed_at or datetime.min) >= (top.observed_at or datetime.min):
            state = newest_negative.level
    unconfirmed = [row for row, status in classified if status == "UNCONFIRMED" and row.level in _RANK]
    last_known = max(unconfirmed, key=lambda row: _RANK[row.level]).level if unconfirmed and not positives else None
    stale = sorted({row.level for row, status in classified if status == "STALE"}, key=lambda name: ALL_STATES.index(name))
    return {
        "state": state,
        "reached": sorted({row.level for row in positives}, key=lambda name: _RANK[name]),
        "last_known": last_known,
        "stale_levels": stale,
        "needs_reevaluation": bool(stale),
        "evidence": [
            {"level": row.level, "status": status, "source": row.source, "count": row.count,
             "observed_at": row.observed_at.isoformat() if row.observed_at else None}
            for row, status in sorted(classified, key=lambda pair: (pair[0].observed_at or datetime.min), reverse=True)[:12]
        ],
    }


def _to_evidence(row: ModelStateEvidenceRow) -> Evidence:
    return Evidence(level=row.level, artifact_fp=row.artifact_fp or "", runtime_identity=row.runtime_identity or "",
                    workflow_key=row.workflow_key or "", workflow_sha=row.workflow_sha or "", source=row.source or "",
                    observed_at=row.observed_at, count=int(row.count or 1), detail=dict(row.detail or {}))


async def record_evidence(db: AsyncSession, subject_kind: str, subject_id: str, level: str, ctx: StateContext, *,
                          source: str, detail: dict[str, Any] | None = None, actor_id: int | None = None) -> ModelStateEvidenceRow:
    """記錄一次觀察；同一（主體、狀態、脈絡）重複觀察只更新時間與次數。不 commit，由呼叫端決定交易。"""
    if level not in ALL_STATES:
        raise ValueError(f"未知的模型狀態：{level}")
    if subject_kind not in {"model", "lora", "workflow"}:
        raise ValueError(f"未知的主體類型：{subject_kind}")
    values = ctx.as_row_values()
    existing = (await db.execute(select(ModelStateEvidenceRow).where(
        ModelStateEvidenceRow.subject_kind == subject_kind, ModelStateEvidenceRow.subject_id == subject_id,
        ModelStateEvidenceRow.level == level, *[getattr(ModelStateEvidenceRow, name) == value for name, value in values.items()],
    ))).scalar_one_or_none()
    now = datetime.now().astimezone()
    if existing is not None:
        existing.count = int(existing.count or 1) + 1
        existing.observed_at = now
        existing.source = source or existing.source
        if detail is not None:
            existing.detail = detail
        return existing
    row = ModelStateEvidenceRow(subject_kind=subject_kind, subject_id=subject_id, level=level, source=source, detail=detail,
                                actor_id=actor_id, observed_at=now, first_observed_at=now, **values)
    db.add(row)
    await db.flush()
    return row


async def load_evidence(db: AsyncSession, subject_kind: str, subject_id: str) -> list[Evidence]:
    rows = (await db.execute(select(ModelStateEvidenceRow).where(
        ModelStateEvidenceRow.subject_kind == subject_kind, ModelStateEvidenceRow.subject_id == subject_id,
    ))).scalars().all()
    return [_to_evidence(row) for row in rows]


async def subject_state(db: AsyncSession, subject_kind: str, subject_id: str, ctx: StateContext) -> dict[str, Any]:
    return evaluate(await load_evidence(db, subject_kind, subject_id), ctx)


def dispatch_gate(result: dict[str, Any], *, runtime_online: bool) -> tuple[bool, str | None, str]:
    """是否可派發：(dispatchable, blocker, basis)。可配置 ≠ 已驗證可派發。

    - 目前脈絡下已有 AVAILABLE 以上的有效證據 → 可派發（basis=CURRENT_EVIDENCE）。
    - Runtime 離線但「上次已知」曾經 INFERENCE_VERIFIED／LOADED，且沒有任何作廢證據 → 可派發（LAST_VERIFIED_OFFLINE）；
      派發時 Provider 仍會再以 /object_info 驗證一次，失敗就拒絕。
    - 其餘（只有 DECLARED／DISCOVERED、從未驗證、證據已作廢、負向狀態）→ 不可派發，並指出原因。
    """
    state = result["state"]
    if state in NEGATIVE_LEVELS:
        return False, state, "CURRENT_EVIDENCE"
    if state in LEVELS and _RANK[state] >= _RANK["AVAILABLE"]:
        return True, None, "CURRENT_EVIDENCE"
    if not runtime_online and result.get("last_known") in {"AVAILABLE", "LOADED", "INFERENCE_VERIFIED"} and not result["stale_levels"]:
        return True, None, "LAST_VERIFIED_OFFLINE"
    if result["stale_levels"]:
        return False, "EVIDENCE_STALE", "CURRENT_EVIDENCE"
    return False, "RUNTIME_NOT_VERIFIED", "NONE"
