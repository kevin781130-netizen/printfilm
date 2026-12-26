"""Step 3 批量生成計畫：驗證 Step 1/2 確認閘門後，把核准的計畫原子落盤（純 stdlib，**絕不啟動任何生成／GPU**）。

目錄：``<root>/<project_id>/<batch_job_id>/plan.json``（clean feed 時另有 ``cutpilot_handoff.json``）。
``batch_job_id`` 由伺服器產生；輸出不含任何本機路徑。計畫狀態固定 ``queued_awaiting_gpu_approval``。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

STATUS = "queued_awaiting_gpu_approval"
PLAN_NAME = "plan.json"
HANDOFF_NAME = "cutpilot_handoff.json"
MAX_SHOTS = 200
_SHOT_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PROJECT_RE = re.compile(r"^[0-9]{1,18}$")


class BatchPlanError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _is_true(v: Any) -> bool:
    return v is True


def validate_gates(step1: Any, step2: Any, shots: Any, *, latest_blocking_job_id: str | None) -> list[dict[str, Any]]:
    """回傳正規化後的鏡頭清單；任何閘門未過一律拋 :class:`BatchPlanError`（fail-closed）。"""
    if not isinstance(step1, dict) or not all(_is_true(step1.get(k)) for k in ("script_confirmed", "storyboard_confirmed", "turnaround_locked")):
        raise BatchPlanError("STEP1_NOT_CONFIRMED", "script, storyboard and turnaround lock must all be confirmed")
    if not isinstance(step2, dict) or step2.get("mode") not in ("approved", "skipped"):
        raise BatchPlanError("STEP2_NOT_CONFIRMED", "blocking step must be approved or explicitly skipped")
    if not isinstance(shots, list) or not 1 <= len(shots) <= MAX_SHOTS:
        raise BatchPlanError("SHOTS_INVALID", f"shots must be a list of 1..{MAX_SHOTS}")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for s in shots:
        if not isinstance(s, dict):
            raise BatchPlanError("SHOTS_INVALID", "each shot must be an object")
        sid, dur, dec = s.get("shot_id"), s.get("duration_sec"), s.get("blocking")
        if type(sid) is not str or not _SHOT_ID.match(sid) or sid in seen:
            raise BatchPlanError("SHOTS_INVALID", "shot_id must be a unique [A-Za-z0-9_-]{1,64}")
        if type(dur) not in (int, float) or not 0 < dur <= 15:
            raise BatchPlanError("SHOTS_INVALID", "duration_sec must be in (0, 15]")
        if dec not in ("use", "skip"):
            raise BatchPlanError("SHOTS_INVALID", "blocking must be 'use' or 'skip'")
        seen.add(sid)
        out.append({"shot_id": sid, "duration_sec": float(dur), "blocking": dec})
    uses = any(s["blocking"] == "use" for s in out)
    if step2["mode"] == "approved":
        jid = step2.get("blocking_job_id")
        if type(jid) is not str or latest_blocking_job_id is None or jid != latest_blocking_job_id:
            raise BatchPlanError("BLOCKING_JOB_MISMATCH", "approved blocking job must be the project's latest preview")
    elif uses:
        raise BatchPlanError("STEP2_NOT_CONFIRMED", "shots use blocking but blocking step was skipped")
    return out


class BatchPlanService:
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)

    def project_root(self, project_id: Any) -> Path:
        if type(project_id) is not int or project_id <= 0 or not _PROJECT_RE.match(str(project_id)):
            raise BatchPlanError("PROJECT_ID_INVALID", "project id must be a positive int")
        return self._root / str(project_id)

    def create(
        self, project_id: Any, *, step1: Any, step2: Any, shots: Any, burn_subtitles: Any,
        model_selection: dict[str, Any], latest_blocking_job_id: str | None,
    ) -> dict[str, Any]:
        if type(burn_subtitles) is not bool:
            raise BatchPlanError("BURN_SUBTITLES_INVALID", "burn_subtitles must be a bool")
        proj = self.project_root(project_id)
        norm = validate_gates(step1, step2, shots, latest_blocking_job_id=latest_blocking_job_id)
        batch_id = uuid.uuid4().hex
        plan: dict[str, Any] = {
            "batch_job_id": batch_id,
            "project_id": project_id,
            "status": STATUS,
            "gpu_started": False,
            "created_at": int(time.time()),
            "burn_subtitles": burn_subtitles,
            "subtitle_mode": "burned" if burn_subtitles else "clean_feed",
            "gates": {"step1": "confirmed", "step2": step2["mode"]},
            "model_selection": model_selection,
            "shots": [
                {**s, "video_file": f"{s['shot_id']}.mp4",
                 **({} if burn_subtitles else {"cues_file": f"{s['shot_id']}.cues.json"})}
                for s in norm
            ],
            "total_duration_sec": round(sum(s["duration_sec"] for s in norm), 3),
        }
        if not burn_subtitles:
            plan["cutpilot_handoff"] = HANDOFF_NAME
        proj.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=".batch-", dir=proj))
        try:
            self._write_json(tmp / PLAN_NAME, plan)
            if not burn_subtitles:
                self._write_json(tmp / HANDOFF_NAME, self._handoff(plan))
            os.replace(tmp, proj / batch_id)  # 目錄原子落位；失敗即整包刪除
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        return plan

    @staticmethod
    def _handoff(plan: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema": "filmprint.cutpilot_handoff/v1",
            "batch_job_id": plan["batch_job_id"],
            "project_id": plan["project_id"],
            "clean_feed": True,
            "subtitles_burned": False,
            "note": "CutPilot 負責字卡；本層成片不含硬燒字幕，時間戳於各鏡 cues_file（生成後產出）。",
            "shots": [{"shot_id": s["shot_id"], "video_file": s["video_file"], "cues_file": s["cues_file"],
                       "duration_sec": s["duration_sec"]} for s in plan["shots"]],
        }

    @staticmethod
    def _write_json(path: Path, data: dict[str, Any]) -> None:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)


__all__ = ["BatchPlanService", "BatchPlanError", "STATUS", "validate_gates", "HANDOFF_NAME", "PLAN_NAME"]
