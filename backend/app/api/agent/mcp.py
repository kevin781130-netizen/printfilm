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

import logging
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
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

logger = logging.getLogger("app.api.agent.mcp")

router = APIRouter(prefix="/agent", tags=["agent-mcp"])

# 每 Token 一個漏斗令牌桶（程序內；測試可呼叫 reset）。
rate_limiter = TokenBucketRateLimiter()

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

    async def save(self, document: dict[str, Any]) -> int:
        from app.printfilm_studio.canvas.service import save as canvas_save

        project, owner = await self._project_and_owner()
        self._owner = owner
        row = await canvas_save(self._db, project, owner, document, self._version)
        self._version = int(row.document_version or 1)
        return self._version


def _build_agent_mcp_server(db: AsyncSession, allowed_projects: frozenset[int]) -> UniversalDirectorMcpServer:
    """Construct the shared MCP server with Agent canvas resolver + production service + run snapshots."""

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

    return UniversalDirectorMcpServer(
        _canvas_resolver,
        production_service=_service,
        run_snapshot_resolver=_run_snapshot,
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
    try:
        await record_agent_audit(
            db,
            agent_token_id=int(token.id),
            agent_name=token.name or f"agent-token:{token.id}",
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

    if not rate_limiter.allow(token.id):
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

    server = _build_agent_mcp_server(db, scope["allowed_project_ids"])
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
