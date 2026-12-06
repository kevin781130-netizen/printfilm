"""UNI-06 MCP Server HTTP endpoint — admin-authenticated JSON-RPC 2.0 transport.

Exposes the UniversalDirectorMcpServer over a single POST endpoint:
    POST /api/admin/mcp

Authentication reuses the existing admin session/JWT mechanism (get_current_admin).
The MCP server defaults to read-only; write tools require an explicit
`allow_write=true` query parameter AND admin authentication.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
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
    method: str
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

    async def save(self, document: dict[str, Any]) -> int:
        from app.printfilm_studio.canvas.service import get_or_create, get_project, save as canvas_save

        project = await get_project(self._db, self._project_id, self._user)
        row = await canvas_save(self._db, project, self._user, document, self._version)
        self._version = int(row.document_version or 1)
        return self._version


def _build_mcp_server(db: AsyncSession, user: User) -> UniversalDirectorMcpServer:
    """Construct the MCP server with a DB-backed canvas resolver."""

    async def _canvas_resolver(project_id: int):
        return _DbCanvasPort(db, project_id, user)

    return UniversalDirectorMcpServer(_canvas_resolver)


@router.post(
    "/mcp",
    summary="MCP JSON-RPC 2.0 endpoint (Universal Director)",
    description=(
        "Admin-authenticated MCP transport. Send initialize, tools/list, or tools/call "
        "requests. Defaults to read-only; pass allow_write=true for mutating tools."
    ),
)
async def admin_mcp_jsonrpc(
    body: McpJsonRpcRequest,
    allow_write: bool = Query(default=False, description="Enable write-permitted MCP tools"),
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(get_current_admin),
):
    auth = McpAuthContext(
        principal_id=f"admin:{_admin.id}",
        allowed_project_ids=frozenset(range(1, 2**31)),  # admin has access to all projects
        allow_write=allow_write,
    )

    server = _build_mcp_server(db, _admin)
    payload: dict[str, Any] = {"method": body.method}
    if body.params is not None:
        payload["params"] = body.params
    if body.id is not None:
        payload["id"] = body.id

    try:
        result = await server.handle_jsonrpc(auth, payload)
    except Exception as exc:  # noqa: BLE001
        logger.exception("MCP JSON-RPC handler error")
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if "error" in result and isinstance(result["error"], dict):
        code = result["error"].get("code", -32603)
        # Map MCP error codes to HTTP status for proper REST semantics.
        http_status = 403 if code == -32003 else 400 if code in (-32601, -32602) else 500
        raise HTTPException(status_code=http_status, detail=result["error"])

    return result.get("result", result)