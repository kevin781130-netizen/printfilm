"""導演台工作流後端接線（W4117）：每鏡出片請求規劃（dry-run）與 tela 出片（需明確確認 GPU）。

/plan 只算請求（參考上限、模型複選、模式節奏），不連引擎；/render 必須 confirm_gpu=true
且設了本機 FILMPRINT_TELA_BASE_URL 才會連 tela serve，否則 fail-closed。
"""
from __future__ import annotations

import os
import uuid
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.deps import get_current_user
from app.services import tela_serve_client as tela
from app.services.storage import STATIC_ROOT

router = APIRouter(prefix="/director-workflow", tags=["director-workflow"])


class ShotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_no: int
    prompt: str
    duration_s: float = 5
    refs: list[str] = Field(default_factory=list, max_length=200)
    character_refs: list[str] = Field(default_factory=list, max_length=200)
    size: str | None = None
    seed: int | None = None


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str
    ref_cap: int = tela.REF_DEFAULT
    models: list[str]
    allowed_models: list[str]
    shots: list[ShotIn] = Field(min_length=1, max_length=200)
    confirm_gpu: bool = False


def _plans(body: PlanIn) -> list[tela.ShotPlan]:
    try:
        models = tela.resolve_models(body.models, body.allowed_models)
        return [tela.build_shot_request(s.model_dump(), mode=body.mode, ref_cap=body.ref_cap, models=models) for s in body.shots]
    except tela.TelaRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _view(plan: tela.ShotPlan) -> dict[str, Any]:
    return {"shot_no": plan.shot_no, "duration_s": plan.duration_s, "dropped_refs": plan.dropped_refs, "body": plan.body}


def _client_factory() -> tela.Transport:
    base = os.environ.get("FILMPRINT_TELA_BASE_URL", "").strip()
    host = urlparse(base).hostname if base else None
    if host not in ("127.0.0.1", "localhost"):
        raise HTTPException(status_code=503, detail="未設定本機 tela 引擎（FILMPRINT_TELA_BASE_URL）")
    return tela.HttpTransport(base)


@router.post("/plan", summary="每鏡出片請求規劃（dry-run，不連引擎）")
async def plan(body: PlanIn, _user: Any = Depends(get_current_user)) -> dict[str, Any]:
    plans = _plans(body)
    return {"mode": body.mode, "music": plans[0].music, "models": plans[0].models, "shots": [_view(p) for p in plans]}


@router.post("/render", summary="逐鏡送 tela 出片（需 confirm_gpu）")
async def render(body: PlanIn, _user: Any = Depends(get_current_user)) -> dict[str, Any]:
    if not body.confirm_gpu:
        raise HTTPException(status_code=400, detail="出片會使用 GPU，必須明確 confirm_gpu=true")
    plans = sorted(_plans(body), key=lambda p: p.shot_no)
    if len({p.shot_no for p in plans}) != len(plans):
        raise HTTPException(status_code=400, detail="鏡頭序號重複")
    transport = _client_factory()
    target = STATIC_ROOT.resolve() / "generated" / "director"
    target.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for p in plans:
        try:
            data = await run_in_threadpool(tela.render_shot, transport, p)
        except (tela.TelaRenderError, OSError) as exc:
            raise HTTPException(status_code=502, detail=f"第 {p.shot_no} 鏡出片失敗：{exc}") from exc
        name = f"{uuid.uuid4().hex}.mp4"
        (target / name).write_bytes(data)
        results.append({"shot_no": p.shot_no, "url": f"/static/generated/director/{name}"})
    return {"mode": body.mode, "music": plans[0].music, "shots": results}
