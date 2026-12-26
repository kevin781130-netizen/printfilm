"""S-c 管線儀表狀態查詢：``GET /api/projects/{id}/pipeline/status``（僅專案擁有者）。

回傳正規 8 段（``CANONICAL_PIPELINE_STAGES``）＋最近一次記錄的交付報告（或誠實的
``no_report``）。**無寫入端點**——報告由交付整合方直接呼叫
``services/pipeline_reports.record_report`` 落盤（不经 REST，杜絕任意偽造報告）；
儀表只讀。無報告時回 ``no_report``＋null，前端如實顯示 unverified，不假裝。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool

from app.api.model_options import get_owned_project_id
from app.services.pipeline_reports import (
    CANONICAL_PIPELINE_STAGES,
    PipelineReportError,
    latest_report,
)

router = APIRouter(prefix="/projects", tags=["pipeline-status"])


@router.get("/{project_id}/pipeline/status", summary="查詢 H3 管線 8 段狀態與最近交付報告（僅.owner）")
async def pipeline_status(project_id: int = Depends(get_owned_project_id)) -> dict[str, Any]:
    try:
        report = await run_in_threadpool(latest_report, project_id)
    except PipelineReportError as exc:
        # 報告檔損毀/不可讀：誠實 500 stable code，不偽裝成 no_report。
        status_code = 500
        raise HTTPException(
            status_code=status_code,
            detail={"code": exc.code, "message": "pipeline report is unavailable"},
        ) from None
    if report is None:
        return {"status": "no_report", "stages": list(CANONICAL_PIPELINE_STAGES), "report": None}
    return {"status": "reported", "stages": list(CANONICAL_PIPELINE_STAGES), "report": report}