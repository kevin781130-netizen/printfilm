"""Step 3 批量生成派發 API：僅專案擁有者；驗證 Step 1/2 閘門後只「建立並落盤計畫」，不啟動 ComfyUI／GPU。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.api.blocking import get_service as get_blocking_service
from app.api.model_options import get_owned_project_id, get_store
from app.services.batch_plan import BatchPlanError, BatchPlanService
from app.services.blocking.service import BlockingJobService, BlockingServiceError
from app.services.model_options import ModelOptionsError, SelectionStore

router = APIRouter(prefix="/projects", tags=["batch-generate"])


def _root() -> Path:
    env = os.environ.get("FILMPRINT_BATCH_ROOT", "").strip()
    return Path(env) if env else Path(os.environ.get("FILMPRINT_DATA_DIR", "data")) / "batches"


def get_plan_service() -> BatchPlanService:
    return BatchPlanService(_root())


class Step1Gate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    script_confirmed: StrictBool
    storyboard_confirmed: StrictBool
    turnaround_locked: StrictBool


class Step2Gate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str = Field(pattern="^(approved|skipped)$")
    blocking_job_id: str | None = Field(default=None, max_length=64)


class ShotPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_id: str = Field(max_length=64)
    duration_sec: float
    blocking: str = Field(pattern="^(use|skip)$")


class BatchGenerateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step1: Step1Gate
    step2: Step2Gate
    shots: list[ShotPlan] = Field(min_length=1, max_length=200)
    burn_subtitles: StrictBool = True
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


@router.post("/{project_id}/batch-generate", summary="建立批量生成任務（只落盤計畫，不動 GPU）")
async def create_batch_generate(
    body: BatchGenerateBody,
    project_id: int = Depends(get_owned_project_id),
    plans: BatchPlanService = Depends(get_plan_service),
    store: SelectionStore = Depends(get_store),
    blocking: BlockingJobService = Depends(get_blocking_service),
) -> dict[str, Any]:
    try:
        latest = await run_in_threadpool(blocking.latest, project_id)
        selection = await run_in_threadpool(store.get, project_id)
    except BlockingServiceError as exc:
        raise HTTPException(status_code=500, detail={"code": exc.code, "message": str(exc)}) from exc
    except ModelOptionsError as exc:
        raise HTTPException(status_code=503, detail={"code": exc.code, "message": str(exc)}) from exc
    try:
        return await run_in_threadpool(
            lambda: plans.create(
                project_id,
                step1=body.step1.model_dump(), step2=body.step2.model_dump(),
                shots=[s.model_dump() for s in body.shots], burn_subtitles=body.burn_subtitles,
                model_selection=dict(selection["selection"]),
                latest_blocking_job_id=latest["job_id"] if latest else None,
                idempotency_key=body.idempotency_key,
            )
        )
    except BatchPlanError as exc:
        status = 409 if exc.code.endswith("NOT_CONFIRMED") or exc.code == "BLOCKING_JOB_MISMATCH" else 422
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)}) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail={"code": "BATCH_STORAGE_UNAVAILABLE", "message": "cannot persist plan"}) from exc
