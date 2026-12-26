"""Agent MCP endpoint — Bearer AgentServiceToken (NOT Admin JWT, NOT query params).

    POST /api/agent/mcp        JSON-RPC 2.0 (tools/list, tools/call, ...)
    GET  /api/agent/mcp        -> 405 Allow: POST

Security invariants:
- Bearer token verified by SHA-256 hash + constant-time compare, revoked/expired
  tokens fail closed (`authenticate_agent_token`).
- Project scope comes ONLY from the token's ``allowed_project_ids``; caller
  query/body can only narrow it (intersection), never widen it.
- Scopes gate writes/generations: ``write`` for mutating tools, ``generate``
  additionally required for generation tools (explicit ``allow_generate=False``
  yields JSON-RPC -32003 MCP_GENERATE_FORBIDDEN inside the shared MCP server).
- Every authenticated call is rate-limited per token and written to
  ``AgentAuditLog`` (zero plaintext tokens; sensitive keys masked).
- JSON-RPC errors are returned as HTTP 200 + standard JSON-RPC error envelope
  (MCP clients read the code/message, not HTTP status); notifications -> 202.
- Rollback: removing the two mount lines in ``app/main.py`` disables this route.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import User
from app.models_agent_mcp import AgentServiceToken
from app.printfilm_studio.mcp_server import McpAuthContext, UniversalDirectorMcpServer
from app.services.agent_mcp_auth import (
    AgentAuthError,
    AgentScopeError,
    TokenBucketRateLimiter,
    authenticate_agent_token,
    record_agent_audit,
    resolve_agent_scope,
)
from app.services.agent_token_admin import runtime_rate_limit_for_token

logger = logging.getLogger("app.api.agent.mcp")

router = APIRouter(prefix="/agent", tags=["agent-mcp"])

# 每 Token 一個漏斗令牌桶（程序內；測試可呼叫 reset）。
rate_limiter = TokenBucketRateLimiter()

# COMMERCIAL-SPRINT-1：經 agent_token_admin 簽發並登記 runtime rate 的 token，
# 在本程序內使用專屬令牌桶（capacity=per_min，refill=per_min/60s）；未登記走全域桶。
# 限制誠實邊界見 agent_token_admin 模組 docstring（無持久化 per-token 欄位）。
_dedicated_rate_limiters: dict[int, TokenBucketRateLimiter] = {}


def _limiter_for_token(token_id: int) -> TokenBucketRateLimiter:
    per_min = runtime_rate_limit_for_token(int(token_id))
    if per_min is None:
        return rate_limiter
    limiter = _dedicated_rate_limiters.get(int(token_id))
    if limiter is None:
        limiter = TokenBucketRateLimiter(
            capacity=float(per_min), refill_rate_per_second=float(per_min) / 60.0
        )
        _dedicated_rate_limiters[int(token_id)] = limiter
    return limiter


def reset_dedicated_rate_limiters() -> None:
    """Clear dedicated per-token buckets (tests/maintenance)."""
    _dedicated_rate_limiters.clear()


# FP180-S2（MCP_DEFERRED §4.1，Chief 核准 2026-12-23）：preprod plan 每次都是真 LLM
# 呼叫（timeout 120s）——宿主側 per-project 限流，沿用既有 TokenBucketRateLimiter
# （per-key 桶、不加依賴）。容量 3 burst／每分鐘回補 1：保守防 MCP 高頻觸發計費暴衝。
_PREPROD_PLAN_LIMITER_CAPACITY = 3.0
_PREPROD_PLAN_LIMITER_REFILL = 1.0 / 60.0
_preprod_plan_rate_limiter = TokenBucketRateLimiter(
    capacity=_PREPROD_PLAN_LIMITER_CAPACITY,
    refill_rate_per_second=_PREPROD_PLAN_LIMITER_REFILL,
)


def reset_preprod_plan_rate_limiter() -> None:
    """測試鉤子：重建 per-project 限流器（與 reset_dedicated_rate_limiters 同模式）。"""
    global _preprod_plan_rate_limiter
    _preprod_plan_rate_limiter = TokenBucketRateLimiter(
        capacity=_PREPROD_PLAN_LIMITER_CAPACITY,
        refill_rate_per_second=_PREPROD_PLAN_LIMITER_REFILL,
    )

_RECOGNIZED_SCOPES = frozenset({"read", "write", "generate"})


def _rpc_error(req_id: Any, code: int, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


class _AgentCanvasPort:
    """DB-backed canvas port where the Operator is the Project Owner.

    The AgentServiceToken's project list is the authorization boundary
    (enforced before this port is ever constructed per-tool by the shared
    MCP server); the owner is used only as the canvas persistence identity
    and, for generation, remains the billing owner inside production_dispatch.
    """

    def __init__(self, db: AsyncSession, project_id: int):
        self._db = db
        self._project_id = int(project_id)
        self._owner: User | None = None
        self._doc: dict[str, Any] | None = None
        self._version: int = 0

    async def _project_and_owner(self):
        from app.models_drama import DramaProject

        project = await self._db.get(DramaProject, self._project_id, populate_existing=True)
        if project is None:
            raise ValueError(f"PROJECT_NOT_FOUND: project {self._project_id} does not exist")
        owner = await self._db.get(User, project.user_id, populate_existing=True)
        if owner is None:
            raise ValueError(f"PROJECT_OWNER_NOT_FOUND: project {self._project_id} has no owner user")
        return project, owner

    async def load(self) -> tuple[dict[str, Any], int]:
        from app.printfilm_studio.canvas.service import get_or_create

        project, owner = await self._project_and_owner()
        self._owner = owner
        row = await get_or_create(self._db, project, owner)
        self._doc = dict(row.document or {})
        self._version = int(row.document_version or 1)
        return self._doc, self._version

    async def save(self, document: dict[str, Any], *, trusted_first_frame_write: bool = False) -> int:
        from app.printfilm_studio.canvas.service import save as canvas_save

        project, owner = await self._project_and_owner()
        self._owner = owner
        row = await canvas_save(
            self._db, project, owner, document, self._version, trusted_first_frame_write=trusted_first_frame_write
        )
        self._version = int(row.document_version or 1)
        return self._version


def _assembly_render_preprod_gate(args: dict[str, Any]) -> None:
    """G5：MCP assembly_render 送審成片閘門（與 REST assemble-episode 同源）。

    總鏡長必須 >= 181 秒（``check_preprod_total_length``）；時長來源優先
    ``shots``（args 或 kwargs），否則由 ``plan.video_segments`` 的
    ``duration_ms`` 導出。缺失／非法／NaN／inf／<=0 皆 fail-closed 拒止，
    絕不呼叫 render。**無任何跳過旗標**：``render_mp4``（頂層或 kwargs）不屬於
    renderer 簽名、也不代表「不產 MP4」，一律忽略、不影響閘門。
    raise ValueError 帶穩定 CODE，由 _project_data 外層轉 -32602。
    """
    from app.services.preprod_budget import (
        MIN_TOTAL_SHOT_LENGTH_SEC,
        PreprodBudgetError,
        check_preprod_total_length,
        total_shot_length_sec,
    )

    kwargs = args.get("kwargs") if isinstance(args.get("kwargs"), dict) else {}
    # render_mp4 不屬 renderer 簽名，絕不作跳過旗標（見 docstring）。
    shots = args.get("shots")
    if shots is None:
        shots = kwargs.get("shots")
    if shots is None:
        plan = args.get("plan")
        segments = plan.get("video_segments") if isinstance(plan, dict) else None
        if isinstance(segments, list) and segments:
            derived: list[dict[str, Any]] = []
            for seg in segments:
                if not isinstance(seg, dict) or not isinstance(
                    seg.get("duration_ms"), (int, float)
                ) or isinstance(seg.get("duration_ms"), bool):
                    raise ValueError(
                        "PREPROD_TOTAL_LENGTH_INVALID: plan video segment "
                        "duration_ms missing or invalid"
                    )
                derived.append({"duration_sec": float(seg["duration_ms"]) / 1000.0})
            shots = derived
    if not isinstance(shots, list) or not shots:
        raise ValueError(
            "PREPROD_TOTAL_LENGTH_INVALID: assembly_render requires shots "
            "with duration/duration_sec (fail-closed)"
        )
    try:
        if check_preprod_total_length(shots):
            return
        total = total_shot_length_sec(shots)
    except PreprodBudgetError as exc:
        raise ValueError(f"PREPROD_TOTAL_LENGTH_INVALID: {exc}") from None
    raise ValueError(
        f"PREPROD_TOTAL_LENGTH_INSUFFICIENT: total shot length {round(total, 2)}s "
        f"< preprod threshold {MIN_TOTAL_SHOT_LENGTH_SEC}s (fail-closed)"
    )


def _build_agent_mcp_server(
    db: AsyncSession,
    allowed_projects: frozenset[int],
    *,
    actor_id: int | None = None,
    allow_generate: Any = None,
) -> UniversalDirectorMcpServer:
    """Construct the shared MCP server with Agent canvas resolver + production service + run snapshots.

    ``actor_id`` is the authenticated token id recorded as created_by/updated_by
    by the COMMERCIAL-SPRINT-1 project-data service below. ``allow_generate``
    is the token-derived generate flag (never from args); FP3-C2 handlers use
    it via ``require_generate_scope`` so ``None``/legacy semantics never pass.
    """

    async def _canvas_resolver(project_id: int):
        return _AgentCanvasPort(db, project_id)

    async def _owner_for(project_id: int) -> User:
        from app.models_drama import DramaProject

        project = await db.get(DramaProject, int(project_id), populate_existing=True)
        if project is None:
            raise ValueError(f"PROJECT_NOT_FOUND: project {project_id} does not exist")
        owner = await db.get(User, project.user_id, populate_existing=True)
        if owner is None:
            raise ValueError(f"PROJECT_OWNER_NOT_FOUND: project {project_id} has no owner user")
        return owner

    async def _service(action: str, args: dict[str, Any]) -> dict[str, Any]:
        """正式派發／取消／重試／狀態；Operator = Project Owner（計費主體同源，與 REST 一致）。"""
        from app.printfilm_studio import production_lifecycle as lifecycle
        from app.printfilm_studio.production_dispatch import dispatch_production_video

        operator = await _owner_for(int(args["project_id"]))
        common = {"operator": operator, "project_id": int(args["project_id"]), "shot_id": str(args["shot_id"])}
        binding = {
            "model_id": str(args.get("model_id") or ""),
            "expected_previs_sha256": str(args.get("expected_previs_sha256") or ""),
            "expected_storyboard_revision": args.get("expected_storyboard_revision"),
            "expected_first_frame_sha256": (str(args["expected_first_frame_sha256"]) if args.get("expected_first_frame_sha256") else None),
            "resolution": str(args.get("resolution") or "480p"),
            "aspect_ratio": str(args.get("aspect_ratio") or "16:9"),
            "generate_audio": bool(args.get("generate_audio") or False),
            "client_request_id": args.get("client_request_id"),
        }
        task_id = str(args["task_id"]) if args.get("task_id") else None
        try:
            if action == "status":
                return await lifecycle.get_task_status(db, task_id=task_id, **common)
            if action == "dispatch":
                result = await dispatch_production_video(db, **common, **binding)
            elif action == "retry":
                result = await lifecycle.retry_production_video(
                    db, **common, **binding,
                    retry_of=str(args["retry_of"]) if args.get("retry_of") else None,
                )
            elif action == "cancel":
                result = await lifecycle.cancel_production_video(db, task_id=task_id, **common)
            else:
                raise ValueError(f"UNKNOWN_PRODUCTION_ACTION: {action}")
            await db.commit()
            return result
        except Exception:
            await db.rollback()
            raise

    async def _run_snapshot(run_id: str) -> dict[str, Any]:
        """TaskRun snapshot resolver with token project-set enforcement (KNIFE-08)."""
        from app.models_tasks import TaskRun
        from app.printfilm_studio.mcp_server import McpPermissionError

        raw = run_id[5:] if run_id.startswith("task-") else run_id
        try:
            task_pk = int(raw)
        except ValueError:
            raise LookupError(f"RUN_NOT_FOUND: {run_id}") from None
        task = await db.get(TaskRun, task_pk)
        if task is None:
            raise LookupError(f"RUN_NOT_FOUND: {run_id}")
        owner_project_id = task.drama_project_id if task.drama_project_id is not None else task.project_id
        if owner_project_id is None or int(owner_project_id) not in allowed_projects:
            raise McpPermissionError(
                "MCP_PROJECT_FORBIDDEN",
                f"run {run_id!r} is outside the agent token scope",
            )
        now = datetime.now(UTC).isoformat()

        def _iso(value: Any) -> Any:
            return value.isoformat() if hasattr(value, "isoformat") else value

        return {
            "uri": f"filmprint://runs/{run_id}/snapshot",
            "run_id": run_id,
            "task_id": int(task.id),
            "domain": task.domain,
            "task_type": task.task_type,
            "status": task.status,
            "provider_status": task.provider_status,
            "error_code": task.error_code,
            "error_message": str(task.error_message)[:500] if task.error_message else None,
            "project_id": int(owner_project_id),
            "shot_id": task.shot_id,
            "created_at": _iso(task.created_at),
            "updated_at": _iso(task.updated_at),
            "generated_at": now,
            "evidence_as_of": now,
        }

    async def _project_data(action: str, args: dict[str, Any]) -> dict[str, Any]:
        """COMMERCIAL-SPRINT-1 共用服務：Memory/Timeline/Assembly（與既有服務同一 DB 交易邊界）。

        Upsert 語意：未帶 expected_version＝建立（已存在回 DUPLICATE）；帶了＝以該版本
        部分更新（過期回 VERSION_CONFLICT）。寫入成功即 commit；任一失敗 rollback 並映射為
        含穩定 CODE 的 ValueError（→ -32602）或 LookupError（→ -32002），維持 HTTP 200 信封。
        """
        from copy import deepcopy

        from app.printfilm_studio.mcp_server import McpPermissionError
        from app.services import project_memory as pm
        from app.services import studio_assembly as sa
        from app.services import timeline_v3 as tl

        pid = int(args["project_id"])

        def _iso(value: Any) -> Any:
            return value.isoformat() if hasattr(value, "isoformat") else value

        def _bible_out(row: Any) -> dict[str, Any]:
            return {
                "id": row.id, "project_id": row.project_id, "character_key": row.character_key,
                "display_name": row.display_name,
                "appearance_anchors": deepcopy(row.appearance_anchors or {}),
                "personality_traits": deepcopy(row.personality_traits or []),
                "default_costume": row.default_costume or "",
                "invariants": deepcopy(row.invariants or []), "notes": row.notes or "",
                "drama_asset_id": row.drama_asset_id, "version": int(row.version),
                "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at),
            }

        def _recap_out(row: Any) -> dict[str, Any]:
            return {
                "id": row.id, "project_id": row.project_id, "episode_no": int(row.episode_no),
                "title": row.title or "", "summary": row.summary or "",
                "key_events": deepcopy(row.key_events or []),
                "open_threads": deepcopy(row.open_threads or []),
                "story_state": deepcopy(row.story_state or {}),
                "drama_episode_id": row.drama_episode_id, "version": int(row.version),
                "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at),
            }

        def _lock_out(row: Any) -> dict[str, Any]:
            return {
                "id": row.id, "project_id": row.project_id,
                "character_a_key": row.character_a_key, "character_b_key": row.character_b_key,
                "relation_status": row.relation_status or "",
                "address_rules": deepcopy(row.address_rules or {}),
                "evolution_note": row.evolution_note or "", "version": int(row.version),
                "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at),
            }

        def _cut_out(row: Any) -> dict[str, Any]:
            return {
                "id": row.id, "project_id": row.project_id, "name": row.name,
                "title": row.title or "", "description": row.description or "",
                "version": int(row.version),
                "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at),
            }

        def _clip_out(row: Any) -> dict[str, Any]:
            return {
                "id": row.id, "cut_id": row.cut_id, "track_kind": row.track_kind,
                "track_index": int(row.track_index), "media_ref": row.media_ref or "",
                "shot_ref": row.shot_ref or "", "clip_ref": row.clip_ref or "",
                "source_version": row.source_version or "",
                "source_in_ms": int(row.source_in_ms), "source_out_ms": int(row.source_out_ms),
                "duration_ms": int(row.duration_ms), "timeline_start_ms": int(row.timeline_start_ms),
                "timeline_end_ms": int(row.timeline_end_ms),
                "transition": row.transition or "cut",
                "transition_duration_ms": int(row.transition_duration_ms),
                "label": row.label or "", "enabled": bool(row.enabled),
                "properties": deepcopy(row.properties or {}),
                "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at),
            }

        try:
            if action == "memory_get_context":
                return await pm.build_memory_context(
                    db, pid,
                    up_to_episode_no=args.get("up_to_episode_no"),
                    character_keys=args.get("character_keys"),
                )

            if action == "memory_upsert_character_bible":
                key = str(args["character_key"])
                existing = await pm.get_character_bible(db, pid, key)
                expected = args.get("expected_version")
                if expected is not None:
                    if existing is None:
                        raise pm.ProjectMemoryNotFoundError(
                            f"character bible {key!r} not found in project {pid}"
                        )
                    kwargs = {
                        f: args[f]
                        for f in ("display_name", "appearance_anchors", "personality_traits",
                                  "default_costume", "invariants", "notes")
                        if f in args
                    }
                    if "drama_asset_id" in args:  # explicit null unlinks the asset reference
                        kwargs["drama_asset_id"] = args["drama_asset_id"]
                    row = await pm.update_character_bible(
                        db, pid, key, expected_version=expected, actor_id=actor_id,
                        change_note=str(args.get("change_note") or ""), **kwargs,
                    )
                    created = False
                else:
                    if existing is not None:
                        raise pm.ProjectMemoryDuplicateError(
                            f"character bible {key!r} already exists; retry with its expected_version"
                        )
                    row = await pm.create_character_bible(
                        db, pid, character_key=key,
                        display_name=args.get("display_name"),
                        appearance_anchors=args.get("appearance_anchors"),
                        personality_traits=args.get("personality_traits"),
                        default_costume=str(args.get("default_costume") or ""),
                        invariants=args.get("invariants"), notes=str(args.get("notes") or ""),
                        drama_asset_id=args.get("drama_asset_id"), actor_id=actor_id,
                    )
                    created = True
                await db.commit()
                await db.refresh(row)  # onupdate 欄位在 flush 後過期，序列化前重新整理
                return {"character_bible": _bible_out(row), "version": int(row.version), "created": created}

            if action == "memory_upsert_episode_recap":
                episode_no = args["episode_no"]
                existing = await pm.get_episode_recap(db, pid, episode_no)
                expected = args.get("expected_version")
                if expected is not None:
                    if existing is None:
                        raise pm.ProjectMemoryNotFoundError(
                            f"episode recap {episode_no} not found in project {pid}"
                        )
                    kwargs = {
                        f: args[f]
                        for f in ("title", "summary", "key_events", "open_threads", "story_state")
                        if f in args
                    }
                    if "drama_episode_id" in args:
                        kwargs["drama_episode_id"] = args["drama_episode_id"]
                    row = await pm.update_episode_recap(
                        db, pid, episode_no, expected_version=expected, actor_id=actor_id, **kwargs
                    )
                    created = False
                else:
                    if existing is not None:
                        raise pm.ProjectMemoryDuplicateError(
                            f"episode recap {episode_no} already exists; retry with its expected_version"
                        )
                    row = await pm.create_episode_recap(
                        db, pid, episode_no=episode_no, summary=args.get("summary"),
                        title=str(args.get("title") or ""), key_events=args.get("key_events"),
                        open_threads=args.get("open_threads"), story_state=args.get("story_state"),
                        drama_episode_id=args.get("drama_episode_id"), actor_id=actor_id,
                    )
                    created = True
                await db.commit()
                await db.refresh(row)
                return {"episode_recap": _recap_out(row), "version": int(row.version), "created": created}

            if action == "memory_upsert_relationship_lock":
                a_key, b_key = str(args["character_a_key"]), str(args["character_b_key"])
                existing = await pm.get_relationship_lock(db, pid, a_key, b_key)
                expected = args.get("expected_version")
                if expected is not None:
                    if existing is None:
                        raise pm.ProjectMemoryNotFoundError(
                            f"relationship lock ({a_key!r}, {b_key!r}) not found in project {pid}"
                        )
                    kwargs = {
                        f: args[f]
                        for f in ("relation_status", "address_rules", "evolution_note")
                        if f in args
                    }
                    row = await pm.update_relationship_lock(
                        db, pid, a_key, b_key, expected_version=expected, actor_id=actor_id, **kwargs
                    )
                    created = False
                else:
                    if existing is not None:
                        raise pm.ProjectMemoryDuplicateError(
                            "relationship lock already exists; retry with its expected_version"
                        )
                    row = await pm.create_relationship_lock(
                        db, pid, character_a_key=a_key, character_b_key=b_key,
                        relation_status=args.get("relation_status"),
                        address_rules=args.get("address_rules"),
                        evolution_note=str(args.get("evolution_note") or ""), actor_id=actor_id,
                    )
                    created = True
                await db.commit()
                await db.refresh(row)
                return {"relationship_lock": _lock_out(row), "version": int(row.version), "created": created}

            if action == "timeline_create_cut":
                row = await tl.create_timeline_cut(
                    db, pid, name=str(args["name"]), title=str(args.get("title") or ""),
                    description=str(args.get("description") or ""), actor_id=actor_id,
                )
                await db.commit()
                await db.refresh(row)
                return {"cut": _cut_out(row), "version": int(row.version)}

            if action == "timeline_add_clip":
                clip = await tl.create_timeline_clip(
                    db, pid, str(args["cut_name"]), expected_version=args["expected_version"],
                    track_kind=args["track_kind"], track_index=args.get("track_index", 1),
                    media_ref=str(args.get("media_ref") or ""), shot_ref=str(args.get("shot_ref") or ""),
                    clip_ref=str(args.get("clip_ref") or ""),
                    source_version=str(args.get("source_version") or ""),
                    source_in_ms=args["source_in_ms"], source_out_ms=args["source_out_ms"],
                    timeline_start_ms=args["timeline_start_ms"],
                    transition=str(args.get("transition") or "cut"),
                    transition_duration_ms=args.get("transition_duration_ms", 0),
                    label=str(args.get("label") or ""),
                    enabled=args.get("enabled", True),  # raw: service enforces a real bool
                    properties=args.get("properties"), actor_id=actor_id,
                )
                await db.commit()
                await db.refresh(clip)
                cut = await tl.get_timeline_cut(db, pid, str(args["cut_name"]))
                return {"clip": _clip_out(clip), "cut_version": int(cut.version) if cut else None}

            if action == "timeline_pin_cut":
                pin = await tl.pin_timeline_cut(
                    db, pid, str(args["cut_name"]), expected_version=args["expected_version"],
                    label=str(args.get("label") or ""), actor_id=actor_id,
                )
                await db.commit()
                return {
                    "pin_id": int(pin.id), "digest": pin.digest, "cut_name": pin.cut_name,
                    "cut_version": int(pin.cut_version),
                    "clip_count": int((pin.manifest or {}).get("clip_count") or 0),
                }

            if action == "assembly_build_plan":
                plan = await sa.StudioAssemblyService().plan_for_pin(
                    db, pid, int(args["pin_id"]), domain=str(args.get("domain") or "studio")
                )
                return {**plan.to_dict(), "digest": plan.digest}

            # W296：Drama 劇本讀寫與角色三視圖請求（project_data_service 統一入口）。
            if action == "drama_get_script":
                return await _drama_get_script(db, pid)

            if action == "drama_update_script":
                return await _drama_update_script(db, pid, args, actor_id)

            if action == "drama_request_character_turnaround":
                return await _drama_request_character_turnaround(db, pid, args)

            if action == "longstory_dispatch":
                from app.services.h3_comfy_executor import H3ComfyExecutor
                ex = H3ComfyExecutor()
                return ex.dispatch_segment(
                    str(args["project_id"]), int(args["episode_no"]), int(args["segment_index"]),
                    str(args.get("prompt", "")), refs=args.get("refs"),
                    subject_definitions=args.get("subject_definitions"),
                    add_source_as_reference=args.get("add_source_as_reference"),
                )
            if action == "longstory_status":
                from app.services.h3_comfy_executor import H3ComfyExecutor
                ex = H3ComfyExecutor()
                return ex.get_segment_status(
                    str(args["project_id"]), int(args["episode_no"]), int(args["segment_index"]),
                )
            if action == "longstory_retake":
                from app.services.h3_comfy_executor import H3ComfyExecutor
                ex = H3ComfyExecutor()
                return ex.retake_segment(
                    str(args["project_id"]), int(args["episode_no"]), int(args["segment_index"]),
                )
            if action == "shot_resolve_identity":
                from app.services.shot_identity_service import ShotIdentityService
                svc = ShotIdentityService()
                result = svc.resolve(args.get("project", {}), args.get("shot", {}))
                return {
                    "refs": [
                        {"character_id": r.character_id, "name": r.name, "image_path": r.image_path}
                        for r in result.refs
                    ],
                    "missing_character_ids": result.missing_character_ids,
                    "bound_subjects": result.bound_subjects,
                }
            if action == "evaluate_identity_qc":
                from app.services.identity_qc_service import IdentityQcService
                svc = IdentityQcService()
                result = svc.evaluate_identity(
                    str(args["reference_image_path"]), str(args["candidate_image_path"]),
                    face_threshold=float(args.get("face_threshold", 0.72)),
                    costume_threshold=float(args.get("costume_threshold", 0.68)),
                )
                return {
                    "face_score": result.face_score,
                    "costume_score": result.costume_score,
                    "passed": result.passed,
                    "verdict": result.verdict,
                }
            if action == "assembly_render":
                _assembly_render_preprod_gate(args)
                from app.services.ffmpeg_plan_compiler import render_assembly_plan_with_ffmpeg
                return render_assembly_plan_with_ffmpeg(
                    args["plan"], args["output_path"], **args.get("kwargs", {})
                )
            # ---- FP180-S2（MCP_DEFERRED §2.1/§2.2）：A7 preprod 重進兩分支 ----
            if action == "preprod_plan":
                # 階段一：只生成計畫（**不寫庫**）；與 REST 同源（复用 production_routes.
                # _plan_with_default_llm：injectable LLM 路由＋穩定錯誤碼＋asyncio.to_thread）。
                # 入口驗證先於限流：驗證失敗不扣限流額度、也不呼叫 LLM（fail-closed）。
                from app.printfilm_studio.production_routes import _plan_with_default_llm
                from app.services.idea_to_preprod import FORMATS, MAX_TARGET, MIN_TOTAL_SEC
                idea = args.get("idea")
                if not isinstance(idea, str) or not 1 <= len(idea) <= 4000:
                    raise ValueError("INVALID_IDEA: idea must be a string of 1-4000 characters")
                if not idea.strip():
                    raise ValueError("INVALID_IDEA: idea must not be blank")
                idea = idea.strip()
                fmt = args.get("format")
                if not isinstance(fmt, str) or fmt not in FORMATS:
                    raise ValueError(f"FORMAT_UNSUPPORTED: format {fmt!r} must be one of {FORMATS}")
                if args.get("target_total_sec") is not None:
                    target = args["target_total_sec"]
                    if (isinstance(target, bool) or not isinstance(target, int)
                            or not MIN_TOTAL_SEC <= target <= MAX_TARGET):
                        raise ValueError(
                            f"TARGET_OUT_OF_RANGE: target_total_sec must be an int in "
                            f"[{MIN_TOTAL_SEC}, {MAX_TARGET}]")
                else:
                    target = MIN_TOTAL_SEC
                # 宿主側 per-project 限流（§4.1）：plan 每次真 LLM 呼叫，防計費暴衝。
                # key 以 project_id 隔離，跨專案互不扣額度。
                if not _preprod_plan_rate_limiter.allow(f"preprod_plan:{pid}"):
                    raise ValueError(
                        "PREPROD_PLAN_RATE_LIMITED: per-project rate limit exceeded for "
                        f"preprod plan (project {pid}); retry later")
                return await _plan_with_default_llm(idea, fmt, target)
            if action == "preprod_commit":
                # 階段二：以 plan 寫入專案（前製規劃＋分鏡＋角色，走既有
                # write_plan_to_project_async，同一專案不建重複模型）。冪等：第二次
                # commit → PREPROD_PLAN_ALREADY_EXISTS（service 語意，本層不吞不改形）。
                # confirm 嚴格 True 已由 mcp_server dispatch gate 攔下（本函式不再驗）。
                from app.models_drama import DramaProject
                from app.services.idea_to_preprod import write_plan_to_project_async
                project = await db.get(DramaProject, pid, populate_existing=True)
                if project is None:
                    raise LookupError(f"PROJECT_NOT_FOUND: project {pid} does not exist")
                if "plan" not in args or not isinstance(args["plan"], dict) or not args["plan"]:
                    raise ValueError("MISSING_REQUIRED_ARGUMENT: plan is required for preprod_commit")
                episode_name = str(args.get("episode_name") or "第 1 集")
                try:
                    result = await write_plan_to_project_async(
                        project, args["plan"], session=db, episode_name=episode_name,
                        source="mcp:preprod_commit",
                    )
                except IntegrityError:
                    # 僅 preprod_commit 的並發寫入衝突映射為 PREPROD_CONFLICT（REST 409
                    # 同語意）；其他工具的 IntegrityError 不在此映射。
                    await db.rollback()
                    raise ValueError(
                        "PREPROD_CONFLICT: concurrent write conflict; "
                        "retry after re-fetching the plan"
                    ) from None
                return {
                    "status": "committed",
                    "script_id": result["script"].id,
                    "total_sec": result["total_sec"],
                }

            # ---- FP-2（W2473／S2）：唯讀工具薄包裝（後端既有 service，不重複業務邏輯）----
            if action == "drama_get_turnaround_status":
                # 三視圖狀態：委 CharacterTurnaroundService.get_turnaround_status（ComfyUI
                # history＋spec）；無圖絕不宣稱 completed；未知 task 維持 pending。
                # 輸出過濾：image_paths 僅保留檔名（ComfyUI 端若回全路徑，不外洩本機目錄
                # 結構）；error 字串（可能含內部 URL）不通過 MCP 輸出。
                from pathlib import PurePosixPath

                from app.services.character_turnaround_service import (
                    CharacterTurnaroundService,
                    _find_spec_by_task_id,
                )
                task_id = str(args["task_id"])
                # P2-1（IDOR）：task_id 必須綁定 project_id。spec 屬於他專案時，
                # 回與「未知 task」完全相同的 pending／空列表，不呼叫 service、
                # 不回顯他專案資訊（service 會逐 prompt_id 查 ComfyUI 並洩檔名）。
                # 磁碟查 spec 與 service 內同步 httpx.get 皆移出 event loop。
                spec = await asyncio.to_thread(_find_spec_by_task_id, task_id)
                if spec is not None and spec.project_id != pid:
                    return {"project_id": pid, "task_id": task_id,
                            "status": "pending", "image_paths": []}
                status = await asyncio.to_thread(
                    CharacterTurnaroundService().get_turnaround_status, task_id)
                image_paths: list[str] = []
                for raw in status.get("image_paths") or []:
                    name = PurePosixPath(str(raw).replace("\\", "/").rstrip("/")).name
                    if name and name not in (".", ".."):
                        image_paths.append(name)
                return {"project_id": pid,
                        "task_id": str(status.get("task_id", task_id)),
                        "status": str(status.get("status", "pending")),
                        "image_paths": image_paths}

            if action == "timeline_get_cut":
                # A6 timeline 契約讀取：cut＋clips（時長／轉場／軌道位置）。
                cut_name = str(args["cut_name"])
                cut = await tl.get_timeline_cut(db, pid, cut_name)
                if cut is None:
                    raise LookupError(
                        f"TIMELINE_CUT_NOT_FOUND: cut {cut_name!r} not found in project {pid}")
                clips = await tl.list_timeline_clips(db, pid, cut_name)
                return {"project_id": pid, "cut": _cut_out(cut),
                        "clips": [_clip_out(c) for c in clips]}

            if action == "timeline_list_cuts":
                cuts = await tl.list_timeline_cuts(db, pid)
                return {"project_id": pid, "cuts": [_cut_out(c) for c in cuts]}

            if action == "get_phase_estimate":
                # 預算／預估引用：委 billing estimate_phase_fen（與 REST /api/tools/estimate
                # 同源計費）；只估算、絕不提交任務。
                from app.models import Project
                from app.services.billing.estimates import estimate_phase_fen
                phase = str(args["phase"])
                project = await db.get(Project, pid, populate_existing=True)
                if project is None:
                    raise LookupError(f"PROJECT_NOT_FOUND: project {pid} does not exist")
                fen = estimate_phase_fen(project, phase)
                return {"project_id": pid, "phase": phase, "estimate_fen": int(fen),
                        "estimate_yuan": round(int(fen) / 100, 2)}

            if action == "mv_audio_timeline_plan":
                # MV 音訊／節拍：純計算 plan_audio_driven_layout（DB-free）；
                # scenes 為 dict 清單（未知欄位由 service 拒止）。
                from dataclasses import asdict

                from app.services.audio_driven_timeline import (
                    AudioDrivenBuildOptions,
                    plan_audio_driven_layout,
                )
                scenes = args["scenes"]
                if not isinstance(scenes, list):
                    raise ValueError("INVALID_SCENES: scenes must be a list of scene objects")
                opts_kwargs: dict[str, Any] = {}
                if args.get("wpm_fallback") is not None:
                    opts_kwargs["wpm_fallback"] = float(args["wpm_fallback"])
                if args.get("scene_gap_ms") is not None:
                    opts_kwargs["scene_gap_ms"] = int(args["scene_gap_ms"])
                options = AudioDrivenBuildOptions(**opts_kwargs) if opts_kwargs else None
                plan = plan_audio_driven_layout(scenes, options)
                return {"project_id": pid, "scene_count": plan.scene_count,
                        "total_duration_ms": int(plan.total_duration_ms),
                        "scene_layouts": [asdict(lay) for lay in plan.scene_layouts]}

            # ---- G6（FP）：MV／對嘴唯讀工具（純 CPU；不寫庫、不生成、不碰 GPU/ComfyUI。
            # 歌聲對嘴與 VACE GATED NOT RUN）。錯誤映射仿 FP3-C2：ValueError 帶 .code，
            # 外層 _project_data 以「CODE: message」單次前綴轉出；LipsyncError(ValueError,
            # .code) 直接 propagates 由外層映射。----
            def _g6_bad(code: str, msg: str) -> ValueError:
                err = ValueError(msg)
                err.code = code  # type: ignore[attr-defined]
                return err

            if action == "mv_plan_shots":
                import math

                from app.services import mv_preproduction_service as _mvp

                def _g6_num(name: Any, default: Any = None, *, gt: float | None = None,
                            le: float | None = None) -> Any:
                    v = args.get(name, default) if isinstance(args, dict) else default
                    if v is None:
                        return None
                    if isinstance(v, bool) or not isinstance(v, (int, float)):
                        raise _g6_bad(f"INVALID_{str(name).upper()}",
                                      f"{name} must be a number")
                    fv = float(v)
                    if not math.isfinite(fv):
                        raise _g6_bad(f"INVALID_{str(name).upper()}", f"{name} must be finite")
                    if (gt is not None and fv <= gt) or (le is not None and fv > le):
                        raise _g6_bad(f"INVALID_{str(name).upper()}", f"{name} out of range")
                    return fv

                duration_sec = _g6_num("duration_sec", gt=0, le=24 * 3600)
                bpm = _g6_num("bpm", gt=0, le=1000)
                if duration_sec is None:
                    raise _g6_bad("MISSING_REQUIRED_ARGUMENT", "duration_sec is required")
                if bpm is None:
                    raise _g6_bad("MISSING_REQUIRED_ARGUMENT", "bpm is required")
                lyrics = args.get("lyrics") or []
                character_ids = args.get("character_ids") or []
                if not isinstance(lyrics, list) or not isinstance(character_ids, list):
                    raise _g6_bad("INVALID_ARGUMENT", "lyrics/character_ids must be lists")
                if len(lyrics) > 512 or len(character_ids) > 512:
                    raise _g6_bad("INVALID_ARGUMENT", "lyrics/character_ids too many")
                if any(not isinstance(s, str) or len(s) > 4096 for s in lyrics) or \
                        any(not isinstance(s, str) or len(s) > 4096 for s in character_ids):
                    raise _g6_bad("INVALID_ARGUMENT", "string item invalid or too long")
                rms_curve = args.get("rms_curve")
                if rms_curve is not None:
                    if not isinstance(rms_curve, list) or len(rms_curve) > 200000 or \
                            any(isinstance(x, bool) or not isinstance(x, (int, float))
                                or not math.isfinite(float(x)) for x in rms_curve):
                        raise _g6_bad("INVALID_RMS_CURVE",
                                      "rms_curve must be a list of finite numbers (<=200000)")
                frame_ms = args.get("frame_ms", 100)
                threshold = args.get("threshold", 0.05)
                if isinstance(frame_ms, bool) or not isinstance(frame_ms, int) \
                        or not (1 <= frame_ms <= 10000):
                    raise _g6_bad("INVALID_ARGUMENT", "frame_ms must be int in [1,10000]")
                threshold = _g6_num("threshold", 0.05, gt=None, le=1)
                if threshold is None or threshold < 0:
                    raise _g6_bad("INVALID_ARGUMENT", "threshold must be in [0,1]")
                vocal = _mvp.detect_vocal_segments(rms_curve or [], frame_ms, threshold)
                cues = _mvp.align_lyrics_no_overlap(lyrics, vocal["vocal"], duration_sec)
                if _mvp.estimated_shot_count(duration_sec, bpm) > _mvp.MAX_ESTIMATED_SHOTS:
                    # R2 (P2-1)：產出前即拒（MCP INVALID_ARGUMENT）。
                    raise _g6_bad(
                        "INVALID_ARGUMENT",
                        f"TOO_MANY_SHOTS: estimated shots exceed cap "
                        f"{_mvp.MAX_ESTIMATED_SHOTS}")
                plan = _mvp.plan_mv_shots(duration_sec, bpm, cues,
                                          vocal["vocal"], character_ids)
                return {"project_id": pid, **plan,
                        "vocal_segments": vocal["vocal"], "lyric_cues": cues}

            if action == "lipsync_build_schedule":
                import math
                from dataclasses import asdict

                from app.services import lipsync_schedule as _lsp

                scene = args.get("scene")
                if not isinstance(scene, dict):
                    raise _g6_bad("INVALID_SCENE", "scene must be an object")
                shot_id = scene.get("shot_id")
                if shot_id is None or isinstance(shot_id, bool) \
                        or not isinstance(shot_id, (str, int)):
                    raise _g6_bad("INVALID_SCENE", "shot_id must be str or int")
                duration_ms = scene.get("duration_ms")
                if isinstance(duration_ms, bool) or not isinstance(duration_ms, (int, float)) \
                        or not math.isfinite(float(duration_ms)) or float(duration_ms) <= 0:
                    raise _g6_bad("INVALID_SCENE",
                                  "duration_ms must be a finite number > 0")
                dialogues_raw = scene.get("dialogues") or []
                if not isinstance(dialogues_raw, list) or len(dialogues_raw) > 512:
                    raise _g6_bad("INVALID_SCENE", "dialogues must be a list (<=512)")

                def _g6_opt_num(d: dict, name: str, *, default: Any = None,
                                minimum: float | None = None) -> Any:
                    v = d.get(name, default)
                    if v is None:
                        return None
                    if isinstance(v, bool) or not isinstance(v, (int, float)) \
                            or not math.isfinite(float(v)):
                        raise _g6_bad("INVALID_SCENE", f"{name} must be a finite number")
                    fv = float(v)
                    if minimum is not None and fv < minimum:
                        raise _g6_bad("INVALID_SCENE", f"{name} must be >= {minimum}")
                    return fv

                dialogues = []
                for d in dialogues_raw:
                    if not isinstance(d, dict):
                        raise _g6_bad("INVALID_SCENE", "each dialogue must be an object")
                    speaker = d.get("speaker_id")
                    text = d.get("text")
                    if not isinstance(speaker, str) or not speaker or len(speaker) > 4096 \
                            or not isinstance(text, str) or not text or len(text) > 4096:
                        raise _g6_bad("INVALID_SCENE",
                                      "dialogue speaker_id/text required (<=4096 chars)")
                    s_ms = _g6_opt_num(d, "start_ms", minimum=0)
                    e_ms = _g6_opt_num(d, "end_ms", minimum=0)
                    if s_ms is None or e_ms is None:
                        raise _g6_bad("INVALID_SCENE", "dialogue start_ms/end_ms required")
                    d_shot = d.get("shot_id", shot_id)
                    if isinstance(d_shot, bool) or not isinstance(d_shot, (str, int)):
                        raise _g6_bad("INVALID_SCENE", "dialogue shot_id must be str or int")
                    sub_text = d.get("subtitle_text")
                    if sub_text is not None and (not isinstance(sub_text, str)
                                                 or len(sub_text) > 4096):
                        raise _g6_bad("INVALID_SCENE", "subtitle_text invalid or too long")
                    dialogues.append(_lsp.DialogueLine(
                        shot_id=d_shot, speaker_id=speaker, text=text,
                        start_ms=s_ms, end_ms=e_ms, subtitle_text=sub_text,
                        subtitle_start_ms=_g6_opt_num(d, "subtitle_start_ms", minimum=0),
                        subtitle_end_ms=_g6_opt_num(d, "subtitle_end_ms", minimum=0)))
                track = scene.get("audio_track_id")
                if track is not None and (not isinstance(track, str) or len(track) > 4096):
                    raise _g6_bad("INVALID_SCENE", "audio_track_id must be a string (<=4096)")
                plan_scene = _lsp.ScenePlan(
                    shot_id=shot_id, duration_ms=float(duration_ms),
                    audio_start_ms=_g6_opt_num(scene, "audio_start_ms", default=0.0, minimum=0),
                    audio_end_ms=_g6_opt_num(scene, "audio_end_ms", minimum=0),
                    audio_track_id=track, dialogues=tuple(dialogues),
                    offset_ms=_g6_opt_num(scene, "offset_ms", default=0.0, minimum=0))
                kw: dict[str, Any] = {}
                tol = args.get("tolerance_ms")
                if tol is not None:
                    if isinstance(tol, bool) or not isinstance(tol, (int, float)) \
                            or not math.isfinite(float(tol)) or not (0 <= float(tol) <= 60000):
                        raise _g6_bad("INVALID_ARGUMENT", "tolerance_ms must be in [0,60000]")
                    kw["tolerance_ms"] = float(tol)
                # LipsyncError(ValueError, .code) propagates → outer maps "CODE: message".
                schedule = _lsp.build_schedule(plan_scene, **kw)
                return {"project_id": pid,
                        "entries": [asdict(e) for e in schedule.entries],
                        "restrictions": [asdict(r) for r in schedule.restrictions],
                        "tolerance_ms": schedule.tolerance_ms}

            # ---- FP3-C2：確認卡＋生成排程（MCP 路徑永遠不能核准：只 request/status/
            # 入列 pending；approve/簽發 token 只能由人類走 REST。核准後的一次性 token
            # 由 service 驗證；本處絕不呼叫 approve_card、不讀 args 內的 approver/now。----
            if action in (
                "confirm_card_request",
                "confirm_card_status",
                "generation_schedule_create",
                "generation_schedule_list",
            ):
                if not isinstance(db, AsyncSession):
                    # 宿主未注入可執行確認卡/排程的 AsyncSession（例如假 DB）→ fail-closed。
                    raise ValueError(f"UNKNOWN_PROJECT_DATA_ACTION: {action}")
                from sqlalchemy.exc import SQLAlchemyError as _SQLError

                from app.services import confirmation_card as _cc
                from app.services import generation_schedule as _gs

                try:
                    if action == "confirm_card_request":
                        return await _cc.request_card(
                            db,
                            project_id=pid,
                            operation=args["operation"],
                            payload=args["payload"],
                            expires_in_sec=args.get("expires_in_sec", 900),
                            idempotency_key=args.get("idempotency_key"),
                        )
                    if action == "confirm_card_status":
                        return await _cc.get_card_status(
                            db, project_id=pid, card_id=args["card_id"]
                        )
                    if action == "generation_schedule_create":
                        # 顯式 generate scope（僅 True 放行）取自 token context，非 args；
                        # confirm 嚴格 True 由 mcp_server 與 service 雙層檢查。
                        _cc.require_generate_scope(allow_generate)
                        return await _gs.create_schedule(
                            db,
                            project_id=pid,
                            schedule=args["schedule"],
                            approval_token=args["approval_token"],
                            confirm=args.get("confirm"),
                            allow_generate=allow_generate,
                        )
                    return await _gs.list_schedules(
                        db, project_id=pid, status=args.get("status")
                    )
                except (_cc.ConfirmationCardError, _gs.GenerationScheduleError) as exc:
                    # service 以穩定 CODE 標示（CODE: message）；剝下前綴並以 .code 傳遞，
                    # 外層 except ValueError 會以「CODE: message」單次前綴轉出，不洩漏細節。
                    _, _, msg = str(exc).partition(": ")
                    err = ValueError(msg)
                    err.code = exc.code  # type: ignore[attr-defined]
                    raise err from None
                except _SQLError:
                    await db.rollback()
                    err = ValueError("confirmation card / schedule service unavailable")
                    err.code = "INTERNAL_ERROR"  # type: ignore[attr-defined]
                    raise err from None

            raise ValueError(f"UNKNOWN_PROJECT_DATA_ACTION: {action}")
        except McpPermissionError:
            await db.rollback()
            raise
        except (pm.ProjectMemoryNotFoundError, tl.TimelineNotFoundError,
                sa.AssemblyPinNotFoundError) as exc:
            await db.rollback()
            raise LookupError(f"{getattr(exc, 'code', 'NOT_FOUND')}: {exc}") from None
        except (pm.ProjectMemoryVersionConflictError, tl.TimelineVersionConflictError,
                pm.ProjectMemoryDuplicateError, tl.TimelineDuplicateError,
                sa.AssemblyIntegrityError) as exc:
            await db.rollback()
            raise ValueError(f"{exc.code}: {exc}") from None
        except ValueError as exc:  # domain validation errors (pm/tl/sa are ValueError subclasses)
            await db.rollback()
            raise ValueError(f"{getattr(exc, 'code', 'VALIDATION_ERROR')}: {exc}") from None
        except Exception:
            await db.rollback()
            raise

    # ------------------------------------------------------------------
    # W296：Drama 劇本讀寫與角色三視圖請求（由 _project_data 分發）。
    # ------------------------------------------------------------------

    async def _drama_get_script(db: AsyncSession, project_id: int) -> dict[str, Any]:
        """讀取專案既有 Drama 劇本 5 欄位（read scope）。"""
        from app.models_drama import DramaProject, DramaScript

        project = await db.get(DramaProject, project_id, populate_existing=True)
        if project is None:
            raise LookupError(f"DRAMA_PROJECT_NOT_FOUND: project {project_id} does not exist")
        script = await db.scalar(
            select(DramaScript).where(DramaScript.project_id == project_id)
        )
        if script is None:
            raise LookupError(f"DRAMA_SCRIPT_NOT_FOUND: project {project_id} has no script")
        params = dict(script.params or {})
        return {
            "project_id": project_id,
            "name": script.name,
            "source": script.source,
            "summary": script.summary,
            "episode_content": script.episode_content,
            "image_style_id": params.get("image_style_id", ""),
        }

    async def _drama_update_script(
        db: AsyncSession, project_id: int, args: dict[str, Any], actor_id: int | None
    ) -> dict[str, Any]:
        """更新專案 Drama 劇本 5 欄位並寫回（write scope；agent_audit_log 由端點層統一寫入）。"""
        from app.models_drama import DramaProject, DramaScript

        project = await db.get(DramaProject, project_id, populate_existing=True)
        if project is None:
            raise LookupError(f"DRAMA_PROJECT_NOT_FOUND: project {project_id} does not exist")
        script = await db.scalar(
            select(DramaScript).where(DramaScript.project_id == project_id)
        )
        if script is None:
            script = DramaScript(project_id=project_id)
            db.add(script)
            await db.flush()

        if "name" in args and args["name"] is not None:
            script.name = str(args["name"])
        if "source" in args and args["source"] is not None:
            script.source = str(args["source"])
        if "summary" in args and args["summary"] is not None:
            script.summary = args["summary"]
        if "episode_content" in args and args["episode_content"] is not None:
            script.episode_content = args["episode_content"]
        if "image_style_id" in args and args["image_style_id"] is not None:
            params = dict(script.params or {})
            params["image_style_id"] = str(args["image_style_id"])
            script.params = params
            pparams = dict(project.params or {})
            pparams["image_style_id"] = str(args["image_style_id"])
            project.params = pparams

        await db.commit()
        await db.refresh(script)
        params = dict(script.params or {})
        return {
            "project_id": project_id,
            "name": script.name,
            "source": script.source,
            "summary": script.summary,
            "episode_content": script.episode_content,
            "image_style_id": params.get("image_style_id", ""),
        }

    async def _drama_request_character_turnaround(
        db: AsyncSession, project_id: int, args: dict[str, Any]
    ) -> dict[str, Any]:
        """三視圖請求（FP-G2 R2，方案 B）：MCP 只回 ``approval_required``，不觸發生成。

        generate 閘門（``require_generate_scope``，僅顯式 True 放行）通過後，只做
        專案/資產解析與 IDOR 檢查，回傳需人類核准的指引（建立確認卡的參數）。
        **絕不**呼叫 ``CharacterTurnaroundService``、不碰 ComfyUI/GPU：只有人類
        在確認卡核准並經 REST（consume token）才可實際提交（FP_3_DESIGN §2）。
        """
        from app.services import confirmation_card as _cc

        _cc.require_generate_scope(allow_generate)
        from app.models_drama import DramaAsset, DramaProject

        project = await db.get(DramaProject, project_id, populate_existing=True)
        if project is None:
            raise LookupError(f"DRAMA_PROJECT_NOT_FOUND: project {project_id} does not exist")

        asset_id = args.get("asset_id")
        character_name = args.get("character_name")
        style_prompt = str(args.get("style_prompt") or "")
        views = args.get("views") or ["front", "side", "back"]
        if not isinstance(views, list):
            views = ["front", "side", "back"]

        if asset_id is not None:
            asset = await db.get(DramaAsset, int(asset_id), populate_existing=True)
            if asset is None or int(asset.project_id) != project_id:
                raise LookupError(
                    f"DRAMA_ASSET_NOT_FOUND: asset {asset_id} not found in project {project_id}"
                )
            resolved_name = asset.name or f"asset-{asset_id}"
            character_id = int(asset_id)
        elif character_name:
            resolved_name = str(character_name)
            # 無 asset 時以名稱穩定衍生 character_id（與 REST payload 綁定鍵一致）。
            import hashlib

            character_id = int(hashlib.sha256(resolved_name.encode()).hexdigest()[:8], 16)
        else:
            raise ValueError("MISSING_ARGUMENT: asset_id or character_name is required")

        payload = {
            "character_id": character_id,
            "prompt": style_prompt or resolved_name,
            "costume_version": str(args.get("costume_version") or "v1"),
            "views": list(views),
            # 與 REST consume 雜湊鍵一致：seed 影響生成結果，卡片須綁定。
            "seed": args.get("seed"),
        }
        turnaround_spec: dict[str, Any] = {
            "project_id": project_id,
            "asset_id": int(asset_id) if asset_id is not None else None,
            "character_id": character_id,
            "character_name": resolved_name,
            "style_prompt": style_prompt,
            "views": list(views),
            "status": "approval_required",
            "task_id": None,
            "note": "需人類在確認卡核准後才可生成；MCP 不直接觸發 ComfyUI/GPU。",
        }
        return {
            "status": "approval_required",
            "turnaround_spec": turnaround_spec,
            "confirmation_card_request": {
                "operation": "generation_schedule",
                "payload": payload,
                "next": (
                    "人類核准確認卡取得 approval_token 後，以 REST "
                    "POST /api/drama/projects/{project_id}/turnaround/request 提交"
                ),
            },
        }

    return UniversalDirectorMcpServer(
        _canvas_resolver,
        production_service=_service,
        run_snapshot_resolver=_run_snapshot,
        project_data_service=_project_data,
    )


async def _audit(
    db: AsyncSession,
    token: AgentServiceToken,
    *,
    method: str,
    tool: str,
    project_id: int | None,
    decision: str,
    error_code: str | None,
    summary: dict[str, Any],
) -> None:
    """寫入審計並提交；失敗只回滾審計本身，不影響已完成的業務呼叫。"""
    # 業務呼叫失敗時的 rollback 會使 token 列過期；先由 __dict__ 快照 id/name 避免惰性載入。
    token_id = token.__dict__.get("id")
    token_name = token.__dict__.get("name")
    try:
        await record_agent_audit(
            db,
            agent_token_id=int(token_id if token_id is not None else token.id),
            agent_name=token_name or f"agent-token:{token_id if token_id is not None else token.id}",
            method=method,
            tool_or_resource=tool,
            project_id=project_id,
            decision=decision,
            error_code=error_code,
            estimated_cost_fen=0,
            billing_owner_id=None,
            request_summary=summary,
        )
        await db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("agent MCP audit write failed (method=%s)", method)
        await db.rollback()


@router.get("/mcp", summary="Agent MCP endpoint does not support GET")
async def agent_mcp_get() -> Response:
    return JSONResponse(
        status_code=405,
        headers={"Allow": "POST"},
        content=_rpc_error(None, -32601, "Method not allowed: use POST for JSON-RPC MCP requests"),
    )


@router.post(
    "/mcp",
    summary="MCP JSON-RPC 2.0 endpoint (Agent Bearer token)",
    description=(
        "Authorization: Bearer <AgentServiceToken>. Project scope is derived only from the "
        "token's allowed_project_ids; token scopes (read/write/generate) gate mutating and "
        "generation tools. JSON-RPC errors return HTTP 200 with an error envelope; "
        "notifications return 202 with no body."
    ),
)
async def agent_mcp_jsonrpc(request: Request, db: AsyncSession = Depends(get_db)) -> Any:
    # 認證失敗統一以 HTTP 200 + JSON-RPC error envelope 回覆（DSH 0.3.0-rc.2 相容）；
    # 服務層以單一錯誤訊息處理缺失／未知／吊銷／過期，避免憑證探測差異。
    try:
        token = await authenticate_agent_token(db, request.headers.get("authorization"))
    except AgentAuthError as exc:
        return _rpc_error(None, exc.code, exc.message, {"code": "AGENT_TOKEN_INVALID"})

    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        payload = None
    if not isinstance(payload, dict):
        await _audit(db, token, method="", tool="", project_id=None, decision="deny", error_code="PARSE_ERROR", summary={"parse_error": True})
        return _rpc_error(None, -32700, "Parse error: body must be a JSON-RPC object")

    req_id = payload.get("id")
    method = str(payload.get("method") or "")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
    tool_name = str(params.get("name") or "") if method == "tools/call" else ""
    raw_project_id = arguments.get("project_id", params.get("project_id"))
    try:
        project_id = int(raw_project_id) if raw_project_id is not None else None
    except (TypeError, ValueError):
        project_id = None
    if project_id is None and method == "resources/read":
        # projects/{id}/snapshot 的專案歸屬由 URI 決定，納入 scope 交集與稽核。
        uri_match = re.fullmatch(r"filmprint://projects/(\d+)/snapshot", str(params.get("uri") or ""))
        if uri_match:
            project_id = int(uri_match.group(1))

    summary: dict[str, Any] = {"method": method, "tool": tool_name, "project_id": project_id, "params_keys": sorted(params.keys())}

    if payload.get("jsonrpc") != "2.0":
        await _audit(db, token, method=method, tool=tool_name, project_id=project_id, decision="deny", error_code="INVALID_REQUEST", summary=summary)
        return _rpc_error(req_id, -32600, "Invalid Request: jsonrpc must be \"2.0\"")

    if not _limiter_for_token(int(token.id)).allow(token.id):
        await _audit(db, token, method=method, tool=tool_name, project_id=project_id, decision="deny", error_code="RATE_LIMITED", summary=summary)
        return _rpc_error(req_id, -32029, "Rate limit exceeded for this agent token", {"code": "RATE_LIMITED"})

    scopes = {str(s) for s in token.scopes} if isinstance(token.scopes, list) else set()
    if not (scopes & _RECOGNIZED_SCOPES):
        await _audit(db, token, method=method, tool=tool_name, project_id=project_id, decision="deny", error_code="AGENT_SCOPE_REQUIRED", summary=summary)
        return _rpc_error(req_id, -32003, "Agent token has no recognized scopes (read/write/generate)", {"code": "AGENT_SCOPE_REQUIRED"})

    # Scope 唯一來源為 token 本身（永遠不讀 query/body 的 allow_write 自述旗標）；
    # 專案交集收窄：caller 只能縮小 token 授予範圍，永不擴張。
    try:
        scope = resolve_agent_scope(token, requested_project_id=project_id)
    except AgentScopeError as exc:
        await _audit(db, token, method=method, tool=tool_name, project_id=project_id, decision="deny", error_code="AGENT_SCOPE_DENIED", summary=summary)
        return _rpc_error(req_id, exc.code, exc.message, {"code": "AGENT_SCOPE_DENIED"})

    auth = McpAuthContext(
        principal_id=f"agent-token:{token.id}",
        allowed_project_ids=scope["allowed_project_ids"],
        allow_write=bool(scope["allow_write"] or scope["allow_generate"]),
        allow_generate=None if scope["allow_generate"] else False,
    )

    server = _build_agent_mcp_server(
        db, scope["allowed_project_ids"], actor_id=int(token.id),
        allow_generate=scope["allow_generate"],
    )
    try:
        result = await server.handle_jsonrpc(auth, payload)
    except Exception as exc:  # noqa: BLE001 — 不回傳堆疊／連線字串
        logger.exception("agent MCP handler error: %s", type(exc).__name__)
        await _audit(db, token, method=method, tool=tool_name, project_id=project_id, decision="deny", error_code="INTERNAL_ERROR", summary=summary)
        return _rpc_error(req_id, -32603, f"Internal MCP server error ({type(exc).__name__})")

    if result is None:  # 通知（無 id）→ 202 無 body
        await _audit(db, token, method=method, tool=tool_name, project_id=project_id, decision="allow", error_code=None, summary=summary)
        return Response(status_code=202)

    if isinstance(result.get("error"), dict):
        err_code = str((result["error"].get("data") or {}).get("code") or result["error"].get("code"))
        await _audit(db, token, method=method, tool=tool_name, project_id=project_id, decision="deny", error_code=err_code, summary=summary)
        return result  # HTTP 200 + JSON-RPC error envelope（規範要求）

    await _audit(db, token, method=method, tool=tool_name, project_id=project_id, decision="allow", error_code=None, summary=summary)
    return result
