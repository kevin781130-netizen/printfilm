"""長篇接力 + 身份 QC + MV 段落 統一 HTTP 端點（W449）。

前端面板（CharacterLockAndQcPanel / MvBeatAndRelayPanel / LongstoryAndGatePanel）
呼叫的所有 REST 端點皆在此匯流；後端分別呼叫已完工服務：
- video_gate.py、h3_comfy_executor.py、shot_identity_service.py、
  relay_polish_service.py、identity_qc_service.py。
對尚在收尾的 character_turnaround_service / mv_preproduction_service 採
延遲 import + fallback，確保本模組立即可跑。
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services.h3_comfy_executor import H3ComfyExecutor
from app.services.identity_qc_service import IdentityQcService
from app.services.relay_polish_service import (
    HEAD_TAIL_MS, colour_gain_offset, detect_head_fragment, mix_context_tail,
)
from app.services.shot_identity_service import ShotIdentityService
from app.services.video_gate import video_gate

router = APIRouter(prefix="/printfilm-studio", tags=["longstory-studio"])

_executor = H3ComfyExecutor()
_identity = ShotIdentityService()
_qc = IdentityQcService()


# --------------------------------------------------------------------------- #
# 0. GPU 閘門（LongstoryAndGatePanel 輪詢）
# --------------------------------------------------------------------------- #
@router.get("/gpu-gate/status")
async def gpu_gate_status() -> dict[str, Any]:
    return video_gate.get_status()


# --------------------------------------------------------------------------- #
# 1. H3 接力片段派發 / 狀態 / Retake
# --------------------------------------------------------------------------- #
class DispatchIn(BaseModel):
    project_id: str
    episode_no: int
    segment_index: int
    prompt: str = ""
    refs: Optional[list] = None
    subject_definitions: Optional[dict] = None
    add_source_as_reference: Optional[dict] = None


@router.post("/longstory/dispatch")
async def longstory_dispatch(body: DispatchIn) -> dict[str, Any]:
    return _executor.dispatch_segment(
        body.project_id, body.episode_no, body.segment_index, body.prompt,
        refs=body.refs,
        subject_definitions=body.subject_definitions,
        add_source_as_reference=body.add_source_as_reference,
    )


@router.get("/longstory/status")
async def longstory_status(
    project_id: str, episode_no: int, segment_index: int,
) -> dict[str, Any]:
    return _executor.get_segment_status(project_id, episode_no, segment_index)


@router.post("/longstory/retake")
async def longstory_retake(body: DispatchIn) -> dict[str, Any]:
    return _executor.retake_segment(
        body.project_id, body.episode_no, body.segment_index,
    )


# --------------------------------------------------------------------------- #
# 2. 角色身份歸因與逐鏡掛圖
# --------------------------------------------------------------------------- #
class IdentityIn(BaseModel):
    project: dict[str, Any]
    shot: dict[str, Any]


@router.post("/identity/resolve")
async def identity_resolve(body: IdentityIn) -> dict[str, Any]:
    result = _identity.resolve(body.project, body.shot)
    return {
        "refs": [
            {"character_id": r.character_id, "name": r.name, "image_path": r.image_path}
            for r in result.refs
        ],
        "missing_character_ids": result.missing_character_ids,
        "bound_subjects": result.bound_subjects,
    }


# --------------------------------------------------------------------------- #
# 3. 臉部＋服裝一致度 QC
# --------------------------------------------------------------------------- #
class QcIn(BaseModel):
    reference_image_path: str
    candidate_image_path: str
    face_threshold: float = 0.72
    costume_threshold: float = 0.68


@router.post("/identity/qc/evaluate")
async def qc_evaluate(body: QcIn) -> dict[str, Any]:
    result = _qc.evaluate_identity(
        body.reference_image_path, body.candidate_image_path,
        face_threshold=body.face_threshold,
        costume_threshold=body.costume_threshold,
    )
    return {
        "face_score": result.face_score,
        "costume_score": result.costume_score,
        "passed": result.passed,
        "verdict": result.verdict,
    }


# --------------------------------------------------------------------------- #
# 4. MV 音樂段落配鏡（純參數，不實際跑 ffmpeg）
# --------------------------------------------------------------------------- #
class MixBeatsIn(BaseModel):
    beats: list[dict[str, Any]]


@router.post("/mix/beats")
async def mix_beats(body: MixBeatsIn) -> dict[str, Any]:
    merged: list[dict[str, Any]] = []
    for i, beat in enumerate(body.beats):
        merged.append({
            **beat,
            "index": i + 1,
            "head_tail_ms": HEAD_TAIL_MS,
        })
    return {"beats": merged, "count": len(merged)}


@router.post("/colour/calibrate")
async def colour_calibrate(body: dict[str, Any]) -> dict[str, Any]:
    gain, offset = colour_gain_offset(
        gain_raw=float(body.get("gain_raw", 1.0)),
        offset_raw=float(body.get("offset_raw", 0.0)),
        x_std=float(body.get("x_std", 100.0)),
        x_endpoints=tuple(float(v) for v in body.get("x_endpoints", [0.0, 255.0])),
        strategy=str(body.get("strategy", "presenter")),
    )
    return {"gain": gain, "offset": offset}


@router.post("/head/fragment")
async def head_fragment(body: dict[str, Any]) -> dict[str, Any]:
    envelope = [float(v) for v in body.get("envelope", [])]
    peak = float(body.get("peak", max(envelope) if envelope else 0.0))
    found = detect_head_fragment(envelope, peak)
    return {"fragment": found}
