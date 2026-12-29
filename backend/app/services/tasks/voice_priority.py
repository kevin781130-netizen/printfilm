"""GPU priority rule (user rule 2026-12-29): voice first, then images/videos; never compete for the RTX 5090.

Applied by the scheduler when it claims from the image and video lanes:
  (a) a pending image/video task of a project waits while that project (kepu ``project_id`` or drama
      ``drama_project_id``) still has an unfinished voice task;
  (b) while a local TTS voice line holds the GPU (any non-terminal state past ``pending``), no image/video task
      of any project is claimed.
Voice tasks themselves run on the text lane, which is never gated.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import and_, exists, or_, select

GATED_QUEUES = ("image", "video")
TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")
# Voice tasks that gate their own project (local TTS line + existing kepu/drama audio tasks).
VOICE_TASK_TYPES = ("voice_line", "voice_synthesis", "shot_regen_audio", "project_regen_audio")
# Voice tasks that run on the local GPU and therefore block every project while held.
GPU_VOICE_TASK_TYPES = ("voice_line",)


def _table(model: Any) -> Any:
    return getattr(model, "__table__", model)


def voice_gate(model: Any) -> Any:
    """SQL condition for an image/video candidate row of ``model`` (TaskRun or its Table): True when claimable."""
    outer = _table(model).c
    v = _table(model).alias("voice_gate_v")
    unfinished = v.c.status.not_in(TERMINAL_STATUSES)
    blocking = select(v.c.id).where(
        v.c.task_type.in_(VOICE_TASK_TYPES),
        unfinished,
        or_(
            and_(v.c.task_type.in_(GPU_VOICE_TASK_TYPES), v.c.status != "pending"),
            and_(outer.project_id.is_not(None), v.c.project_id == outer.project_id),
            and_(outer.drama_project_id.is_not(None), v.c.drama_project_id == outer.drama_project_id),
        ),
    )
    return ~exists(blocking)
