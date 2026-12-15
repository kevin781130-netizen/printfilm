"""Project-owned character identity. Only this service writes protected metadata."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime
from io import BytesIO
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import String, cast, select, update
from starlette.concurrency import run_in_threadpool

from app.models import Project, Shot
from app.models_drama import DramaAsset, DramaProject, IDENTITY_KEY, SHEET_KEY
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument as Canvas
from app.services import private_media
from app.services.teams.access import get_team
from app.services.teams.edit_locks import validate_lock

Positive = Annotated[int, Field(gt=0, le=2147483647)]
Id = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    request_id: str = Field(min_length=1, max_length=100)
    expected_revision: int = Field(ge=0)


class Propose(Command):
    action: Literal["propose"]
    look_id: Id | None = None
    sheet_asset_id: Positive
    layout: Literal["front_left_right", "front_side_back"]
    style: str = Field(default="", max_length=500)
    appearance: str = Field(default="", max_length=2000)
    costume: str = Field(default="", max_length=2000)


class Version(Command):
    character_id: Id
    look_id: Id
    look_revision: Positive


class Lock(Version):
    action: Literal["lock"]
    confirmed: bool
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class BindCanvas(Version):
    action: Literal["bind_canvas"]
    node_id: str = Field(min_length=1, max_length=200)
    document_version: Positive


class BindShort(Version):
    action: Literal["bind_short"]
    short_project_id: Positive
    shot_id: Positive
    shot_version: Positive


Mutation = Annotated[Propose | Lock | BindCanvas | BindShort, Field(discriminator="action")]


def _digest(url, pid):
    path = private_media.resolve_private(url)
    root = private_media.PRIVATE_ROOT.resolve()
    if not path or path.resolve().parent != root / f"p{pid}" or path.is_symlink():
        raise HTTPException(422, "请使用本项目的私有三视图原图")
    try:
        with path.open("rb") as stream:
            raw = stream.read(20 * 1024 * 1024 + 1)
        if len(raw) > 20 * 1024 * 1024:
            raise ValueError
        with Image.open(BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as image:
            if image.width <= image.height or image.width * image.height > 40000000 or getattr(image, "is_animated", False):
                raise ValueError
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError) as exc:
        raise HTTPException(422, "需要一张完整、可读取的横向三视图静态图片") from exc
    return hashlib.sha256(raw).hexdigest()


async def _sheet(db, character, sheet_id):
    pid = character.project_id
    row = await db.scalar(select(DramaAsset).where(
        DramaAsset.id == sheet_id, DramaAsset.project_id == pid,
        DramaAsset.type == "material", DramaAsset.asset_type == "image",
    ).with_for_update().execution_options(populate_existing=True))
    if not row or not isinstance(row.params, dict) or not (row.url or "").startswith(f"/static/generated/p{pid}/studio_"):
        raise HTTPException(422, "母图必须是本项目的私有图片素材")
    digest = await run_in_threadpool(_digest, row.url, pid)
    return row, digest


async def _load(db, user, asset_id, *, write=False):
    query = select(DramaAsset, DramaProject).join(
        DramaProject, DramaAsset.project_id == DramaProject.id
    ).where(DramaAsset.id == asset_id, DramaAsset.type == "character", DramaProject.user_id == user.id)
    scope = (await db.execute(query.with_only_columns(DramaProject.id, DramaProject.team_id))).one_or_none()
    if not scope:
        raise HTTPException(404, "角色不存在")
    if scope.team_id is not None:
        await get_team(db, scope.team_id, user.id, lock=write)
    query = query.where(DramaProject.id == scope.id, DramaProject.team_id == scope.team_id)
    if write:
        # Follow the team -> member -> project -> asset lock ordering used by edit leases.
        await db.scalar(select(DramaProject.id).where(DramaProject.id == scope.id).with_for_update())
        query = query.with_for_update()
    pair = (await db.execute(query.execution_options(populate_existing=True))).one_or_none()
    if not pair:
        raise HTTPException(404, "角色不存在")
    asset, project = pair
    if asset.params is not None and not isinstance(asset.params, dict):
        raise HTTPException(409, "旧资产参数需要人工核对")
    state = deepcopy((asset.params or {}).get(IDENTITY_KEY))
    if IDENTITY_KEY in (asset.params or {}) and (
            not isinstance(state, dict) or not isinstance(state.get("looks"), dict)
            or not isinstance(state.get("requests"), dict) or not isinstance(state.get("bindings"), list)
            or state.get("project_id") != project.id
            or state.get("asset_id") != asset.id or state.get("schema") != 1):
        raise HTTPException(409, "身份来源不匹配")
    return asset, project, state


async def _view(db, project, state):
    if state is None:
        return {"status": "NOT_CONFIGURED", "revision": 0}
    view = {k: deepcopy(v) for k, v in state.items() if k != "requests"}
    # Keep historical approval records immutable. Derive the current lock per Look.
    view["locked_revisions"] = {
        lid: next((item["look_revision"] for item in reversed(history)
                   if item["status"] == "LOCKED"), None)
        for lid, history in view["looks"].items()
    }
    active = [b for b in view["bindings"] if not b["stale"]]
    if not active:
        return view
    canvas_version = await db.scalar(select(Canvas.document_version).where(Canvas.project_id == project.id))
    shots = {b["target"]["shot_id"] for b in active if b["target"]["kind"] == "short"}
    allowed = set()
    if shots and project.team_id is None:
        allowed = set((await db.execute(select(Shot.project_id, Shot.id, Shot.version)
                      .join(Project, Shot.project_id == Project.id)
                      .where(Shot.id.in_(shots), Project.user_id == project.user_id))).all())
    for binding in active:
        target = binding["target"]
        if target["kind"] == "canvas":
            binding["stale"] = target["document_version"] != canvas_version
        else:
            binding["stale"] = (target["project_id"], target["shot_id"], target["shot_version"]) not in allowed
    return view


async def read_identity(db, user, asset_id):
    _, project, state = await _load(db, user, asset_id)
    return await _view(db, project, state)


async def _store(db, row, key, value):
    # PostgreSQL locks the row above. Text comparison also protects SQLite,
    # whose SELECT FOR UPDATE is a no-op.
    old = row.params
    query = update(DramaAsset).where(DramaAsset.id == row.id, DramaAsset.project_id == row.project_id)
    # Use the exact stored representation, including legacy JSON spacing and escapes.
    raw = cast(DramaAsset.params, String)
    original = await db.scalar(select(raw).where(DramaAsset.id == row.id))
    if (json.loads(original) if original is not None else None) != old:
        raise HTTPException(409, "资产已变化，请刷新")
    query = query.where(raw == original)
    result = await db.execute(query.values(params={**(old or {}), key: value})
                              .execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise HTTPException(409, "资产已变化，请刷新")
    await db.refresh(row)


async def _target(db, project, asset, cmd):
    if isinstance(cmd, BindCanvas):
        canvas = await db.scalar(select(Canvas).where(Canvas.project_id == project.id)
                                 .with_for_update().execution_options(populate_existing=True))
        if not canvas or canvas.document_version != cmd.document_version:
            raise HTTPException(409, "画布版本已变化")
        nodes = [n for n in canvas.document.get("nodes", []) if n.get("id") == cmd.node_id]
        if len(nodes) != 1:
            raise HTTPException(422, "请选择唯一的画布节点")
        node = nodes[0]
        data = node.get("data", {})
        target = {"kind": "canvas", "project_id": project.id, "node_id": cmd.node_id,
                  "document_version": canvas.document_version}
        if node.get("type") == "character" and data.get("assetId") is not None:
            if type(data["assetId"]) is not int or data["assetId"] != asset.id:
                raise HTTPException(409, "角色节点已指向其他资产")
        if "productionAssetId" in data:
            aid = data["productionAssetId"]
            if not isinstance(aid, str) or not aid:
                raise HTTPException(409, "制片资产编号无效")
            record = canvas.document.get("production", {}).get("assets", {}).get(aid)
            if not record or not record.get("revision") or record["revision"] != data.get("assetRevision"):
                raise HTTPException(409, "制片资产版本已变化")
            target.update(production_asset_id=aid, asset_revision=record["revision"])
        return target
    shot = await db.scalar(select(Shot.version).join(Project, Shot.project_id == Project.id).where(
        Project.id == cmd.short_project_id, Project.user_id == project.user_id,
        Shot.id == cmd.shot_id).with_for_update())
    if not shot or project.team_id is not None:
        raise HTTPException(404, "短片镜头不存在")
    if shot != cmd.shot_version:
        raise HTTPException(409, "短片镜头版本已变化")
    return {"kind": "short", "project_id": cmd.short_project_id, "shot_id": cmd.shot_id,
            "shot_version": shot}


async def write_identity(db, user, asset_id, cmd: Mutation, *, session=None, token=None, version=None):
    asset, project, state = await _load(db, user, asset_id, write=True)
    if project.team_id is not None:
        if not session or not token or not version:
            raise HTTPException(428, "请先取得角色编辑权限")
        await validate_lock(db, project, user.id, "asset", asset.id, session, token, version)
    if state is None:
        state = dict(schema=1, project_id=project.id, asset_id=asset.id, character_id=uuid4().hex,
                     name=asset.name, revision=0, looks={}, bindings=[], requests={})
    fingerprint = hashlib.sha256(json.dumps(cmd.model_dump(), sort_keys=True).encode()).hexdigest()
    previous = state["requests"].get(cmd.request_id)
    if previous:
        if previous["digest"] != fingerprint:
            raise HTTPException(409, "请求编号已用于不同操作")
        return {**(await _view(db, project, state)), "receipt": previous["receipt"]}
    if cmd.expected_revision != state["revision"]:
        raise HTTPException(409, {"message": "角色版本冲突", "revision": state["revision"]})
    look_id = cmd.look_id or uuid4().hex
    history = state["looks"].get(look_id, [])
    if cmd.look_id and not history:
        raise HTTPException(404, "造型不存在")
    if isinstance(cmd, Version) and (cmd.character_id != state["character_id"] or cmd.look_revision != len(history)):
        raise HTTPException(409, "角色或造型版本已变化")
    now = datetime.now(UTC).isoformat()
    if isinstance(cmd, Propose):
        row, digest = await _sheet(db, asset, cmd.sheet_asset_id)
        pin = {"asset_id": asset.id, "sha256": digest}
        if row.params.get(SHEET_KEY, pin) != pin:
            raise HTTPException(409, "母图已变化或属于其他角色")
        if SHEET_KEY not in row.params:
            await _store(db, row, SHEET_KEY, pin)
        sheet = dict(asset_id=row.id, media_version="sha256:" + digest, sha256=digest,
                     layout=cmd.layout, source="private_asset")
        history.append(dict(look_revision=len(history) + 1, canonical_sheet=sheet, style=cmd.style,
                            appearance=cmd.appearance, costume=cmd.costume, status="REVIEW_REQUIRED",
                            created_by=user.id, created_at=now))
        state["looks"][look_id] = history
    else:
        item = history[-1]
        sheet = item["canonical_sheet"]
        row, digest = await _sheet(db, asset, sheet["asset_id"])
        if digest != sheet["sha256"] or row.params.get(SHEET_KEY) != {"asset_id": asset.id, "sha256": digest}:
            raise HTTPException(409, "母图版本已变化")
        if isinstance(cmd, Lock):
            if not cmd.confirmed or cmd.sha256 != digest or item["status"] != "REVIEW_REQUIRED":
                raise HTTPException(409, "请确认本版完整母图")
            item.update(status="LOCKED", locked_at=now, locked_by=user.id)
            for binding in state["bindings"]:
                if binding["look_id"] == look_id:
                    binding["stale"] = True
        else:
            if item["status"] != "LOCKED":
                raise HTTPException(409, "请先锁定造型")
            target = await _target(db, project, asset, cmd)
            for binding in state["bindings"]:
                old_target = binding["target"]
                if (old_target["kind"], old_target["project_id"], old_target.get("node_id"), old_target.get("shot_id")) == (
                    target["kind"], target["project_id"], target.get("node_id"), target.get("shot_id")
                ):
                    binding["stale"] = True
            state["bindings"].append(dict(target=target, character_id=cmd.character_id,
                look_id=look_id, look_revision=cmd.look_revision, canonical_sheet=deepcopy(sheet),
                stale=False, bound_at=now, bound_by=user.id))
    state["revision"] += 1
    receipt = dict(revision=state["revision"], look_id=look_id, look_revision=len(history))
    state["requests"][cmd.request_id] = dict(digest=fingerprint, receipt=receipt)
    await _store(db, asset, IDENTITY_KEY, state)
    return {**(await _view(db, project, state)), "receipt": receipt}
