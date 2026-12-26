"""UNI-06 Model Context Protocol (MCP) Server for PrintFilm Universal Director.

Exposes PrintFilm's existing model discovery, provider capability registry,
four-stage production pipeline, continuity QC, and single-GPU lease status over
JSON-RPC 2.0 MCP methods (`initialize`, `tools/list`, `tools/call`); KNIFE-08 adds
11 real static resources plus `projects/{id}/snapshot` and `runs/{id}/snapshot`
templates (see ``mcp_resources``), while `prompts/list` remains a valid empty list.

Security invariants:
- Read-only by default (`allow_write=False`).
- Explicit write permission required for any mutating tool.
- Phase 1 Generate Scope: `allow_generate=False` fail-closes generation tools
  (`-32003`) even when `allow_write=True`; default `None` preserves legacy behavior.
- Project-scoped authorization enforced on every project operation.
- Shares the exact same services, strategy registry, and GPU lease authority as
  the internal Agent runtime (no second Agent authority or project store).
- Never executes untrusted code from model packs; unknown models fail closed
  with `ADAPTER_REQUIRED`.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.printfilm_studio import mcp_resources
from app.printfilm_studio import preview_board
from app.printfilm_studio.agent.executor import CanvasPort
from app.printfilm_studio.continuity_qc import (
    audit_project_continuity,
    evaluate_shot_qc,
    execute_targeted_retake,
)
from app.printfilm_studio.project_paths import PROJECT_FILE_REQUIRED_MESSAGE, ProjectPathError, ensure_project_dir_not_redirected, resolve_project_file
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    approve_first_frame,
    confirm_asset,
    create_storyboard_shot,
    first_frame_is_approved,
    prepare_video_generation,
    record_video_output,
    render_previs_3d,
    resume_production,
    upsert_asset,
)
from app.services import storage
from app.services.gpu_lease import get_gpu_lease_manager
from app.services.media_models import (
    MediaAdapterRequiredError,
    get_strategy,
    resolve_architecture_adapter,
    strategies,
)
from app.services.model_settings import get_routing_snapshot
from app.services.provider_adapters import provider_adapters


_SAFE_MEDIA_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

# 統一風險分類；ADMIN 保留給未來管理工具，目前 18 工具均不授予 Admin 能力。
RISK_READ_ONLY = "READ_ONLY"
RISK_EDIT = "EDIT"
RISK_GENERATE = "GENERATE"
RISK_DESTRUCTIVE = "DESTRUCTIVE"
RISK_ADMIN = "ADMIN"
RISK_LEVELS = frozenset({RISK_READ_ONLY, RISK_EDIT, RISK_GENERATE, RISK_DESTRUCTIVE, RISK_ADMIN})

# initialize 回傳的伺服器守則（<6KB）：FILMPRINT AI FILM DIRECTOR 內核原則。
SERVER_INSTRUCTIONS = """FILMPRINT AI FILM DIRECTOR & PRODUCTION ORCHESTRATOR — 核心守則（MUST FOLLOW）

本伺服器是 FILMPRINT 的正式生產管線，所有事實以工具回傳為準。

1. 不虛構：不得捏造模型、參數、狀態或未驗證的功能。模型以 discover_models 為準；未知模型回 ADAPTER_REQUIRED 時停工並回報，不得猜測替代。
2. 必走 Preflight：dispatch／record 前先呼叫 production_prepare_video，保存 previs_sha256 與 storyboard_revision 並原樣回傳；版本過期立即重新 Preflight，不得強送。若 binding.first_frame_required=true，另須原樣帶回 binding.expected_first_frame_sha256（首幀須由用戶核准，Bot 不得代核准）。
3. 唯一權威：任務狀態看 TaskRun／Scheduler，GPU 佔用看 GPU Lease。畫布與對話記憶不是權威，不得自行宣稱完成。
4. 提交 ≠ 成功：dispatch／retry 回傳僅代表受理；必須以 production_get_task_status 與最終 QC 確認後才可回報完成。
5. 檔案存在 ≠ 合格：品質以 evaluate_shot_qc／audit_continuity 正式判定為準；NOT_RUN 絕不等於 PASS。
6. 不無限重試：先讀 failure category 與 retryable；不可重試即停止回報。retry 是新任務且可能計費，必須有明確失敗證據。
7. 不覆蓋原素材：保留原始 asset／shot／歷史輸出，修正用新版本或 targeted retake，禁止刪除或覆寫。
8. 不擅自付費：生成類工具（dispatch、retry、render_previs、targeted_retake）會產生費用與 GPU 佔用，未獲授權不得呼叫；-32003 權限錯誤不得繞過。

流程：四階段 Asset → Storyboard → Previs → Video 逐步推進，每步核對專案範圍與版本鎖；回報如實引用狀態碼與 QC 結果，不得美化失敗。"""


def _public_first_frame_card(first_frame: dict[str, Any]) -> dict[str, Any]:
    """核准卡／binding 用的首幀公開視圖：不含伺服器路徑與 approver 內部資訊。"""
    keys = ("sha256", "media_url", "width", "height", "approval_state", "stale", "stale_reason", "generated_at")
    return {k: first_frame.get(k) for k in keys}


def first_frame_binding_status(shot: dict[str, Any]) -> dict[str, Any]:
    """production_prepare_video 的 binding／blockers（條件性：首幀存在才要求 expected_first_frame_sha256）。

    與 S3 派發閘門同序：stale → 未核准；無首幀＝舊行為（first_frame_required=False）。
    """
    previs = shot.get("previs") if isinstance(shot.get("previs"), dict) else {}
    ff = shot.get("first_frame")
    out: dict[str, Any] = {
        "expected_previs_sha256": previs.get("sha256"),
        "expected_storyboard_revision": shot.get("revision"),
        "expected_first_frame_sha256": None,
        "first_frame_required": False,
        "first_frame_ready": True,
        "blockers": [],
        "note": (
            "binding_required_for_dispatch (static) lists the unconditional fields; "
            "expected_first_frame_sha256 is required only when first_frame_required is true."
        ),
    }
    if ff is None:
        return out
    out["first_frame_required"] = True
    out["first_frame_ready"] = False
    if not isinstance(ff, dict) or ff.get("stale"):
        out["blockers"].append("STALE_FIRST_FRAME")
        return out
    out["expected_first_frame_sha256"] = ff.get("sha256")
    out["first_frame"] = _public_first_frame_card(ff)
    if not first_frame_is_approved(shot):
        out["blockers"].append("FIRST_FRAME_NOT_APPROVED")
        return out
    out["first_frame_ready"] = True
    return out


class McpPermissionError(PermissionError):
    """Raised when an MCP client lacks write permission or project scope."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class McpAuthContext:
    """Shared authorization context for external MCP clients and internal agents."""

    principal_id: str
    allowed_project_ids: frozenset[int]
    allow_write: bool = False  # Read-only by default
    # Phase 1 Generate Scope：None＝向後相容（僅受 allow_write 約束）；
    # 顯式 False 時生成類工具一律拒絕（-32003），即使 allow_write=True。
    allow_generate: bool | None = None

    def require_project(self, project_id: int) -> None:
        if int(project_id) not in self.allowed_project_ids:
            raise McpPermissionError(
                "MCP_PROJECT_FORBIDDEN",
                f"principal {self.principal_id!r} is not authorized for project {project_id}",
            )

    def require_write(self, tool_name: str) -> None:
        if not self.allow_write:
            raise McpPermissionError(
                "MCP_WRITE_FORBIDDEN",
                f"tool {tool_name!r} requires explicit write permission (server defaults to read-only)",
            )

    def require_generate(self, tool_name: str) -> None:
        """Phase 1 Generate Scope：allow_generate 顯式 False 時，生成類工具一律 fail-closed。"""
        if self.allow_generate is False:
            raise McpPermissionError(
                "MCP_GENERATE_FORBIDDEN",
                f"tool {tool_name!r} requires explicit generate permission (agent scope denies generation)",
            )


@dataclass(frozen=True)
class McpToolSpec:
    name: str
    description: str
    mutating: bool
    project_scoped: bool
    input_schema: dict[str, Any]
    risk_level: str = RISK_READ_ONLY


MCP_TOOLS: tuple[McpToolSpec, ...] = (
    McpToolSpec(
        name="discover_models",
        description="List configured logical models and capabilities (credential-free).",
        mutating=False,
        project_scoped=False,
        input_schema={"type": "object", "properties": {}},
    ),
    McpToolSpec(
        name="check_model_adapter",
        description="Check whether a trusted adapter supports an architecture/capability; unknown models report ADAPTER_REQUIRED.",
        mutating=False,
        project_scoped=False,
        input_schema={
            "type": "object",
            "required": ["architecture"],
            "properties": {
                "architecture": {"type": "string"},
                "capabilities": {"type": "array", "items": {"type": "string"}},
            },
        },
    ),
    McpToolSpec(
        name="get_provider_capabilities",
        description="Inspect trusted media strategy capabilities and registered provider adapters.",
        mutating=False,
        project_scoped=False,
        input_schema={
            "type": "object",
            "properties": {"model_id": {"type": "string"}},
        },
    ),
    McpToolSpec(
        name="get_gpu_lease_status",
        description="Inspect single-GPU owner lease and residency handoff state.",
        mutating=False,
        project_scoped=False,
        input_schema={"type": "object", "properties": {}},
    ),
    McpToolSpec(
        name="get_production_status",
        description="Read four-stage production workflow status for a project.",
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "integer"}},
        },
    ),
    McpToolSpec(
        name="audit_continuity",
        description="Audit character/scene continuity and stale asset drift for a project.",
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "integer"}},
        },
    ),
    McpToolSpec(
        name="evaluate_shot_qc",
        description="Run formal continuity + media probe QC for a shot (never marks NOT_RUN as PASS).",
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "expected_kind": {"type": "string", "enum": ["video", "image"]},
            },
        },
    ),
    McpToolSpec(
        name="production_upsert_asset",
        description="Create or update a character/scene asset (requires explicit write permission).",
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "asset_id", "kind", "name", "media_url"],
            "properties": {
                "project_id": {"type": "integer"},
                "asset_id": {"type": "string"},
                "kind": {"type": "string", "enum": ["character", "scene"]},
                "name": {"type": "string"},
                "media_url": {"type": "string"},
                "prompt": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="production_confirm_asset",
        description="Confirm an asset so it can enter storyboard (requires explicit write permission).",
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "asset_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "asset_id": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="production_create_shot",
        description="Create a storyboard shot bound to confirmed assets (requires explicit write permission).",
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id", "order", "title", "prompt", "asset_ids"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "order": {"type": "integer"},
                "title": {"type": "string"},
                "prompt": {"type": "string"},
                "asset_ids": {"type": "array", "items": {"type": "string"}},
                "duration": {"type": "integer"},
            },
        },
    ),
    McpToolSpec(
        name="production_render_previs_3d",
        description="Render a persisted 3D previs artifact for a shot (requires explicit write permission).",
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "scene_spec": {"type": "object"},
            },
        },
    ),
    McpToolSpec(
        name="production_prepare_video",
        description=(
            "Stage 4 (read-only): build a capability-validated video generation plan for a shot from its "
            "saved previs and locked asset revisions. The returned previs_sha256 / storyboard_revision must be "
            "echoed back to production_record_video."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id", "model_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "model_id": {"type": "string"},
                "resolution": {"type": "string"},
                "aspect_ratio": {"type": "string"},
                "generate_audio": {"type": "boolean"},
            },
        },
    ),
    McpToolSpec(
        name="production_request_first_frame_approval",
        description=(
            "G3 (write, no generation): return the user-facing approval card data for the shot's current first frame "
            "(sha256 / media_url / size / approval_state). expected_first_frame_sha256 is required and must equal the "
            "current first frame sha256 (else STALE_FIRST_FRAME). This tool can NEVER approve: the user approves through "
            "the product UI/REST endpoint; decision='approved' is refused. decision='rejected' is allowed (safe direction)."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id", "expected_first_frame_sha256"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "expected_first_frame_sha256": {"type": "string"},
                "decision": {"type": "string", "enum": ["rejected"]},
            },
        },
    ),
    McpToolSpec(
        name="production_dispatch_video",
        description=(
            "Stage 4 (write): formally dispatch video generation for one shot through the same service as the REST "
            "endpoint. The operator must hold access to the project; billing is always attributed to the Project Owner "
            "(never the operator or an admin). Rejected for outdated previs SHA256 / storyboard revision or while the "
            "shot already has an active video task. Completion is auto-QC'd and written back to the canvas by the runtime."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id", "model_id", "expected_previs_sha256", "expected_storyboard_revision"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "model_id": {"type": "string"},
                "expected_previs_sha256": {"type": "string"},
                "expected_storyboard_revision": {"type": "integer"},
                "expected_first_frame_sha256": {"type": "string"},
                "resolution": {"type": "string"},
                "aspect_ratio": {"type": "string"},
                "generate_audio": {"type": "boolean"},
            },
        },
    ),
    McpToolSpec(
        name="production_cancel_video",
        description=(
            "Stage 4 (write): request cancellation of a shot's active video task through the shared lifecycle service. "
            "Idempotent. The shot becomes cancelled only after the upstream engine is confirmed terminated."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "task_id": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="production_retry_video",
        description=(
            "Stage 4 (write): retry a failed / qc_failed / cancelled shot video with a NEW task_id through the formal dispatch "
            "flow (same previs/revision validation, Project Owner billing). Refused while the upstream is not confirmed terminated."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id", "model_id", "expected_previs_sha256", "expected_storyboard_revision"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "model_id": {"type": "string"},
                "expected_previs_sha256": {"type": "string"},
                "expected_storyboard_revision": {"type": "integer"},
                "expected_first_frame_sha256": {"type": "string"},
                "retry_of": {"type": "string"},
                "client_request_id": {"type": "string"},
                "resolution": {"type": "string"},
                "aspect_ratio": {"type": "string"},
                "generate_audio": {"type": "boolean"},
            },
        },
    ),
    McpToolSpec(
        name="production_get_task_status",
        description=(
            "Stage 4 (read-only): task status, failure reason (category / retryable) and retry eligibility of a shot's "
            "current video task."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "task_id": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="production_record_video",
        description=(
            "Stage 4 (write): record a generated video for a shot after mandatory ffprobe/decode QC. "
            "media_file must be a plain file name inside the project media directory. Output generated from an "
            "outdated previs or storyboard revision is rejected (STALE_VIDEO_OUTPUT); QC failure rejects the file."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": [
                "project_id", "shot_id", "task_id", "model_id", "media_file",
                "expected_previs_sha256", "expected_storyboard_revision",
            ],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "task_id": {"type": "string"},
                "model_id": {"type": "string"},
                "media_file": {"type": "string"},
                "expected_previs_sha256": {"type": "string"},
                "expected_storyboard_revision": {"type": "integer"},
                "expected_first_frame_sha256": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="production_compose_video",
        description=(
            "Stage 4 (write): concatenate ordered video segments of the current project into one final MP4 "
            "(frame-clock concat, one continuous AAC encode, writes <output>.timeline.json). segments and output are "
            "paths inside the project media directory (relative path, absolute path inside it, or /static/generated/p{id}/ URL); "
            "parent-directory jumps, symlinks/junctions, missing segments, fewer than 2 segments, existing output and "
            "mismatching width/height/fps/audio are rejected (fail-closed). seam_ms (1-120, default 3) is the click-repair "
            "window; the 120ms context cross-fade only applies when model overlap audio exists, which this tool does not supply. "
            "Returns output path, timeline path and an ffprobe verification summary. Requires numpy and system ffmpeg/ffprobe."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "segments", "output"],
            "properties": {
                "project_id": {"type": "integer"},
                "segments": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 64},
                "output": {"type": "string"},
                "seam_ms": {"type": "integer", "minimum": 1, "maximum": 120},
            },
        },
    ),
    McpToolSpec(
        name="production_targeted_retake",
        description="Execute a bounded targeted retake for one shot while preserving prior outputs.",
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "shot_id", "reason"],
            "properties": {
                "project_id": {"type": "integer"},
                "shot_id": {"type": "string"},
                "reason": {"type": "string"},
            },
        },
    ),
    # COMMERCIAL-SPRINT-1：KNIFE-13 Project Memory / KNIFE-12 Timeline / KNIFE-14 Assembly 掛載。
    # 全部 project_scoped（Agent 端點再以 token allowed_project_ids 交集驗證）；write 工具經 mutating 閘門。
    McpToolSpec(
        name="memory_get_context",
        description=(
            "Read-only Project Memory summary for a project: character bible, episode recaps, "
            "relationship locks, flattened open threads and invariants. Optional up_to_episode_no "
            "limits recaps to episodes <= that number; character_keys filters bible entries and "
            "relationship locks touching those characters."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "up_to_episode_no": {"type": "integer"},
                "character_keys": {"type": "array", "items": {"type": "string"}},
            },
        },
    ),
    McpToolSpec(
        name="memory_upsert_character_bible",
        description=(
            "Create or update one character bible entry (write scope). Without expected_version the "
            "entry is created (display_name required; fails if it already exists). With "
            "expected_version the entry at that revision is partially updated and its version "
            "increments; stale revisions fail with a version-conflict error - reload via "
            "memory_get_context first. drama_asset_id optionally links a same-project character asset."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "character_key"],
            "properties": {
                "project_id": {"type": "integer"},
                "character_key": {"type": "string"},
                "display_name": {"type": "string"},
                "appearance_anchors": {"type": "object"},
                "personality_traits": {"type": "array", "items": {"type": "string"}},
                "default_costume": {"type": "string"},
                "invariants": {"type": "array", "items": {"type": "string"}},
                "notes": {"type": "string"},
                "drama_asset_id": {"type": ["integer", "null"]},
                "expected_version": {"type": "integer"},
                "change_note": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="memory_upsert_episode_recap",
        description=(
            "Create or update the structured recap for one episode number (write scope). Without "
            "expected_version the recap is created (summary required; fails if it exists). With "
            "expected_version it is partially updated and its version increments; stale revisions "
            "fail with a version-conflict error."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "episode_no"],
            "properties": {
                "project_id": {"type": "integer"},
                "episode_no": {"type": "integer"},
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "key_events": {"type": "array", "items": {"type": "string"}},
                "open_threads": {"type": "array", "items": {"type": "string"}},
                "story_state": {"type": "object"},
                "drama_episode_id": {"type": ["integer", "null"]},
                "expected_version": {"type": "integer"},
            },
        },
    ),
    McpToolSpec(
        name="memory_upsert_relationship_lock",
        description=(
            "Create or update the pairwise relationship lock for two character keys (write scope; "
            "pair order does not matter). Without expected_version it is created (relation_status "
            "required). With expected_version it is partially updated; address_rules keys must be "
            "one of the pair."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "character_a_key", "character_b_key"],
            "properties": {
                "project_id": {"type": "integer"},
                "character_a_key": {"type": "string"},
                "character_b_key": {"type": "string"},
                "relation_status": {"type": "string"},
                "address_rules": {"type": "object"},
                "evolution_note": {"type": "string"},
                "expected_version": {"type": "integer"},
            },
        },
    ),
    McpToolSpec(
        name="timeline_create_cut",
        description=(
            "Create a named non-destructive timeline cut (e.g. rough_cut, directors_cut; write scope). "
            "The name is an immutable lowercase slug unique per project; the new cut starts at version 1."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "name"],
            "properties": {
                "project_id": {"type": "integer"},
                "name": {"type": "string"},
                "title": {"type": "string"},
                "description": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="timeline_add_clip",
        description=(
            "Add one non-destructive clip reference to a named cut (write scope). expected_version must "
            "equal the cut's current version; the cut version increments and the new cut_version is "
            "returned. source_out_ms must exceed source_in_ms; enabled clips on the same track must not "
            "overlap in timeline time. At least one of media_ref/shot_ref/clip_ref is required."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "cut_name", "expected_version", "track_kind",
                         "source_in_ms", "source_out_ms", "timeline_start_ms"],
            "properties": {
                "project_id": {"type": "integer"},
                "cut_name": {"type": "string"},
                "expected_version": {"type": "integer"},
                "track_kind": {"type": "string", "enum": ["video", "audio", "music", "subtitle"]},
                "track_index": {"type": "integer"},
                "media_ref": {"type": "string"},
                "shot_ref": {"type": "string"},
                "clip_ref": {"type": "string"},
                "source_version": {"type": "string"},
                "source_in_ms": {"type": "integer"},
                "source_out_ms": {"type": "integer"},
                "timeline_start_ms": {"type": "integer"},
                "transition": {"type": "string"},
                "transition_duration_ms": {"type": "integer"},
                "label": {"type": "string"},
                "enabled": {"type": "boolean"},
                "properties": {"type": "object"},
            },
        },
    ),
    McpToolSpec(
        name="timeline_pin_cut",
        description=(
            "Freeze a named cut at expected_version into an immutable TimelinePin export snapshot "
            "(write scope; pinning does not bump the cut version). Returns pin_id and the manifest "
            "SHA256 digest for use with assembly_build_plan."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "cut_name", "expected_version"],
            "properties": {
                "project_id": {"type": "integer"},
                "cut_name": {"type": "string"},
                "expected_version": {"type": "integer"},
                "label": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="assembly_build_plan",
        description=(
            "Verify a TimelinePin digest (fail-closed on tampering) and build the deterministic "
            "AssemblyPlan for export: enabled segments only, source media list, in/out points, "
            "transitions, audio/subtitle tracks, and the plan SHA256 digest. Read scope; does not "
            "render - domain tags the plan for studio/drama/project delegation."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "pin_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "pin_id": {"type": "integer"},
                "domain": {"type": "string", "enum": ["studio", "drama", "project"]},
            },
        },
    ),
    # W296 4-STEP INTERACTIVE CLOSURE：Drama 劇本讀寫與角色三視圖 MCP 工具。
    McpToolSpec(
        name="drama_get_script",
        description=(
            "讀取專案既有 Drama 劇本 5 欄位（name / source / summary / episode_content / image_style_id）。"
            "僅讀，不觸發生成；專案 scope 由 Agent token 交集驗證。"
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer"},
            },
        },
    ),
    McpToolSpec(
        name="drama_update_script",
        description=(
            "更新專案 Drama 劇本 5 欄位並寫回同一份 DramaProject／劇本資料（write scope）。"
            "省略或傳 null 的字段保持原值；嚴格套用專案集合綁定與 agent_audit_log。"
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "name": {"type": "string"},
                "source": {"type": "string"},
                "summary": {"type": "object"},
                "episode_content": {},
                "image_style_id": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="drama_request_character_turnaround",
        description=(
            "觸發角色三視圖身份生成請求（generate scope）。接收 project_id、asset_id（或角色名）、"
            "style_prompt、views（預設 front/side/back），驗證 DramaAsset 屬於該專案並建立／回傳"
            "標準化三視圖身份生成請求與狀態；誠實標示 status=\"queued\"，不假裝實機 GPU 已產圖。"
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "asset_id": {"type": ["integer", "null"]},
                "character_name": {"type": "string"},
                "style_prompt": {"type": "string"},
                "views": {"type": "array", "items": {"type": "string"}},
            },
        },
    ),
    McpToolSpec(
        name="longstory_dispatch",
        description="長篇接力：將單段提交至 ComfyUI H3（單卡閘門互斥），回傳 prompt_id。",
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "episode_no", "segment_index"],
            "properties": {
                "project_id": {"type": "integer"},
                "episode_no": {"type": "integer"},
                "segment_index": {"type": "integer"},
                "prompt": {"type": "string"},
                "refs": {"type": "array"},
                "subject_definitions": {"type": "object"},
                "add_source_as_reference": {"type": "object"},
            },
        },
    ),
    McpToolSpec(
        name="longstory_status",
        description="長篇接力：查詢單段提交狀態與 ComfyUI history。",
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "episode_no", "segment_index"],
            "properties": {
                "project_id": {"type": "integer"},
                "episode_no": {"type": "integer"},
                "segment_index": {"type": "integer"},
            },
        },
    ),
    McpToolSpec(
        name="longstory_retake",
        description="長篇接力：將指定段重設為待派發，準備重抽。",
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "episode_no", "segment_index"],
            "properties": {
                "project_id": {"type": "integer"},
                "episode_no": {"type": "integer"},
                "segment_index": {"type": "integer"},
            },
        },
    ),
    McpToolSpec(
        name="shot_resolve_identity",
        description="逐鏡主體歸因：依鏡頭文案與角色庫，回傳該鏡該掛載的已鎖定定妝圖與缺圖清單。",
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project", "shot"],
            "properties": {
                "project": {"type": "object"},
                "shot": {"type": "object"},
            },
        },
    ),
    McpToolSpec(
        name="evaluate_identity_qc",
        description="臉部＋服裝一致度品質控制：回傳 face_score、costume_score 與 PASS／RETRY／BLOCK 燈號。",
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["reference_image_path", "candidate_image_path"],
            "properties": {
                "reference_image_path": {"type": "string"},
                "candidate_image_path": {"type": "string"},
                "face_threshold": {"type": "number"},
                "costume_threshold": {"type": "number"},
            },
        },
    ),
    McpToolSpec(
        name="assembly_render",
        description="開放既有 render_assembly_plan_with_ffmpeg：依 TimeLine Pin 建立並渲染組裝方案。",
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["plan", "output_path"],
            "properties": {
                "plan": {"type": "object"},
                "output_path": {"type": "string"},
                "kwargs": {"type": "object"},
            },
        },
    ),
    McpToolSpec(
        name="longstory_plan",
        description=(
            "Plan a longstory project: generate a structured plan outline with "
            "episode breakdown, character arcs, and key plot points for a given "
            "project scope. Read-only planning tool."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "style": {"type": "string", "enum": ["dramatic", "comedy", "slice_of_life"]},
                "tone": {"type": "string"},
                "episode_count": {"type": "integer"},
            },
        },
    ),
    McpToolSpec(
        name="longstory_upload_ref",
        description=(
            "Upload a reference asset (image, audio, or video) for longstory "
            "production. The reference must be a plain filename inside the project "
            "media directory. Requires write permission."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "media_file"],
            "properties": {
                "project_id": {"type": "integer"},
                "media_file": {"type": "string"},
                "ref_type": {"type": "string", "enum": ["image", "audio", "video"]},
                "caption": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="longstory_generate",
        description=(
            "Generate longstory content (text summary, character dialogue, or "
            "scene description) for a given project. This is a generation tool "
            "that requires explicit generate scope."
        ),
        # PORT-S3：屬 generate 生命週期工具（require generate scope），與其他 GENERATE_TOOLS
        # 一致標為非唯讀（readOnlyHint=False / writePermitted 隨 generate 閘門）。
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "content_type": {"type": "string", "enum": ["summary", "dialogue", "scene"]},
                "prompt": {"type": "string"},
                "style_guidance": {"type": "string"},
            },
        },
    ),
    McpToolSpec(
        name="longstory_read_context",
        description=(
            "Read the current longstory context for a project: character bible "
            "summary, existing plot points, and story state up to the current episode. "
            "Read-only context retrieval."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "episode_no": {"type": "integer"},
                "context_keys": {"type": "array", "items": {"type": "string"}},
            },
        },
    ),
    # FP-INT-01：圖片預覽 HTML 看板匯出（供 DS Bot Canvas 視窗審核）。
    # 注意（FP180-A7-FIX1）：preprod_plan／preprod_commit MCP 註冊已撤回——
    # 宿主 _project_data 未實作該兩動作，對外可見卻永遠 UNKNOWN_PROJECT_DATA_ACTION，
    # 且註冊使 MCP_TOOLS 42→44 打壞两支既有計數測試。REST 兩階段端點保留。
    #  deferred MCP 設計（含 confirm 嚴格 True 規格）見
    #  <AI_ROOT>/tmp\FP180_A7_MCP_DEFERRED.md；宿主補實作＋三支計數測試同步後一併重進。
    McpToolSpec(
        name="export_preview_board",
        description=(
            "Export a standalone HTML preview board (preview_board.html) listing real, "
            "existing image media of the project (assets + shot previs/video). "
            "Reports missing/non-image references honestly; no generation, no doc change."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "integer"}},
        },
    ),
    # FP180-S2（MCP_DEFERRED §2.1/§2.2；Chief 核准 2026-12-23，lease f19-l9y4z70t）：
    # preprod_plan／preprod_commit 重進——宿主 _project_data 已實作（app/api/agent/mcp.py）
    # ＋三支計數測試同步；REST 兩階段語意同源（plan 不寫庫、commit 冪等寫入）。
    McpToolSpec(
        name="preprod_plan",
        description=(
            "Stage one (read-only): generate a structured preproduction plan from a one-line idea. "
            "Same service as REST /preprod/plan (injectable LLM routing); the preview NEVER writes to "
            "DB; returns the plan or a gap report (gap_sec) — no silent truncation. Host-side "
            "per-project rate limiting applies (a real LLM call runs per request)."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "idea", "format"],
            "properties": {
                "project_id": {"type": "integer"},
                "idea": {"type": "string", "minLength": 1, "maxLength": 4000},
                "format": {
                    "type": "string",
                    "enum": ["short_drama", "manga_drama", "animation", "mv", "vertical_ad"],
                },
                "target_total_sec": {
                    "type": "integer", "minimum": 181, "maximum": 86400, "default": 181,
                },
            },
        },
    ),
    McpToolSpec(
        name="preprod_commit",
        description=(
            "Stage two (write): persist a previously generated plan into the project "
            "(preproduction plan + storyboard + characters, via the same write_plan_to_project as REST). "
            "Idempotent: a second commit reports PREPROD_PLAN_ALREADY_EXISTS; concurrent write conflicts "
            "roll back (PREPROD_CONFLICT). Requires confirm=True — strict boolean True only "
            "(False/'true'/1/None are all rejected). This tool commits data; it never approves content."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "plan", "confirm"],
            "properties": {
                "project_id": {"type": "integer"},
                "plan": {"type": "object"},
                "episode_name": {"type": "string", "maxLength": 128},
                "confirm": {"type": "boolean", "const": True},
            },
        },
    ),
    # ---- FP-2（W2473／S2）：唯讀 MCP 工具（三視圖／時間軸／預算／MV 音訊節拍）----
    McpToolSpec(
        name="drama_get_turnaround_status",
        description=(
            "Read-only: character turnaround (front/side/back) status for a generation task — "
            "reports generation status and per-view image references. Never claims completion "
            "without images; an unknown task id stays pending. FP-2 S2 category 1."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "task_id"],
            "properties": {
                "project_id": {"type": "integer"},
                "task_id": {"type": "string", "maxLength": 128},
            },
        },
    ),
    McpToolSpec(
        name="timeline_get_cut",
        description=(
            "Read-only: one named timeline cut with its clips — per-clip durations, transitions, "
            "track positions and source ranges (A6 timeline contract). FP-2 S2 category 2."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "cut_name"],
            "properties": {
                "project_id": {"type": "integer"},
                "cut_name": {"type": "string", "maxLength": 128},
            },
        },
    ),
    McpToolSpec(
        name="timeline_list_cuts",
        description=(
            "Read-only: list all named timeline cuts (id/name/version) for a project. "
            "An empty cut list is a valid result. FP-2 S2 category 2."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "integer"}},
        },
    ),
    McpToolSpec(
        name="get_phase_estimate",
        description=(
            "Read-only: estimated budget for a production phase (script/assets/videos/compose) "
            "in fen and yuan, per the current billing configuration. Never submits a task. "
            "FP-2 S2 category 3."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "phase"],
            "properties": {
                "project_id": {"type": "integer"},
                "phase": {"type": "string", "maxLength": 32},
            },
        },
    ),
    McpToolSpec(
        name="mv_audio_timeline_plan",
        description=(
            "Read-only: plan a DB-free audio-driven MV timeline layout from a structured script — "
            "per-scene narration durations, beats and transitions in milliseconds. "
            "FP-2 S2 category 4 (A11 contract surface)."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "scenes"],
            "properties": {
                "project_id": {"type": "integer"},
                "scenes": {"type": "array", "items": {"type": "object"}},
                "wpm_fallback": {"type": "number"},
                "scene_gap_ms": {"type": "integer", "minimum": 0},
            },
        },
    ),
    # ---- FP3-B：確認卡＋生成排程工具（註冊；handler 由 FP3-C 實作，未實作 action 回
    # UNKNOWN_PROJECT_DATA_ACTION，fail-closed）。MCP 端不可簽發／自我核准確認卡；核准只由人類完成。----
    McpToolSpec(
        name="confirm_card_request",
        description=(
            "Write: create a PENDING confirmation card bound to the project, the operation and the "
            "SHA-256 of the canonical payload. It never approves anything and never enqueues or "
            "generates; only a human can approve a card. Optional idempotency_key de-duplicates "
            "re-sends (a different payload under the same key is rejected). FP-3 slice B."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "operation", "payload"],
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "integer"},
                "operation": {"type": "string", "enum": ["generation_schedule"]},
                "payload": {"type": "object"},
                "expires_in_sec": {"type": "integer", "minimum": 1, "maximum": 3600},
                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128},
            },
        },
    ),
    McpToolSpec(
        name="confirm_card_status",
        description=(
            "Read-only: status of a confirmation card in this project (pending/approved/consumed/"
            "expired). A card of another project or an unknown id returns the same shape. FP-3 slice B."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "card_id"],
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "integer"},
                "card_id": {"type": "string", "minLength": 1, "maxLength": 64},
            },
        },
    ),
    McpToolSpec(
        name="generation_schedule_create",
        description=(
            "Write (generate scope required): enqueue a PENDING generation schedule after verifying a "
            "human-issued, one-time approval_token bound to the project and the schedule parameters. "
            "It only enqueues; it never dispatches generation, never calls a render backend and "
            "exposes no render option. Requires confirm=True (strict boolean True). FP-3 slice B."
        ),
        mutating=True,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "schedule", "approval_token", "confirm"],
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "integer"},
                "schedule": {"type": "object"},
                "approval_token": {"type": "string", "minLength": 1, "maxLength": 256},
                "confirm": {"type": "boolean", "const": True},
            },
        },
    ),
    McpToolSpec(
        name="generation_schedule_list",
        description=(
            "Read-only: list the generation schedules of a project, optionally filtered by status. "
            "FP-3 slice B."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id"],
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "integer"},
                "status": {"type": "string", "minLength": 1, "maxLength": 32},
            },
        },
    ),
    # ---- G6（FP）：MV／對嘴唯讀工具（純 CPU 契約；歌聲對嘴／VACE GATED NOT RUN）----
    McpToolSpec(
        name="mv_plan_shots",
        description=(
            "Read-only: plan MV shots from BPM beats and vocal/lyric segmentation "
            "(pure CPU: detect vocal segments, align lyrics, cut shots on the beat). "
            "Never generates audio/video, never touches GPU/ComfyUI; singing-lipsync "
            "and VACE remain GATED NOT RUN. FP G6."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "duration_sec", "bpm"],
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "integer"},
                "duration_sec": {"type": "number", "exclusiveMinimum": 0},
                "bpm": {"type": "number", "exclusiveMinimum": 0},
                "lyrics": {"type": "array", "items": {"type": "string", "maxLength": 4096}, "maxItems": 512},
                "character_ids": {"type": "array", "items": {"type": "string", "maxLength": 4096}, "maxItems": 512},
                "rms_curve": {"type": "array", "items": {"type": "number"}, "maxItems": 200000},
                "frame_ms": {"type": "integer", "minimum": 1, "maximum": 10000},
                "threshold": {"type": "number", "minimum": 0, "maximum": 1},
            },
        },
    ),
    McpToolSpec(
        name="lipsync_build_schedule",
        description=(
            "Read-only: build an A11 lipsync schedule (per-speaker entries + shot "
            "restrictions) from one shot's audio/dialogue plan (pure CPU contract). "
            "Never generates audio/video, never touches GPU/ComfyUI; singing-lipsync "
            "generation remains GATED NOT RUN. FP G6."
        ),
        mutating=False,
        project_scoped=True,
        input_schema={
            "type": "object",
            "required": ["project_id", "scene"],
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "integer"},
                "tolerance_ms": {"type": "number", "minimum": 0, "maximum": 60000},
                "scene": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["shot_id", "duration_ms"],
                    "properties": {
                        "shot_id": {},
                        "duration_ms": {"type": "number", "exclusiveMinimum": 0},
                        "audio_start_ms": {"type": "number", "minimum": 0},
                        "audio_end_ms": {"type": "number", "minimum": 0},
                        "audio_track_id": {"type": "string"},
                        "offset_ms": {"type": "number", "minimum": 0},
                        "dialogues": {
                            "type": "array", "maxItems": 512,
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["speaker_id", "text", "start_ms", "end_ms"],
                                "properties": {
                                    "shot_id": {},
                                    "speaker_id": {"type": "string"},
                                    "text": {"type": "string"},
                                    "start_ms": {"type": "number", "minimum": 0},
                                    "end_ms": {"type": "number", "minimum": 0},
                                    "subtitle_text": {"type": "string"},
                                    "subtitle_start_ms": {"type": "number", "minimum": 0},
                                    "subtitle_end_ms": {"type": "number", "minimum": 0},
                                },
                            },
                        },
                    },
                },
            },
        },
    ),
)

_TOOL_RISK_LEVELS = {
    "discover_models": RISK_READ_ONLY,
    "check_model_adapter": RISK_READ_ONLY,
    "get_provider_capabilities": RISK_READ_ONLY,
    "get_gpu_lease_status": RISK_READ_ONLY,
    "get_production_status": RISK_READ_ONLY,
    "audit_continuity": RISK_READ_ONLY,
    "evaluate_shot_qc": RISK_READ_ONLY,
    "production_prepare_video": RISK_READ_ONLY,
    "production_request_first_frame_approval": RISK_EDIT,
    "production_get_task_status": RISK_READ_ONLY,
    "production_upsert_asset": RISK_EDIT,
    "production_confirm_asset": RISK_EDIT,
    "production_create_shot": RISK_EDIT,
    "production_record_video": RISK_EDIT,
    # G2：成片合成只在專案目錄內寫一支 MP4＋timeline.json（不生成、無 GPU／費用）→ write scope；拒絕覆寫故不標冪等。
    "production_compose_video": RISK_EDIT,
    "export_preview_board": RISK_EDIT,
    "production_render_previs_3d": RISK_GENERATE,
    "production_dispatch_video": RISK_GENERATE,
    "production_retry_video": RISK_GENERATE,
    "production_targeted_retake": RISK_GENERATE,
    "production_cancel_video": RISK_DESTRUCTIVE,
    # COMMERCIAL-SPRINT-1：Memory/Timeline/Assembly（皆 EDIT 或 READ_ONLY；無 GENERATE/DESTRUCTIVE）。
    "memory_get_context": RISK_READ_ONLY,
    "memory_upsert_character_bible": RISK_EDIT,
    "memory_upsert_episode_recap": RISK_EDIT,
    "memory_upsert_relationship_lock": RISK_EDIT,
    "timeline_create_cut": RISK_EDIT,
    "timeline_add_clip": RISK_EDIT,
    "timeline_pin_cut": RISK_EDIT,
    "assembly_build_plan": RISK_READ_ONLY,
    # W296：Drama 劇本讀寫與三視圖請求。
    "drama_get_script": RISK_READ_ONLY,
    "drama_update_script": RISK_EDIT,
    "drama_request_character_turnaround": RISK_GENERATE,
    # PORT-S2C：Longstory MCP tools（新增 4 支）。
    "longstory_plan": RISK_READ_ONLY,
    "longstory_upload_ref": RISK_EDIT,
    "longstory_generate": RISK_GENERATE,
    "longstory_read_context": RISK_READ_ONLY,
    # W449：長篇接力＋身份 QC＋MV 段落（新增 6 支）。
    "longstory_dispatch": RISK_GENERATE,
    "longstory_status": RISK_READ_ONLY,
    "longstory_retake": RISK_GENERATE,
    "shot_resolve_identity": RISK_READ_ONLY,
    "evaluate_identity_qc": RISK_READ_ONLY,
    "assembly_render": RISK_READ_ONLY,
    # FP180-S2：preprod 重進（DEFERRED §2.1 read-only／§2.2 RISK_EDIT）。
    "preprod_plan": RISK_READ_ONLY,
    "preprod_commit": RISK_EDIT,
    # FP-2（W2473／S2）：唯讀工具（三視圖狀態／時間軸讀取／階段預算／MV 音訊節拍規劃）。
    "drama_get_turnaround_status": RISK_READ_ONLY,
    "timeline_get_cut": RISK_READ_ONLY,
    "timeline_list_cuts": RISK_READ_ONLY,
    "get_phase_estimate": RISK_READ_ONLY,
    "mv_audio_timeline_plan": RISK_READ_ONLY,
    # FP3-B：確認卡／生成排程。排程入列為 RISK_EDIT（只寫 pending，不生成），另受 generate 閘門。
    "confirm_card_request": RISK_EDIT,
    "confirm_card_status": RISK_READ_ONLY,
    "generation_schedule_create": RISK_EDIT,
    "generation_schedule_list": RISK_READ_ONLY,
    # G6（FP）：MV／對嘴唯讀工具（純 CPU；不生成）。
    "mv_plan_shots": RISK_READ_ONLY,
    "lipsync_build_schedule": RISK_READ_ONLY,
}
if set(_TOOL_RISK_LEVELS) != {spec.name for spec in MCP_TOOLS}:
    raise RuntimeError("Every MCP tool must have exactly one risk classification")
MCP_TOOLS = tuple(replace(spec, risk_level=_TOOL_RISK_LEVELS[spec.name]) for spec in MCP_TOOLS)

_TOOLS_BY_NAME: dict[str, McpToolSpec] = {spec.name: spec for spec in MCP_TOOLS}

# Phase 1 Generate Scope：會實際觸發生成（費用/GPU）的工具集合。
GENERATE_TOOLS = frozenset(
    {
        "production_dispatch_video",
        "production_retry_video",
        "production_render_previs_3d",
        "production_targeted_retake",
        # W296：角色三視圖請求觸發實際生成（GPU/費用），必須要求 generate scope。
        "drama_request_character_turnaround",
        # FIX-KNIFE07-001：cancel 為 DESTRUCTIVE，與 dispatch/retry 同屬生成生命週期操作，
        # 必須要求 generate scope（僅 write 不足）—risk_level、scope 閘門、annotations 三者一致。
        "production_cancel_video",
        # PORT-S3：longstory_generate 只產生接力／參考接線圖（真實派發走 production_dispatch_video），
        # 但同屬生成生命週期操作，必須要求 generate scope，與 risk_level=GENERATE 一致。
        "longstory_generate",
        # FP3-B：排程入列需 generate scope（僅 write 不足）；核准 token 另由 service 驗證。
        "generation_schedule_create",
    }
)

# 標準 MCP annotations 的逐工具判定（destructiveHint 依 risk_level==DESTRUCTIVE 判定；
# 目前僅 production_cancel_video 為 DESTRUCTIVE）。
_IDEMPOTENT_TOOLS = frozenset(
    {
        "discover_models",
        "check_model_adapter",
        "get_provider_capabilities",
        "get_gpu_lease_status",
        "get_production_status",
        "audit_continuity",
        "evaluate_shot_qc",
        "production_prepare_video",
        "production_get_task_status",
        "production_upsert_asset",
        "production_confirm_asset",
        "production_cancel_video",
        # COMMERCIAL-SPRINT-1：唯讀工具冪等；upsert/pin 帶版本鎖或建立新列，不標冪等。
        "memory_get_context",
        "assembly_build_plan",
        # FP-INT-01：看板固定檔名覆寫，輸出確定 → 冪等。
        "export_preview_board",
        # FP-2（W2473／S2）：唯讀工具冪等。
        "drama_get_turnaround_status",
        "timeline_get_cut",
        "timeline_list_cuts",
        "get_phase_estimate",
        "mv_audio_timeline_plan",
        # FP3-B：唯讀工具冪等（寫入類不標冪等）。
        "confirm_card_status",
        "generation_schedule_list",
        # G6（FP）：唯讀工具冪等。
        "mv_plan_shots",
        "lipsync_build_schedule",
    }
)

_OPEN_WORLD_TOOLS = frozenset(
    {
        "discover_models",
        "check_model_adapter",
        "get_provider_capabilities",
        "production_dispatch_video",
        "production_retry_video",
        "production_targeted_retake",
    }
)

# 基本 outputSchema（合法 JSON Schema object；未列出的工具回通用 object）。
_TOOL_OUTPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    "discover_models": {
        "type": "object",
        "properties": {
            "logical_models": {"type": "array", "items": {"type": "object"}},
            "defaults": {"type": "object"},
            "channels": {"type": "array", "items": {"type": "object"}},
        },
    },
    "check_model_adapter": {
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "architecture": {"type": "string"},
            "adapter_id": {"type": "string"},
            "capabilities": {"type": "array", "items": {"type": "string"}},
            "runtime_compatibility": {"type": "string"},
            "error": {"type": "string"},
        },
    },
    "get_provider_capabilities": {
        "type": "object",
        "properties": {
            "strategies": {"type": "array", "items": {"type": "string"}},
            "provider_adapters": {"type": "array", "items": {"type": "object"}},
            "status": {"type": "string"},
            "strategy": {"type": "object"},
            "model_id": {"type": "string"},
            "error": {"type": "string"},
        },
    },
    "get_gpu_lease_status": {"type": "object"},
    "get_production_status": {"type": "object"},
    "audit_continuity": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "passed": {"type": "boolean"},
            "issues": {"type": "array", "items": {"type": "object"}},
        },
    },
    "evaluate_shot_qc": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "shot_id": {"type": "string"},
            "passed": {"type": "boolean"},
            "status": {"type": "string"},
            "recommended_action": {"type": "string"},
            "issues": {"type": "array", "items": {"type": "object"}},
            "probe": {"type": ["object", "null"]},
        },
    },
    "production_upsert_asset": {
        "type": "object",
        "properties": {
            "version": {"type": "integer"},
            "asset": {"type": "object"},
            "invalidated_shots": {"type": "array"},
        },
    },
    "production_confirm_asset": {
        "type": "object",
        "properties": {"version": {"type": "integer"}, "asset": {"type": "object"}},
    },
    "production_create_shot": {
        "type": "object",
        "properties": {"version": {"type": "integer"}, "shot": {"type": "object"}},
    },
    "production_render_previs_3d": {
        "type": "object",
        "properties": {"version": {"type": "integer"}, "previs": {"type": "object"}},
    },
    "production_prepare_video": {
        "type": "object",
        "properties": {
            "previs_sha256": {"type": "string"},
            "storyboard_revision": {"type": "integer"},
            "binding": {"type": "object"},
        },
    },
    "production_request_first_frame_approval": {"type": "object"},
    "production_dispatch_video": {"type": "object"},
    "production_cancel_video": {"type": "object"},
    "production_retry_video": {"type": "object"},
    "production_get_task_status": {"type": "object"},
    "production_record_video": {
        "type": "object",
        "properties": {"version": {"type": "integer"}, "video": {"type": "object"}},
    },
    "production_targeted_retake": {
        "type": "object",
        "properties": {"version": {"type": "integer"}, "shot": {"type": "object"}},
    },
    # COMMERCIAL-SPRINT-1：Memory/Timeline/Assembly 基本輸出契約。
    "memory_get_context": {
        "type": "object",
        "properties": {
            "schema_version": {"type": "integer"},
            "project_id": {"type": "integer"},
            "character_bible": {"type": "array", "items": {"type": "object"}},
            "episode_recaps": {"type": "array", "items": {"type": "object"}},
            "relationship_locks": {"type": "array", "items": {"type": "object"}},
            "open_threads": {"type": "array", "items": {"type": "string"}},
            "counts": {"type": "object"},
        },
    },
    "memory_upsert_character_bible": {
        "type": "object",
        "properties": {
            "character_bible": {"type": "object"},
            "version": {"type": "integer"},
            "created": {"type": "boolean"},
        },
    },
    "memory_upsert_episode_recap": {
        "type": "object",
        "properties": {
            "episode_recap": {"type": "object"},
            "version": {"type": "integer"},
            "created": {"type": "boolean"},
        },
    },
    "memory_upsert_relationship_lock": {
        "type": "object",
        "properties": {
            "relationship_lock": {"type": "object"},
            "version": {"type": "integer"},
            "created": {"type": "boolean"},
        },
    },
    "timeline_create_cut": {
        "type": "object",
        "properties": {"cut": {"type": "object"}, "version": {"type": "integer"}},
    },
    "timeline_add_clip": {
        "type": "object",
        "properties": {
            "clip": {"type": "object"},
            "cut_version": {"type": "integer"},
        },
    },
    "timeline_pin_cut": {
        "type": "object",
        "properties": {
            "pin_id": {"type": "integer"},
            "digest": {"type": "string"},
            "cut_name": {"type": "string"},
            "cut_version": {"type": "integer"},
            "clip_count": {"type": "integer"},
        },
    },
    "assembly_build_plan": {
        "type": "object",
        "properties": {
            "schema_version": {"type": "integer"},
            "domain": {"type": "string"},
            "project_id": {"type": "integer"},
            "pin_id": {"type": "integer"},
            "pin_digest": {"type": "string"},
            "digest": {"type": "string"},
            "video_segments": {"type": "array", "items": {"type": "object"}},
            "audio_segments": {"type": "array", "items": {"type": "object"}},
            "music_segments": {"type": "array", "items": {"type": "object"}},
            "subtitle_segments": {"type": "array", "items": {"type": "object"}},
            "media_refs": {"type": "array", "items": {"type": "string"}},
            "total_duration_ms": {"type": "integer"},
            "counts": {"type": "object"},
        },
    },
    # FP-2（W2473／S2）唯讀工具輸出契約。
    "drama_get_turnaround_status": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "task_id": {"type": "string"},
            "status": {"type": "string"},
            "image_paths": {"type": "array", "items": {"type": "string"}},
            "error": {"type": "string"},
        },
    },
    "timeline_get_cut": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "cut": {"type": "object"},
            "clips": {"type": "array", "items": {"type": "object"}},
        },
    },
    "timeline_list_cuts": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "cuts": {"type": "array", "items": {"type": "object"}},
        },
    },
    "get_phase_estimate": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "phase": {"type": "string"},
            "estimate_fen": {"type": "integer"},
            "estimate_yuan": {"type": "number"},
        },
    },
    "mv_audio_timeline_plan": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "scene_count": {"type": "integer"},
            "total_duration_ms": {"type": "integer"},
            "scene_layouts": {"type": "array", "items": {"type": "object"}},
        },
    },
    "confirm_card_request": {
        "type": "object",
        "properties": {
            "card_id": {"type": "string"},
            "project_id": {"type": "integer"},
            "status": {"type": "string"},
            "payload_hash": {"type": "string"},
            "expires_at": {"type": "string"},
            "replayed": {"type": "boolean"},
        },
    },
    "confirm_card_status": {
        "type": "object",
        "properties": {
            "card_id": {"type": ["string", "null"]},
            "project_id": {"type": "integer"},
            "status": {"type": "string"},
            "expires_at": {"type": ["string", "null"]},
        },
    },
    "generation_schedule_create": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "schedule_id": {"type": "string"},
            "status": {"type": "string"},
            "replayed": {"type": "boolean"},
        },
    },
    "generation_schedule_list": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "schedules": {"type": "array", "items": {"type": "object"}},
        },
    },
    # G6（FP）：MV／對嘴唯讀工具輸出契約。
    "mv_plan_shots": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "audio_track_mode": {"type": "string"},
            "shots": {"type": "array", "items": {"type": "object"}},
            "bpm": {"type": "number"},
            "vocal_segments": {"type": "array", "items": {"type": "object"}},
            "lyric_cues": {"type": "array", "items": {"type": "object"}},
        },
    },
    "lipsync_build_schedule": {
        "type": "object",
        "properties": {
            "project_id": {"type": "integer"},
            "entries": {"type": "array", "items": {"type": "object"}},
            "restrictions": {"type": "array", "items": {"type": "object"}},
            "tolerance_ms": {"type": "number"},
        },
    },
}

# 由宿主注入的正式服務處理的工具（工具名 → 服務動作）。
_PRODUCTION_SERVICE_ACTIONS = {
    "production_dispatch_video": "dispatch",
    "production_cancel_video": "cancel",
    "production_retry_video": "retry",
    "production_get_task_status": "status",
}

# COMMERCIAL-SPRINT-1：Memory/Timeline/Assembly 工具同樣由宿主注入共用正式服務
# （綁定已認證 DB 交易）；未注入的端點呼叫回明確 UNAVAILABLE 錯誤，絕不靜默降級。
_PROJECT_DATA_ACTIONS = {
    "memory_get_context": "memory_get_context",
    "memory_upsert_character_bible": "memory_upsert_character_bible",
    "memory_upsert_episode_recap": "memory_upsert_episode_recap",
    "memory_upsert_relationship_lock": "memory_upsert_relationship_lock",
    "timeline_create_cut": "timeline_create_cut",
    "timeline_add_clip": "timeline_add_clip",
    "timeline_pin_cut": "timeline_pin_cut",
    "assembly_build_plan": "assembly_build_plan",
    # W296：Drama 劇本讀寫與三視圖請求。
    "drama_get_script": "drama_get_script",
    "drama_update_script": "drama_update_script",
    "drama_request_character_turnaround": "drama_request_character_turnaround",
    # W449：長篇接力＋身份 QC＋MV 段落（新增 6 支，由 mcp.py _project_data 處理）。
    "longstory_dispatch": "longstory_dispatch",
    "longstory_status": "longstory_status",
    "longstory_retake": "longstory_retake",
    "shot_resolve_identity": "shot_resolve_identity",
    "evaluate_identity_qc": "evaluate_identity_qc",
    "assembly_render": "assembly_render",
    # FP180-S2：A7 preprod 重進（DEFERRED §2.3；宿主實作＝app/api/agent/mcp.py _project_data）。
    "preprod_plan": "preprod_plan",
    "preprod_commit": "preprod_commit",
    # FP-2（W2473／S2）：唯讀工具委派宿主 _project_data（薄包裝後端既有 service）。
    "drama_get_turnaround_status": "drama_get_turnaround_status",
    "timeline_get_cut": "timeline_get_cut",
    "timeline_list_cuts": "timeline_list_cuts",
    "get_phase_estimate": "get_phase_estimate",
    "mv_audio_timeline_plan": "mv_audio_timeline_plan",
    # FP3-B：確認卡／生成排程（宿主實作由 FP3-C 提供；未實作時 fail-closed）。
    "confirm_card_request": "confirm_card_request",
    "confirm_card_status": "confirm_card_status",
    "generation_schedule_create": "generation_schedule_create",
    "generation_schedule_list": "generation_schedule_list",
    # G6（FP）：MV／對嘴唯讀工具（宿主實作＝api/agent/mcp.py 純 CPU action）。
    "mv_plan_shots": "mv_plan_shots",
    "lipsync_build_schedule": "lipsync_build_schedule",
}

CanvasResolver = Callable[[int], Awaitable[CanvasPort]]


class UniversalDirectorMcpServer:
    """MCP JSON-RPC 2.0 handler sharing PrintFilm's single authority and services."""

    PROTOCOL_VERSION = "2025-06-18"
    # initialize 時依 client 要求協商；不在清單內則回傳伺服器最新版本。
    SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2024-11-05")

    def __init__(
        self,
        canvas_resolver: CanvasResolver,
        *,
        previs_output_dir: Path | None = None,
        production_service: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
        run_snapshot_resolver: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        project_data_service: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self._canvas_resolver = canvas_resolver
        self._previs_output_dir = previs_output_dir
        # 正式派發／取消／重試／狀態由宿主注入（綁定已認證 Operator 與 DB 交易），與 REST 共用同一組服務。
        self._production_service = production_service
        # runs/{id}/snapshot 由宿主注入 TaskRun 解析器（含專案 scope 覆核）；未注入時回明確不可用錯誤。
        self._run_snapshot_resolver = run_snapshot_resolver
        # COMMERCIAL-SPRINT-1：Memory/Timeline/Assembly 共用服務由宿主注入（相同交易/稽核邊界）。
        self._project_data_service = project_data_service

    def _media_root(self, project_id: int) -> Path:
        """專案媒體根目錄：測試可注入固定目錄，正式環境為各專案獨立的 generated/p{id}。"""
        return Path(self._previs_output_dir) if self._previs_output_dir is not None else storage.project_dir(project_id)

    def _trusted_roots(self) -> tuple[Path, ...]:
        """伺服器設定的額外媒體根目錄（非文件來源）；供專案路徑歸屬檢查使用。"""
        return (Path(self._previs_output_dir),) if self._previs_output_dir is not None else ()

    def _document_media_file(self, project_id: int, value: str) -> str:
        """文件內的檔案路徑（previs.artifact_path／video.media_path）送 QC 探測前，必須屬於目前專案。

        不合法與不存在回傳同一錯誤，不透露他專案檔案是否存在（FP-HARDEN-PATHS）。
        """
        try:
            return str(resolve_project_file(project_id, value, extra_roots=self._trusted_roots()))
        except ProjectPathError:
            raise ValueError(f"INVALID_PROJECT_FILE: {PROJECT_FILE_REQUIRED_MESSAGE}") from None

    def _resolve_media_file(self, project_id: int, media_file: str) -> Path:
        """把純檔名解析為專案媒體目錄內的檔案；任何路徑分隔符、上層參照或目錄外結果皆拒絕。"""
        name = (media_file or "").strip()
        if not _SAFE_MEDIA_FILE_RE.fullmatch(name):
            raise ValueError("INVALID_MEDIA_FILE: media_file must be a plain file name inside the project media directory")
        root = self._media_root(project_id).resolve()
        path = (root / name).resolve()
        if path.parent != root or not path.is_file():
            raise ValueError("INVALID_MEDIA_FILE: media_file does not exist inside the project media directory")
        return path

    async def _compose_video(self, project_id: int, args: dict[str, Any]) -> dict[str, Any]:
        """成片合成：路徑歸屬、規格一致性與輸出驗證全在 compose.project_compose（fail-closed）。"""
        import asyncio
        import shutil

        from app.config import get_settings
        from app.printfilm_studio.compose.project_compose import ComposeError, compose_project_video

        settings = get_settings()
        ffmpeg = shutil.which(settings.ffmpeg_path) or shutil.which("ffmpeg")
        ffprobe = shutil.which(settings.ffprobe_path) or shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            raise ValueError("COMPOSE_TOOL_UNAVAILABLE: ffmpeg/ffprobe not found")
        if self._previs_output_dir is None:
            # 與 harden-paths 同一規則：專案根目錄（generated／p{id}）本身不得是 junction／symlink。
            try:
                ensure_project_dir_not_redirected(project_id)
            except ProjectPathError:
                raise ValueError("INVALID_PROJECT_PATH: path must be inside the current project media directory") from None
        seam = args.get("seam_ms")
        try:
            result = await asyncio.to_thread(
                compose_project_video,
                root=self._media_root(project_id), project_id=project_id,
                segments=args.get("segments"), output=str(args.get("output") or ""),
                seam_ms=seam, ffmpeg=ffmpeg, ffprobe=ffprobe,
            )
        except ComposeError as exc:
            raise ValueError(str(exc)) from None
        if self._previs_output_dir is None:
            rel = Path(result["output_path"]).relative_to(storage.STATIC_ROOT).as_posix()
            result["output_url"] = storage.to_public_url(f"/static/{rel}")
        return {"project_id": project_id, **result}

    def list_tools(self, auth: McpAuthContext) -> list[dict[str, Any]]:
        result = []
        for spec in MCP_TOOLS:
            generate_denied = spec.name in GENERATE_TOOLS and auth.allow_generate is False
            result.append(
                {
                    "name": spec.name,
                    "description": spec.description,
                    "inputSchema": spec.input_schema,
                    "outputSchema": _TOOL_OUTPUT_SCHEMAS.get(spec.name, {"type": "object"}),
                    "risk_level": spec.risk_level,
                    "annotations": {
                        "risk_level": spec.risk_level,
                        "readOnlyHint": not spec.mutating,
                        "destructiveHint": spec.risk_level == RISK_DESTRUCTIVE,
                        "idempotentHint": spec.name in _IDEMPOTENT_TOOLS,
                        "openWorldHint": spec.name in _OPEN_WORLD_TOOLS,
                        # 保留既有 writePermitted 相容語意；Generate Scope 明確拒絕時為 False。
                        "writePermitted": (bool(auth.allow_write) and not generate_denied) if spec.mutating else True,
                    },
                }
            )
        return result

    def list_resources(self) -> list[dict[str, Any]]:
        """KNIFE-08：11 支靜態真實 Resources（參數化專案/Run 快照走 templates）。"""
        return mcp_resources.list_resources()

    def list_resource_templates(self) -> list[dict[str, Any]]:
        return mcp_resources.list_resource_templates()

    async def read_resource(self, auth: McpAuthContext, uri: str) -> dict[str, Any]:
        """讀取一支 Resource；專案/Runs 快照強制專案 scope（跨專案回 -32003）。"""
        static = mcp_resources.read_static_resource(uri)
        if static is not None:
            return static
        match = re.fullmatch(r"filmprint://projects/([^/]+)/snapshot", uri)
        if match:
            try:
                project_id = int(match.group(1))
            except ValueError:
                raise LookupError(f"RESOURCE_NOT_FOUND: {uri}") from None
            auth.require_project(project_id)
            canvas = await self._canvas_resolver(project_id)
            doc, version = await canvas.load()
            now = datetime.now(UTC).isoformat()
            return {
                "uri": uri,
                "project_id": project_id,
                "document_version": version,
                "production": resume_production(doc),
                "generated_at": now,
                "evidence_as_of": now,
            }
        match = re.fullmatch(r"filmprint://runs/([^/]+)/snapshot", uri)
        if match:
            if self._run_snapshot_resolver is None:
                raise ValueError("RUN_SNAPSHOT_UNAVAILABLE: this endpoint has no run snapshot resolver")
            return await self._run_snapshot_resolver(match.group(1))
        raise LookupError(f"RESOURCE_NOT_FOUND: {uri}")

    async def call_tool(
        self, auth: McpAuthContext, name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        args = dict(arguments or {})
        spec = _TOOLS_BY_NAME.get(name)
        if spec is None:
            raise ValueError(f"UNKNOWN_TOOL: {name}")
        if spec.mutating:
            auth.require_write(name)
        if name in GENERATE_TOOLS:
            auth.require_generate(name)
        if spec.project_scoped:
            if "project_id" not in args:
                raise ValueError("MISSING_PROJECT_ID: project_id is required")
            auth.require_project(int(args["project_id"]))

        required_fields = spec.input_schema.get("required") or []
        for req_key in required_fields:
            if req_key not in args or args[req_key] is None:
                raise ValueError(f"MISSING_REQUIRED_ARGUMENT: {req_key} is required for tool {name!r}")
        # FP3-B：宣告 additionalProperties=false 的工具嚴格拒收未知參數（例如 render_mp4）。
        if spec.input_schema.get("additionalProperties") is False:
            unknown = sorted(set(args) - set(spec.input_schema.get("properties") or {}))
            if unknown:
                raise ValueError(f"UNKNOWN_ARGUMENT: tool {name!r} does not accept {unknown}")

        if name == "discover_models":
            snapshot = get_routing_snapshot()
            return {
                "logical_models": [
                    {
                        "id": m.id,
                        "name": m.name,
                        "capability": m.capability,
                        "enabled": m.enabled,
                        "strategy_id": m.strategy_id,
                    }
                    for m in snapshot.logical_models
                ],
                "defaults": snapshot.default_models.model_dump(),
                "channels": [
                    {
                        "id": ch.id,
                        "name": ch.name,
                        "protocol": ch.protocol,
                        "enabled": ch.enabled,
                        "model_count": len(ch.models),
                    }
                    for ch in snapshot.channels
                ],
            }

        if name == "check_model_adapter":
            arch = str(args.get("architecture") or "").strip()
            caps = list(args.get("capabilities") or [])
            try:
                adapter = resolve_architecture_adapter(arch, caps)
                return {
                    "status": "SUPPORTED",
                    "architecture": arch,
                    "adapter_id": adapter.adapter_id,
                    "capabilities": list(adapter.capabilities),
                    "runtime_compatibility": "NOT_VERIFIED",
                }
            except MediaAdapterRequiredError as exc:
                return {
                    "status": "ADAPTER_REQUIRED",
                    "architecture": arch,
                    "error": str(exc),
                }

        if name == "get_provider_capabilities":
            model_id = str(args.get("model_id") or "").strip()
            if model_id:
                try:
                    strategy = get_strategy(model_id)
                except MediaAdapterRequiredError as exc:
                    return {"status": "ADAPTER_REQUIRED", "model_id": model_id, "error": str(exc)}
                return {"status": "SUPPORTED", "strategy": strategy.describe()}
            return {
                "strategies": [s.model_id for s in strategies()],
                "provider_adapters": [
                    {
                        "adapter_id": a.adapter_id,
                        "protocols": list(a.protocols),
                        "api_formats": list(a.api_formats),
                        "capabilities": list(a.supported_capabilities),
                    }
                    for a in provider_adapters()
                ],
            }

        if name == "get_gpu_lease_status":
            return get_gpu_lease_manager().snapshot()

        project_id = int(args["project_id"])
        # FP180-S2（MCP_DEFERRED §2.2）：preprod_commit 的 confirm 嚴格 True gate——
        # 缺 confirm → MISSING_REQUIRED_ARGUMENT；False/"true"/1/"yes"/None 與任何
        # 非 Python 嚴格 True 一律拒（CONFIRM_REQUIRED）。不得放寬；核准只由人類 UI 完成。
        if name in ("preprod_commit", "generation_schedule_create"):
            # 「confirm 缺失」已由上方 required_fields 通用驗證攔下（None 亦視為缺失），
            # 此處僅保留嚴格 True 檢查。
            if args["confirm"] is not True:
                raise ValueError(
                    f"CONFIRM_REQUIRED: {name} requires confirm=True "
                    "(strict boolean True; False/'true'/1/None are all rejected)")
        if name in _PRODUCTION_SERVICE_ACTIONS:
            return await self._production_call(_PRODUCTION_SERVICE_ACTIONS[name], project_id, args)
        if name in _PROJECT_DATA_ACTIONS:
            # Memory/Timeline/Assembly 不經 Canvas 文件，委派宿主共用 DB 服務。
            return await self._project_data_call(_PROJECT_DATA_ACTIONS[name], project_id, args)
        if name == "production_compose_video":
            return await self._compose_video(project_id, args)
        canvas = await self._canvas_resolver(project_id)
        doc, _ = await canvas.load()

        if name == "export_preview_board":
            _, summary = preview_board.build_preview_board(
                doc,
                project_id=project_id,
                media_root=self._media_root(project_id),
            )
            return summary

        if name == "get_production_status":
            return resume_production(doc)

        if name == "audit_continuity":
            issues = audit_project_continuity(doc)
            return {
                "project_id": project_id,
                "passed": len(issues) == 0,
                "issues": [
                    {"code": i.code, "severity": i.severity, "shot_id": i.shot_id, "message": i.message}
                    for i in issues
                ],
            }

        if name == "evaluate_shot_qc":
            shot_id = str(args.get("shot_id") or "").strip()
            if not shot_id:
                raise ValueError("MISSING_SHOT_ID: shot_id is required")
            expected_kind = str(args.get("expected_kind") or "video").strip().lower()
            shot = ((doc.get("production") or {}).get("shots") or {}).get(shot_id) or {}
            media_path: str | None = None
            if expected_kind == "video" and isinstance(shot.get("video"), dict):
                media_path = str(shot["video"].get("media_path") or "").strip() or None
            elif expected_kind == "image" and isinstance(shot.get("previs"), dict):
                media_path = str(shot["previs"].get("artifact_path") or "").strip() or None
            if media_path is not None:
                media_path = self._document_media_file(project_id, media_path)
            report = evaluate_shot_qc(
                doc,
                shot_id=shot_id,
                media_path=media_path,
                expected_kind=expected_kind,
                require_media_probe=True,
                project_id=project_id,
                trusted_roots=self._trusted_roots(),
            )
            return {
                "project_id": project_id,
                "shot_id": report.shot_id,
                "passed": report.passed,
                "status": report.status,
                "recommended_action": report.recommended_action,
                "issues": [
                    {"code": i.code, "severity": i.severity, "shot_id": i.shot_id, "message": i.message}
                    for i in report.issues
                ],
                "probe": (
                    {
                        "valid": report.probe.valid,
                        "kind": report.probe.kind,
                        "mime_type": report.probe.mime_type,
                        "size_bytes": report.probe.size_bytes,
                        "sha256": report.probe.sha256,
                        "width": report.probe.width,
                        "height": report.probe.height,
                        "duration_sec": report.probe.duration_sec,
                        "codec": report.probe.codec,
                        "frame_rate": report.probe.frame_rate,
                        "frame_count": report.probe.frame_count,
                        "container_format": report.probe.container_format,
                        "frame_decoded": report.probe.frame_decoded,
                        "qc_status": report.probe.qc_status,
                        "error_code": report.probe.error_code,
                    }
                    if report.probe is not None
                    else None
                ),
            }

        if name == "production_upsert_asset":
            updated, asset, affected = upsert_asset(
                doc,
                project_id=project_id,
                asset_id=str(args["asset_id"]),
                kind=str(args["kind"]),
                name=str(args["name"]),
                media_url=str(args["media_url"]),
                prompt=str(args.get("prompt") or ""),
            )
            version = await canvas.save(updated)
            return {"version": version, "asset": asset, "invalidated_shots": affected}

        if name == "production_confirm_asset":
            updated, asset = confirm_asset(doc, project_id=project_id, asset_id=str(args["asset_id"]))
            version = await canvas.save(updated)
            return {"version": version, "asset": asset}

        if name == "production_create_shot":
            updated, shot = create_storyboard_shot(
                doc,
                project_id=project_id,
                shot_id=str(args["shot_id"]),
                order=int(args["order"]),
                title=str(args["title"]),
                prompt=str(args["prompt"]),
                asset_ids=[str(x) for x in args["asset_ids"]],
                duration=int(args.get("duration") or 5),
                execution_mode=str(args.get("execution_mode") or "video"),
                target_duration_sec=float(args.get("target_duration_sec") or 5.0),
                approval_status=str(args.get("approval_status") or "draft"),
            )
            version = await canvas.save(updated)
            return {"version": version, "shot": shot}

        if name == "production_render_previs_3d":
            updated, previs = render_previs_3d(
                doc,
                project_id=project_id,
                shot_id=str(args["shot_id"]),
                scene_spec=args.get("scene_spec"),
                output_dir=self._previs_output_dir,
            )
            version = await canvas.save(updated)
            return {"version": version, "previs": previs}

        if name == "production_prepare_video":
            plan = prepare_video_generation(
                doc,
                project_id=project_id,
                shot_id=str(args["shot_id"]),
                model_id=str(args["model_id"]),
                resolution=str(args.get("resolution") or "480p"),
                aspect_ratio=str(args.get("aspect_ratio") or "16:9"),
                generate_audio=bool(args.get("generate_audio") or False),
                trusted_roots=self._trusted_roots(),
            )
            shot = ((doc.get("production") or {}).get("shots") or {}).get(str(args["shot_id"])) or {}
            return {**plan, "binding": first_frame_binding_status(shot)}

        if name == "production_request_first_frame_approval":
            shot_id = str(args["shot_id"])
            shot = ((doc.get("production") or {}).get("shots") or {}).get(shot_id)
            if not isinstance(shot, dict):
                raise ValueError(f"SHOT_NOT_FOUND: shot {shot_id!r} does not exist")
            ff = shot.get("first_frame")
            if not isinstance(ff, dict):
                raise ValueError(f"FIRST_FRAME_NOT_FOUND: shot {shot_id!r} has no first_frame")
            expected = args.get("expected_first_frame_sha256")
            if not isinstance(expected, str) or not expected:
                raise ValueError("MISSING_REQUIRED_ARGUMENT: expected_first_frame_sha256 is required")
            if ff.get("stale") or expected != ff.get("sha256"):
                raise ValueError(f"STALE_FIRST_FRAME: first_frame of shot {shot_id!r} is stale or changed")
            decision = args.get("decision")
            if decision == "approved" or (decision is not None and decision != "rejected"):
                # 硬邊界：Bot 不得代用戶核准；核准只經用戶操作的產品 UI／REST 端點。
                raise ValueError(
                    "FIRST_FRAME_APPROVAL_REQUIRES_USER: approval must be given by the user in the product UI; "
                    "this tool only returns the approval card (or records decision='rejected')"
                )
            if decision == "rejected":
                updated, _ = approve_first_frame(
                    doc, project_id=project_id, shot_id=shot_id, decision="rejected",
                    expected_first_frame_sha256=expected, approver=f"mcp:{auth.principal_id}",
                )
                # 唯一允許 trusted 首幀寫入的 MCP 路徑：經 S2 純函式寫入首幀。
                version = await canvas.save(updated, trusted_first_frame_write=True)
                ff = (((updated.get("production") or {}).get("shots") or {}).get(shot_id) or {}).get("first_frame") or ff
            return {
                "project_id": project_id, "shot_id": shot_id, "version": version if decision == "rejected" else None,
                "approval_card": _public_first_frame_card(ff),
                "ready_for_dispatch": first_frame_is_approved({"first_frame": ff}),
                "approve_via": "the user approves in the product UI (REST first-frame approve endpoint); bots cannot approve",
            }

        if name == "production_record_video":
            expected_ff = args.get("expected_first_frame_sha256")
            if expected_ff:
                rec_shot = ((doc.get("production") or {}).get("shots") or {}).get(str(args["shot_id"])) or {}
                bound = (rec_shot.get("video_task") or {}).get("first_frame_sha256") if isinstance(rec_shot.get("video_task"), dict) else None
                current_ff = (rec_shot.get("first_frame") or {}).get("sha256") if isinstance(rec_shot.get("first_frame"), dict) else None
                if (bound or current_ff) and expected_ff not in (bound, current_ff):
                    raise ValueError(f"STALE_FIRST_FRAME: expected_first_frame_sha256 does not match the shot's first frame binding")
            media_path = self._resolve_media_file(project_id, str(args["media_file"]))
            updated, video = record_video_output(
                doc,
                project_id=project_id,
                shot_id=str(args["shot_id"]),
                task_id=str(args["task_id"]),
                output_url=storage.to_public_url(f"/static/{media_path.relative_to(storage.STATIC_ROOT).as_posix()}")
                if self._previs_output_dir is None
                else str(media_path),
                model_id=str(args["model_id"]),
                media_path=media_path,
                expected_previs_sha256=str(args["expected_previs_sha256"]),
                expected_storyboard_revision=int(args["expected_storyboard_revision"]),
                trusted_roots=self._trusted_roots(),
            )
            version = await canvas.save(updated)
            return {"version": version, "video": video}

        if name == "production_targeted_retake":
            updated, shot = execute_targeted_retake(
                doc,
                project_id=project_id,
                shot_id=str(args["shot_id"]),
                reason=str(args.get("reason") or "mcp_retake"),
            )
            version = await canvas.save(updated)
            return {"version": version, "shot": shot}

        if name.startswith("longstory_"):
            return await self._longstory_call(name, project_id, args, canvas, doc)

        raise ValueError(f"UNHANDLED_TOOL: {name}")

    async def _longstory_call(
        self,
        name: str,
        project_id: int,
        args: dict[str, Any],
        canvas: Any,
        doc: dict[str, Any],
    ) -> dict[str, Any]:
        """Longstory 4 支工具實作（對接 app.services.longstory_pipeline 純函式契約）。

        誠實原則：只做規劃／參考掛載／接線圖／上下文讀取；
        不假裝已派發 GPU（真實派發仍走 production_dispatch_video / video gate）。
        """
        from app.services import longstory_pipeline as lsp

        project_key = str(project_id)
        state = dict(doc.get("longstory") or {})
        refs = [dict(r) for r in (state.get("refs") or []) if isinstance(r, dict)]

        if name == "longstory_plan":
            try:
                episode_count = max(1, min(int(args.get("episode_count") or 1), 99))
            except (TypeError, ValueError):
                raise ValueError("INVALID_EPISODE_COUNT: episode_count must be an integer") from None
            episodes = []
            for index in range(1, episode_count + 1):
                mode = lsp.resolve_segment_mode(index=index, has_previous=index > 1, tail_first=False)
                episodes.append(
                    {
                        "episode_no": index,
                        "mode": mode,
                        "context_slot": lsp.context_slot(project_key, index),
                    }
                )
            return {
                "project_id": project_id,
                "status": "PLANNED",
                "style": str(args.get("style") or ""),
                "tone": str(args.get("tone") or ""),
                "episode_count": episode_count,
                "episodes": episodes,
                "segment_modes": list(lsp.segment_modes()),
                "context_slot_template": lsp.context_slot(project_key, 1),
                "max_ref_images": lsp.MAX_REF_IMAGES,
                "max_ref_audios": lsp.MAX_REF_AUDIOS,
                "note": "僅完成規劃；未產生任何 GPU 內容。",
            }

        if name == "longstory_upload_ref":
            media_file = str(args.get("media_file") or "")
            media_path = self._resolve_media_file(project_id, media_file)
            suffix = media_path.suffix.lower()
            if suffix in lsp.IMAGE_EXTENSIONS:
                kind = "image"
            elif suffix in lsp.AUDIO_EXTENSIONS:
                kind = "audio"
            elif suffix in lsp.VIDEO_EXTENSIONS:
                kind = "video"
            else:
                raise ValueError(f"UNSUPPORTED_MEDIA_TYPE: {suffix or media_path.name}")
            requested = str(args.get("ref_type") or "").strip().lower()
            if requested and requested != kind:
                raise ValueError(f"REF_TYPE_MISMATCH: {media_path.name} is {kind}, not {requested}")
            slot = sum(1 for item in refs if item.get("kind") == kind)
            entry = {
                "kind": kind,
                "slot": slot,
                "label": str(args.get("caption") or ""),
                "name": media_path.name,
                "path": str(media_path),
            }
            refs = [item for item in refs if item.get("path") != entry["path"]]
            refs.append(entry)
            updated = dict(doc)
            updated["longstory"] = {**state, "refs": refs}
            version = await canvas.save(updated)
            return {
                "project_id": project_id,
                "status": "REGISTERED",
                "version": version,
                "ref": entry,
                "ref_count": len(refs),
            }

        if name == "longstory_generate":
            try:
                index = int(args.get("segment_index") or args.get("index") or 1)
            except (TypeError, ValueError):
                raise ValueError("INVALID_SEGMENT_INDEX: segment_index must be an integer") from None
            if index < 1:
                raise ValueError("INVALID_SEGMENT_INDEX: segment_index must be >= 1")
            prompt = str(args.get("prompt") or "")
            tail_first = bool(args.get("tail_first") or False)
            mode = lsp.resolve_segment_mode(index=index, has_previous=index > 1, tail_first=tail_first)
            media_refs = [item for item in refs if item.get("kind") in ("image", "audio")]
            reference_plan = lsp.plan_reference_inputs(media_refs, prompt=prompt, tail_first=tail_first)
            graph = lsp.build_chain_graph(project_key, index=index, mode=mode)
            return {
                "project_id": project_id,
                "status": "PLANNED",
                "dispatched": False,
                "content_type": str(args.get("content_type") or "scene"),
                "segment_index": index,
                "mode": mode,
                "context_slot": lsp.context_slot(project_key, index),
                "reference_plan": reference_plan,
                "graph": graph,
                "note": "僅產生接力／參考接線圖；尚未提交 GPU 派發（需 production_dispatch_video）。",
            }

        if name == "longstory_read_context":
            try:
                episode_no = int(args.get("episode_no") or 1)
            except (TypeError, ValueError):
                raise ValueError("INVALID_EPISODE_NO: episode_no must be an integer") from None
            if episode_no < 1:
                raise ValueError("INVALID_EPISODE_NO: episode_no must be >= 1")
            context_keys = [str(key) for key in (args.get("context_keys") or [])]
            context = {key: state.get(key) for key in context_keys} if context_keys else dict(state)
            return {
                "project_id": project_id,
                "episode_no": episode_no,
                "context_slot": lsp.context_slot(project_key, episode_no),
                "context": context,
                "refs": refs,
                "segments": list(state.get("segments") or []),
            }

        raise ValueError(f"UNHANDLED_TOOL: {name}")

    async def _production_call(self, action: str, project_id: int, args: dict[str, Any]) -> dict[str, Any]:
        """委派給宿主注入的正式服務；權限不足回報 -32003，其餘驗證失敗回 -32602。"""
        from app.printfilm_studio.production_dispatch import ProductionDispatchError

        if self._production_service is None:
            raise ValueError("PRODUCTION_SERVICE_UNAVAILABLE: this MCP endpoint has no production service configured")
        try:
            return await self._production_service(action, {**args, "project_id": project_id})
        except ProductionDispatchError as exc:
            if exc.status == 403:
                raise McpPermissionError(exc.code, exc.message) from None
            raise ValueError(f"{exc.code}: {exc.message}") from None

    async def _project_data_call(self, action: str, project_id: int, args: dict[str, Any]) -> dict[str, Any]:
        """委派宿主注入的 Memory/Timeline/Assembly 共用服務；未注入回明確不可用錯誤。

        領域錯誤由宿主服務已映射為 ValueError（訊息含穩定 CODE）或 LookupError，
        分別對應 JSON-RPC -32602 / -32002；權限錯誤維持 -32003。
        """
        if self._project_data_service is None:
            raise ValueError(
                "PROJECT_DATA_SERVICE_UNAVAILABLE: this MCP endpoint has no project-memory/"
                "timeline/assembly service configured"
            )
        return await self._project_data_service(action, {**args, "project_id": project_id})

    def _negotiate_protocol_version(self, requested: Any) -> str:
        """回傳 client 要求且伺服器支援的協定版本，否則回傳伺服器最新版本。"""
        if isinstance(requested, str) and requested in self.SUPPORTED_PROTOCOL_VERSIONS:
            return requested
        return self.PROTOCOL_VERSION

    async def handle_jsonrpc(
        self, auth: McpAuthContext, payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Handle one MCP JSON-RPC 2.0 request envelope; notifications (no id) return None."""
        req_id = payload.get("id")
        method = str(payload.get("method") or "")
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

        # JSON-RPC 通知（無 id，例如 notifications/initialized）不產生回應。
        if "id" not in payload and method.startswith("notifications/"):
            return None
        try:
            if method == "ping":
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": self._negotiate_protocol_version(params.get("protocolVersion")),
                        "serverInfo": {"name": "printfilm-universal-director", "version": "1.0.0"},
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"listChanged": False},
                        },
                        "instructions": SERVER_INSTRUCTIONS,
                    },
                }
            # KNIFE-08：11 支靜態 Resources + 2 參數化模板（projects/runs snapshot）；
            # prompts 維持 Phase 1 空列表（13 支資源清單不含 prompts）。
            if method == "resources/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": self.list_resources()}}
            if method == "resources/templates/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": self.list_resource_templates()}}
            if method == "resources/read":
                uri = str(params.get("uri") or "")
                payload = await self.read_resource(auth, uri)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "application/json",
                                "text": json.dumps(payload, ensure_ascii=False),
                            }
                        ]
                    },
                }
            if method == "prompts/list":
                return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}
            if method == "tools/list":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"tools": self.list_tools(auth)},
                }
            if method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                data = await self.call_tool(auth, tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        # 規範僅定義 text/image/resource 內容區塊；資料以 text 序列化並附 structuredContent。
                        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                        "structuredContent": data,
                        "isError": False,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except McpPermissionError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32003, "message": str(exc), "data": {"code": exc.code}},
            }
        except LookupError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32002, "message": str(exc), "data": {"code": "RESOURCE_NOT_FOUND"}},
            }
        except (ProductionPipelineError, ValueError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": str(exc)},
            }
