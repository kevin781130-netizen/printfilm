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
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import String, cast, select, update
from starlette.concurrency import run_in_threadpool

from app.models import Project, Shot
from app.models_drama import DramaAsset, DramaEpisode, DramaEpisodeFragment, DramaProject, IDENTITY_KEY, SHEET_KEY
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


class BindDrama(Version):
    action: Literal["bind_drama"]
    episode_id: Positive
    fragment_id: Positive


class Unbind(Command):
    """Release one target. The superseded record stays in history."""
    action: Literal["unbind"]
    character_id: Id
    kind: Literal["canvas", "short", "drama"]
    node_id: str | None = Field(default=None, min_length=1, max_length=200)
    short_project_id: Positive | None = None
    shot_id: Positive | None = None
    fragment_id: Positive | None = None

    @model_validator(mode="after")
    def _complete(self):
        """Each kind needs exactly its own locator."""
        given = {name for name in ("node_id", "short_project_id", "shot_id", "fragment_id") if getattr(self, name) is not None}
        if given != {"canvas": {"node_id"}, "short": {"short_project_id", "shot_id"}, "drama": {"fragment_id"}}[self.kind]:
            raise ValueError("解除绑定的目标不完整")
        return self


Mutation = Annotated[Propose | Lock | BindCanvas | BindShort | BindDrama | Unbind, Field(discriminator="action")]


def binding_key(target):
    """Stable identity of a target; versions and snapshots are deliberately excluded."""
    field = {"canvas": "node_id", "short": "shot_id", "drama": "fragment_id"}[target["kind"]]
    return target["kind"], target["project_id"], target[field]


def latest_bindings(state):
    """The last record per target governs; earlier ones are history."""
    return {binding_key(b["target"]): b for b in state["bindings"]}


def locked_revision(state, look_id):
    """Newest approved revision of one Look, or None."""
    return next((item["look_revision"] for item in reversed(state["looks"].get(look_id, []))
                 if item["status"] == "LOCKED"), None)


def binding_issue(state, binding):
    """Why a stored binding may no longer be used, judged from identity data only."""
    if binding.get("unbound_at"):
        return "unbound"
    locked = locked_revision(state, binding["look_id"])
    if locked is None or locked != binding["look_revision"]:
        return "look_revised"
    return "superseded" if binding["stale"] else None


def canvas_issue(document, asset_id, target):
    """A canvas save never expires a binding; only a lost or re-pointed node does."""
    nodes = [n for n in (document or {}).get("nodes", []) if n.get("id") == target["node_id"]]
    if len(nodes) != 1:
        return "target_missing"
    data = nodes[0].get("data") or {}
    if nodes[0].get("type") == "character" and data.get("assetId") not in (None, asset_id):
        return "target_changed"
    production = data.get("productionAssetId")
    if production != target.get("production_asset_id"):
        return "target_changed"
    if production is not None:
        record = ((document.get("production") or {}).get("assets") or {}).get(production) or {}
        if record.get("revision") != target.get("asset_revision"):
            return "target_changed"
    return None


def valid_state(asset, project):
    """Deep copy of the stored identity, refusing foreign or malformed records."""
    if asset.params is not None and not isinstance(asset.params, dict):
        raise HTTPException(409, "旧资产参数需要人工核对")
    state = deepcopy((asset.params or {}).get(IDENTITY_KEY))
    if IDENTITY_KEY in (asset.params or {}) and (
            not isinstance(state, dict) or not isinstance(state.get("looks"), dict)
            or not isinstance(state.get("requests"), dict) or not isinstance(state.get("bindings"), list)
            or state.get("project_id") != project.id
            or state.get("asset_id") != asset.id or state.get("schema") != 1):
        raise HTTPException(409, "身份来源不匹配")
    return state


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


async def canonical_sheet(db, character, sheet_id, *, lock=True):
    """Read the private sheet row and hash the file on disk right now."""
    pid = character.project_id
    query = select(DramaAsset).where(
        DramaAsset.id == sheet_id, DramaAsset.project_id == pid,
        DramaAsset.type == "material", DramaAsset.asset_type == "image",
    ).execution_options(populate_existing=True)
    row = await db.scalar(query.with_for_update() if lock else query)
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
    return asset, project, valid_state(asset, project)


async def _view(db, project, state):
    if state is None:
        return {"status": "NOT_CONFIGURED", "revision": 0}
    view = {k: deepcopy(v) for k, v in state.items() if k != "requests"}
    # Keep historical approval records immutable. Derive the current lock per Look.
    view["locked_revisions"] = {lid: locked_revision(view, lid) for lid in view["looks"]}
    for binding in view["bindings"]:
        if reason := binding_issue(state, binding):
            binding.update(stale=True, stale_reason=reason)
    active = [b for b in view["bindings"] if not b["stale"]]
    kinds = {kind: {binding_key(b["target"])[2] for b in active if b["target"]["kind"] == kind}
             for kind in ("canvas", "short", "drama")}
    document = await db.scalar(select(Canvas.document).where(Canvas.project_id == project.id)) if kinds["canvas"] else None
    shots, fragments = set(), set()
    if kinds["short"] and project.team_id is None:
        shots = set((await db.execute(select(Shot.project_id, Shot.id).join(Project, Shot.project_id == Project.id)
                    .where(Shot.id.in_(kinds["short"]), Project.user_id == project.user_id))).tuples())
    if kinds["drama"]:
        fragments = set(await db.scalars(select(DramaEpisodeFragment.id).join(DramaEpisode).where(
            DramaEpisodeFragment.id.in_(kinds["drama"]), DramaEpisode.project_id == project.id)))
    for binding in active:
        target = binding["target"]
        if target["kind"] == "canvas":
            reason = canvas_issue(document, state["asset_id"], target)
        elif target["kind"] == "short":
            reason = None if (target["project_id"], target["shot_id"]) in shots else "target_missing"
        else:
            reason = None if target["fragment_id"] in fragments else "target_missing"
        if reason:
            binding.update(stale=True, stale_reason=reason)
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
    if isinstance(cmd, BindDrama):
        found = await db.scalar(select(DramaEpisodeFragment.id).join(DramaEpisode).where(
            DramaEpisodeFragment.id == cmd.fragment_id, DramaEpisode.id == cmd.episode_id,
            DramaEpisode.project_id == project.id).with_for_update(of=DramaEpisodeFragment))
        if found is None:
            raise HTTPException(404, "漫剧分镜不存在")
        return {"kind": "drama", "project_id": project.id, "episode_id": cmd.episode_id, "fragment_id": cmd.fragment_id}
    shot = await db.scalar(select(Shot.version).join(Project, Shot.project_id == Project.id).where(
        Project.id == cmd.short_project_id, Project.user_id == project.user_id,
        Shot.id == cmd.shot_id).with_for_update())
    if not shot or project.team_id is not None:
        raise HTTPException(404, "短片镜头不存在")
    if shot != cmd.shot_version:
        raise HTTPException(409, "短片镜头版本已变化")
    return {"kind": "short", "project_id": cmd.short_project_id, "shot_id": cmd.shot_id,
            "shot_version": shot}


def _unbind(state, project, cmd, user_id, now):
    """Mark the governing record of one target as released and return it."""
    if cmd.character_id != state["character_id"]:
        raise HTTPException(409, "角色或造型版本已变化")
    target = {"kind": cmd.kind, "project_id": cmd.short_project_id if cmd.kind == "short" else project.id,
              "node_id": cmd.node_id, "shot_id": cmd.shot_id, "fragment_id": cmd.fragment_id}
    binding = latest_bindings(state).get(binding_key(target))
    if binding is None or binding.get("unbound_at"):
        raise HTTPException(404, "此目标没有可解除的绑定")
    binding.update(stale=True, unbound_at=now, unbound_by=user_id)
    return binding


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
    now = datetime.now(UTC).isoformat()
    released = _unbind(state, project, cmd, user.id, now) if isinstance(cmd, Unbind) else None
    look_id = released["look_id"] if released else cmd.look_id or uuid4().hex
    history = state["looks"].get(look_id, [])
    if not released and cmd.look_id and not history:
        raise HTTPException(404, "造型不存在")
    if isinstance(cmd, Version) and (cmd.character_id != state["character_id"] or cmd.look_revision != len(history)):
        raise HTTPException(409, "角色或造型版本已变化")
    if released:
        pass
    elif isinstance(cmd, Propose):
        row, digest = await canonical_sheet(db, asset, cmd.sheet_asset_id)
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
        row, digest = await canonical_sheet(db, asset, sheet["asset_id"])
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
                if binding_key(binding["target"]) == binding_key(target):
                    binding["stale"] = True
            state["bindings"].append(dict(target=target, character_id=cmd.character_id,
                look_id=look_id, look_revision=cmd.look_revision, canonical_sheet=deepcopy(sheet),
                stale=False, bound_at=now, bound_by=user.id))
    state["revision"] += 1
    receipt = dict(revision=state["revision"], look_id=look_id,
                   look_revision=released["look_revision"] if released else len(history))
    state["requests"][cmd.request_id] = dict(digest=fingerprint, receipt=receipt)
    await _store(db, asset, IDENTITY_KEY, state)
    return {**(await _view(db, project, state)), "receipt": receipt}
