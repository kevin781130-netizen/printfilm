"""UNI-06 MCP Server HTTP endpoint — admin-authenticated JSON-RPC 2.0 transport.

Exposes the UniversalDirectorMcpServer over a single POST endpoint:
    POST /api/admin/mcp

Security invariants:
- Admin authentication required via existing get_current_admin dependency.
- Read-only by default (`allow_write=false`); write tools require explicit `allow_write=true`.
- Project-scoped authorization: pass `project_id` query parameter to grant access ONLY to
  that specific project (empty scope by default for non-project discovery tools).
- Credentials and DB connection details are never leaked in responses or errors.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_admin
from app.models import User
from app.printfilm_studio.mcp_server import (
    McpAuthContext,
    UniversalDirectorMcpServer,
)

logger = logging.getLogger("app.api.admin.mcp")

router = APIRouter()


class McpJsonRpcRequest(BaseModel):
    """Single MCP JSON-RPC 2.0 request envelope."""

    jsonrpc: str = Field(default="2.0", pattern=r"^2\.0$")
    id: int | str | None = None
    method: str = Field(..., min_length=1, max_length=128)
    params: dict[str, Any] | None = None


class _DbCanvasPort:
    """Adapts PrintFilm's DB-backed canvas service to the CanvasPort protocol."""

    def __init__(self, db: AsyncSession, project_id: int, user: User):
        self._db = db
        self._project_id = project_id
        self._user = user
        self._doc: dict[str, Any] | None = None
        self._version: int = 0

    async def load(self) -> tuple[dict[str, Any], int]:
        from app.printfilm_studio.canvas.service import get_or_create, get_project

        project = await get_project(self._db, self._project_id, self._user)
        row = await get_or_create(self._db, project, self._user)
        self._doc = dict(row.document or {})
        self._version = int(row.document_version or 1)
        return self._doc, self._version

    async def save(self, document: dict[str, Any], *, trusted_first_frame_write: bool = False) -> int:
        from app.printfilm_studio.canvas.service import get_project, save as canvas_save

        project = await get_project(self._db, self._project_id, self._user)
        row = await canvas_save(
            self._db, project, self._user, document, self._version, trusted_first_frame_write=trusted_first_frame_write
        )
        self._version = int(row.document_version or 1)
        return self._version


def _build_mcp_server(db: AsyncSession, user: User) -> UniversalDirectorMcpServer:
    """Construct the MCP server with a DB-backed canvas resolver and the shared production dispatcher."""

    async def _canvas_resolver(project_id: int):
        return _DbCanvasPort(db, project_id, user)

    async def _service(action: str, args: dict[str, Any]) -> dict[str, Any]:
        """Operator = 此端點的已認證使用者（Admin 不會因角色自動取得專案權限或成為計費主體）。"""
        from app.printfilm_studio import production_lifecycle as lifecycle
        from app.printfilm_studio.production_dispatch import dispatch_production_video

        common = {"operator": user, "project_id": int(args["project_id"]), "shot_id": str(args["shot_id"])}
        binding = {
            "model_id": str(args.get("model_id") or ""), "expected_previs_sha256": str(args.get("expected_previs_sha256") or ""),
            "expected_storyboard_revision": args.get("expected_storyboard_revision"),
            "expected_first_frame_sha256": (str(args["expected_first_frame_sha256"]) if args.get("expected_first_frame_sha256") else None),
            "resolution": str(args.get("resolution") or "480p"), "aspect_ratio": str(args.get("aspect_ratio") or "16:9"),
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
                if binding.get("expected_first_frame_sha256"):
                    # production_lifecycle.retry_production_video 尚不接受首幀綁定（不在 S5 白名單）→ 明確拒絕而非 TypeError。
                    from app.printfilm_studio.production_dispatch import ProductionDispatchError

                    raise ProductionDispatchError(
                        "RETRY_FIRST_FRAME_UNSUPPORTED", "retry of a shot with a first frame is not wired yet (production_lifecycle)", 422
                    )
                binding = {k: v for k, v in binding.items() if k != "expected_first_frame_sha256"}
                result = await lifecycle.retry_production_video(
                    db, **common, **binding, retry_of=str(args["retry_of"]) if args.get("retry_of") else None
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

    return UniversalDirectorMcpServer(_canvas_resolver, production_service=_service)


@router.post(
    "/mcp",
    summary="MCP JSON-RPC 2.0 endpoint (Universal Director)",
    description=(
        "Admin-authenticated MCP transport. Send initialize, tools/list, or tools/call "
        "requests. Defaults to read-only and empty project scope; pass project_id for "
        "project-scoped operations and allow_write=true for mutating tools."
    ),
)
async def admin_mcp_jsonrpc(
    body: McpJsonRpcRequest,
    allow_write: bool = Query(default=False, description="Enable write-permitted MCP tools"),
    project_id: int | None = Query(
        default=None, ge=1, description="Explicit project ID scope for project-scoped tools"
    ),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> Any:
    allowed_projects = frozenset({project_id}) if project_id is not None else frozenset()
    auth = McpAuthContext(
        principal_id=f"admin:{_admin.id}",
        allowed_project_ids=allowed_projects,
        allow_write=allow_write,
    )

    server = _build_mcp_server(db, _admin)
    payload: dict[str, Any] = {
        "jsonrpc": body.jsonrpc,
        "method": body.method,
    }
    if body.params is not None:
        payload["params"] = body.params
    if body.id is not None:
        payload["id"] = body.id

    try:
        result = await server.handle_jsonrpc(auth, payload)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("MCP JSON-RPC handler error: %s", type(exc).__name__)
        error = {"code": -32603, "message": f"Internal MCP server error ({type(exc).__name__})"}
        return JSONResponse(status_code=500, content={"jsonrpc": "2.0", "id": body.id, "error": error, "detail": error})

    if result is None:
        # JSON-RPC 通知：依 MCP Streamable HTTP 規範回 202 且無 body。
        return Response(status_code=202)

    if "error" in result and isinstance(result["error"], dict):
        code = result["error"].get("code", -32603)
        http_status = 403 if code == -32003 else 400 if code in (-32601, -32602) else 500
        # 正式 MCP Client 需要標準 JSON-RPC error 信封才讀得到錯誤內容；保留 detail 以相容既有呼叫端。
        return JSONResponse(status_code=http_status, content={"jsonrpc": "2.0", "id": body.id, "error": result["error"], "detail": result["error"]})

    return result
