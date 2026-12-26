"""G6（FP）：MV／對嘴後端 REST——唯讀規劃端點，薄包裝純 CPU 服務。

範圍（FP_GAP2_REPORT §3 G6）：把 mv_preproduction_service（人聲偵測／歌詞對齊／
節拍切鏡）與 lipsync_schedule（A11 對嘴契約 build_schedule）暴露為 REST，供前端
MV／對嘴預覽 Consum。

嚴守：
- **只 CPU 契約**：不載入模型、不產生音訊／影像、不碰 GPU／ComfyUI。歌聲對嘴與
  VACE 實際生成均 **GATED NOT RUN**（本檔只規劃／排程，不生成）。
- **唯讀**：不寫庫（僅 owner 檢查之 DB 讀）、不觸發生成。
- 端點需**已登入＋專案 owner**；跨專案／不存在專案回**同形 404**（不洩漏存在性）。
- 輸入大小／深度／NaN／超長上限 **fail-closed**（Pydantic allow_inf_nan=False＋
  長度上限＋服務層 fail-closed）。
- 輸出不洩漏本機路徑（服務純計算、本無路徑； defensively 只回結構化資料）。
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_user
from app.models import Project, User
from app.services import lipsync_schedule as _lipsync
from app.services import mv_preproduction_service as _mv

router = APIRouter(prefix="/mv", tags=["mv-preproduction"])

# 輸入上限（fail-closed；避免超大清單耗資源）。
_MAX_LYRICS = 512
_MAX_CHARS = 512
_MAX_RMS = 200_000
_MAX_DIALOGUES = 512
_MAX_TEXT = 4096


class _Strict(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)  # 拒 NaN/±Inf


class MvPlanShotsIn(_Strict):
    project_id: int = Field(gt=0)
    duration_sec: float = Field(gt=0, le=24 * 3600)
    bpm: float = Field(gt=0, le=1000)
    lyrics: list[str] = Field(default_factory=list, max_length=_MAX_LYRICS)
    character_ids: list[str] = Field(default_factory=list, max_length=_MAX_CHARS)
    rms_curve: Optional[list[float]] = Field(default=None, max_length=_MAX_RMS)
    frame_ms: int = Field(default=100, gt=0, le=10_000)
    threshold: float = Field(default=0.05, ge=0, le=1)

    def checked(self) -> None:
        for s in self.lyrics:
            if len(s) > _MAX_TEXT:
                raise HTTPException(status_code=422, detail="LYRICS_TOO_LONG")
        for c in self.character_ids:
            if len(c) > _MAX_TEXT:
                raise HTTPException(status_code=422, detail="CHARACTER_IDS_TOO_LONG")


class DialogueIn(_Strict):
    # R2 (P3)：StrictStr|StrictInt 拒 bool（lax int 會把 True 變 1）。
    shot_id: StrictStr | StrictInt
    speaker_id: str = Field(min_length=1, max_length=_MAX_TEXT)
    text: str = Field(min_length=1, max_length=_MAX_TEXT)
    start_ms: float = Field(ge=0)
    end_ms: float = Field(ge=0)
    subtitle_text: Optional[str] = Field(default=None, max_length=_MAX_TEXT)
    subtitle_start_ms: Optional[float] = Field(default=None, ge=0)
    subtitle_end_ms: Optional[float] = Field(default=None, ge=0)


class LipsyncSceneIn(_Strict):
    # R2 (P3)：StrictStr|StrictInt 拒 bool（lax int 會把 True 變 1）。
    shot_id: StrictStr | StrictInt
    duration_ms: float = Field(gt=0, le=24 * 3600 * 1000)
    audio_start_ms: Optional[float] = Field(default=0.0, ge=0)
    audio_end_ms: Optional[float] = Field(default=None, ge=0)
    audio_track_id: Optional[str] = Field(default=None, max_length=_MAX_TEXT)
    dialogues: list[DialogueIn] = Field(default_factory=list, max_length=_MAX_DIALOGUES)
    offset_ms: float = Field(default=0.0, ge=0)


class LipsyncScheduleIn(_Strict):
    project_id: int = Field(gt=0)
    scene: LipsyncSceneIn
    tolerance_ms: Optional[float] = Field(default=None, ge=0, le=60_000)


async def _get_owned_project(db: AsyncSession, project_id: int, user: User) -> Project:
    """owner 檢查；不存在／跨專案同形 404（不洩漏存在性）。"""
    result = await db.execute(
        select(Project).where(Project.id == project_id, Project.user_id == user.id))
    project = result.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


@router.post("/plan-shots")
async def mv_plan_shots(
    body: MvPlanShotsIn,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """MV 前置：RMS 人聲偵測 → 歌詞對齊 → BPM 節拍切鏡（純 CPU，不生成）。"""
    body.checked()
    try:
        await _get_owned_project(db, body.project_id, user)
    except SQLAlchemyError:
        raise HTTPException(status_code=500, detail="INTERNAL_ERROR") from None
    vocal = _mv.detect_vocal_segments(
        body.rms_curve or [], body.frame_ms, body.threshold)
    cues = _mv.align_lyrics_no_overlap(
        body.lyrics, vocal["vocal"], body.duration_sec)
    try:
        plan = _mv.plan_mv_shots(
            body.duration_sec, body.bpm, cues, vocal["vocal"], body.character_ids)
    except _mv.MvPreproductionError as exc:
        # R2 (P2-1)：預估鏡數超上限 → 422（產出前即拒）。
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc).partition(": ")[2]}) from None
    return {"project_id": body.project_id, **plan,
            "vocal_segments": vocal["vocal"], "lyric_cues": cues}


@router.post("/lipsync-schedule")
async def mv_lipsync_schedule(
    body: LipsyncScheduleIn,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """A11 對嘴契約：由 scene（音軌＋對白）建排程（純 CPU；歌聲對嘴生成 GATED）。"""
    try:
        await _get_owned_project(db, body.project_id, user)
    except SQLAlchemyError:
        raise HTTPException(status_code=500, detail="INTERNAL_ERROR") from None
    dialogues = tuple(
        _lipsync.DialogueLine(
            shot_id=d.shot_id, speaker_id=d.speaker_id, text=d.text,
            start_ms=d.start_ms, end_ms=d.end_ms, subtitle_text=d.subtitle_text,
            subtitle_start_ms=d.subtitle_start_ms, subtitle_end_ms=d.subtitle_end_ms)
        for d in body.scene.dialogues)
    scene = _lipsync.ScenePlan(
        shot_id=body.scene.shot_id, duration_ms=body.scene.duration_ms,
        audio_start_ms=body.scene.audio_start_ms,
        audio_end_ms=body.scene.audio_end_ms,
        audio_track_id=body.scene.audio_track_id, dialogues=dialogues,
        offset_ms=body.scene.offset_ms)
    kw: dict[str, Any] = {}
    if body.tolerance_ms is not None:
        kw["tolerance_ms"] = body.tolerance_ms
    try:
        schedule = _lipsync.build_schedule(scene, **kw)
    except _lipsync.LipsyncError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"{getattr(exc, 'code', 'LIPSYNC_INVALID')}: {exc}") from None
    return {"project_id": body.project_id,
            "entries": [asdict(e) for e in schedule.entries],
            "restrictions": [asdict(r) for r in schedule.restrictions],
            "tolerance_ms": schedule.tolerance_ms}
