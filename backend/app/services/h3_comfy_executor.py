"""H3 ComfyUI 提交執行器：單卡互斥接力片段提交與段狀態追蹤。"""
from __future__ import annotations

import copy
import json
import os
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from app.services.longstory_pipeline import (
    MAX_REF_IMAGES, build_ref_slots, require_previous_context,
)
from app.services.video_gate import video_gate

DEFAULT_TEMPLATE = {
    "1": {"class_type": "LoadImage", "inputs": {"image": ""}},
    "153": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"}},
    "154": {"class_type": "MiniMaxH3AudioConditioningT8", "inputs": {}},
    "201": {
        "class_type": "MiniMaxH3MotionContext",
        "inputs": {"vae": ["153", 0], "latent": ["154", 1], "context_length": "22", "audio_context_length": 24},
    },
    "202": {
        "class_type": "MiniMaxH3MotionContextTrim",
        "inputs": {"images": ["1", 0], "audio": ["151", 0], "fps": 24, "match_tail": True},
    },
    "203": {
        "class_type": "MiniMaxH3MotionContextSaveLatent",
        "inputs": {"latent": ["125", 0], "clip_index": 0,
                   "filename_prefix": "h3_context/longstory/{project_id}/clip"},
    },
    "910": {"class_type": "SaveAudio", "inputs": {"audio": ["121", 0],
                   "filename_prefix": "h3_context/longstory/{project_id}/audio_{index:03d}"}},
}

PENDING, DISPATCHED, DONE, FAILED = "pending", "dispatched", "done", "failed"


@dataclass
class SegmentRecord:
    project_id: str
    episode_no: int
    segment_index: int
    status: str = PENDING
    prompt_id: Optional[str] = None
    mode: Optional[str] = None
    error: Optional[str] = None


class H3ComfyExecutor:
    """單卡互斥 ComfyUI H3 提交執行器。"""

    def __init__(self, gate=video_gate, base_url: str = "http://127.0.0.1:8188",
                 template_path: Optional[str] = None) -> None:
        self.gate = gate
        self.base_url = base_url.rstrip("/")
        self.template = self._load_template(template_path)
        self._segments: Dict[tuple, SegmentRecord] = {}

    def _load_template(self, template_path: Optional[str]) -> Dict[str, Any]:
        if template_path and os.path.isfile(template_path):
            with open(template_path, "r", encoding="utf-8") as f:
                return json.load(f)
        return copy.deepcopy(DEFAULT_TEMPLATE)

    def _post(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + path, data=data,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def dispatch_segment(self, project_id: str, episode_no: int, segment_index: int,
                         prompt: str, refs: Optional[list] = None,
                         subject_definitions: Optional[dict] = None,
                         add_source_as_reference: Optional[dict] = None) -> Dict[str, Any]:
        """提交一段；N≥2 段前強制 require_previous_context（斷鏈 fail-closed）。"""
        key = (project_id, episode_no, segment_index)
        rec = SegmentRecord(project_id=project_id, episode_no=episode_no,
                            segment_index=segment_index)

        workflow = copy.deepcopy(self.template)
        refs = refs or []
        if refs:
            build_ref_slots(refs)
        if subject_definitions:
            workflow["subject_definitions"] = subject_definitions
        if add_source_as_reference is not None:
            workflow["add_source_as_reference"] = {
                "drama": bool(add_source_as_reference.get("drama", False)),
                "action": bool(add_source_as_reference.get("action", True)),
            }

        try:
            if segment_index >= 2:
                require_previous_context(
                    {"id": project_id, "segments": []}, segment_index,
                    output_dir=".", previous=None,
                )
            with self.gate.slot(task=f"h3:{project_id}:e{episode_no}:s{segment_index}"):
                result = self._post(
                    "/prompt",
                    {"prompt": workflow,
                     "client_id": f"h3-{project_id}-{episode_no}-{segment_index}"},
                )
        except Exception as exc:  # noqa: BLE001
            rec.status = FAILED
            rec.error = str(exc)
            self._segments[key] = rec
            raise

        prompt_id = str(result.get("prompt_id", ""))
        rec.status = DISPATCHED
        rec.prompt_id = prompt_id
        self._segments[key] = rec
        return {"prompt_id": prompt_id, "status": DISPATCHED}

    def get_segment_status(self, project_id: str, episode_no: int,
                           segment_index: int) -> Dict[str, Any]:
        key = (project_id, episode_no, segment_index)
        rec = self._segments.get(key)
        if rec is None:
            return {"status": "unknown", "prompt_id": None}
        out = {"status": rec.status, "prompt_id": rec.prompt_id, "error": rec.error}
        if rec.prompt_id:
            try:
                out["history"] = self._post("/history/" + rec.prompt_id, {})
            except Exception:  # noqa: BLE001
                pass
        return out

    def retake_segment(self, project_id: str, episode_no: int,
                       segment_index: int) -> Dict[str, Any]:
        key = (project_id, episode_no, segment_index)
        rec = self._segments.get(key)
        if rec is None:
            raise KeyError(f"segment not found: {key}")
        rec.status = PENDING
        rec.prompt_id = None
        rec.error = None
        return {"prompt_id": None, "status": PENDING}
