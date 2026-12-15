"""三个工作台共用的角色母版解析器：由绑定找到锁定造型，重新核对权限、版本与文件摘要。

身份只从 DramaAsset 的身份元数据读取；这里不保存第二份身份，只产出随任务固定的引用清单。
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import String, cast, select, text
from sqlalchemy.orm import selectinload

from app.database import AsyncSessionLocal
from app.models import Project
from app.models_drama import IDENTITY_KEY, SHEET_KEY, DramaAsset, DramaEpisode, DramaEpisodeFragment, DramaProject
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument as Canvas
from app.models_tasks import TaskEvent, TaskRun

logger = logging.getLogger(__name__)
PAYLOAD_KEY = "identity_references"
_MESSAGES = {
    "look_revised": "角色「{name}」的造型已有新锁定版，此处仍引用 R{rev}，请更新绑定后再生成",
    "superseded": "角色「{name}」的绑定已被取代，请重新绑定后再生成",
    "unbound": "角色「{name}」的绑定已解除，请重新提交生成",
    "target_changed": "角色「{name}」绑定的画布节点已指向其他角色或制片资产版本，请重新绑定",
}


class IdentityReferenceError(ValueError):
    """角色母版无法可靠进入生成请求；code 供接口与审计使用。"""

    def __init__(self, code: str, message: str, refs: list[dict] | None = None):
        super().__init__(message)
        self.code, self.refs = code, refs or []


def placeholder(ref: dict) -> str:
    """任务快照内的稳定占位；真正的短效签名网址只在发送请求时产生，不落库。"""
    return f"identity-sheet:{ref['sheet_asset_id']}:{ref['sha256']}"


async def authorize(db, user_id: int, project_id: int) -> DramaProject:
    """项目所有者、画布协作成员或有效团队成员才可使用该项目的角色母版。"""
    from app.printfilm_studio.sharing import CanvasMember
    from app.services.teams.access import get_team

    project = await db.get(DramaProject, project_id, populate_existing=True)
    if project is not None:
        if project.user_id == user_id:
            return project
        if project.team_id is not None:
            try:
                await get_team(db, project.team_id, user_id)
                return project
            except HTTPException:
                pass
        elif await db.scalar(select(CanvasMember.id).where(
                CanvasMember.project_id == project_id, CanvasMember.user_id == user_id)):
            return project
    raise IdentityReferenceError("IDENTITY_FORBIDDEN", "没有权限使用该项目的角色母版")


async def _targets(db, task) -> tuple[list[tuple[tuple, dict]], int | None, dict | None]:
    """把任务对应到绑定目标，越靠前越优先；返回（目标，漫剧项目，画布文档）。"""
    payload = task.payload or {}
    pid = task.drama_project_id
    if task.domain == "studio" and pid and task.task_type in {"tool_image", "tool_video"}:
        # 主图拼接与详情排版只用本机 FFmpeg，不调用任何模型
        if payload.get("tool_id") == "ecom" and payload.get("pack") != "卖点海报":
            return [], pid, None
        sid, node = (payload.get("production") or {}).get("shot_id"), payload.get("identity_node_id") or payload.get("node_id")
        if not sid and not node:
            return [], pid, None
        document = await db.scalar(select(Canvas.document).where(Canvas.project_id == pid)) or {}
        if sid:
            shot = ((document.get("production") or {}).get("shots") or {}).get(sid) or {}
            nodes = [f"video:{sid}", f"shot:{sid}", f"director3d:{sid}", *(f"asset:{aid}" for aid in shot.get("asset_ids") or [])]
        else:
            nodes = [node, *(e.get("source") for e in document.get("edges") or [] if e.get("target") == node)]
        return [(("canvas", pid, name), {}) for name in dict.fromkeys(nodes) if name], pid, document
    if task.domain == "drama" and task.task_type == "fragment_video" and pid:
        fragment = task.fragment_id or next(iter(payload.get("fragment_ids") or []), None)
        return ([(("drama", pid, int(fragment)), {})] if fragment else []), pid, None
    if task.domain == "kepu" and task.project_id and task.task_type in {"project_pipeline", "shot_regen_image", "shot_regen_video"}:
        from app.services.kepu_stages import normalize_kepu_pipeline_phase, shot_image_ready, shot_video_ready

        project = await db.scalar(select(Project).where(Project.id == task.project_id, Project.user_id == task.requested_by)
                                  .options(selectinload(Project.shots)))
        if project is None:
            return [], None, None
        shots = [s for s in project.shots if s.id == task.shot_id]
        if task.task_type == "project_pipeline":
            phase = normalize_kepu_pipeline_phase(str(payload.get("phase") or "script"), project)
            ready = {"assets": shot_image_ready, "videos": shot_video_ready}.get(phase)
            shots = [s for s in project.shots if ready and not ready(s)]
        return [(("short", project.id, s.id), {"shot_id": s.id, "shot_no": s.shot_no}) for s in shots], None, None
    return [], pid, None


async def _characters(db, user_id: int, project_id: int | None):
    """候选角色：画布与漫剧限本项目；短片限本人个人空间。"""
    query = select(DramaAsset, DramaProject).join(DramaProject, DramaAsset.project_id == DramaProject.id).where(
        DramaAsset.type == "character", cast(DramaAsset.params, String).contains(IDENTITY_KEY, autoescape=True))
    if project_id is None:
        query = query.where(DramaProject.user_id == user_id, DramaProject.team_id.is_(None))
    else:
        query = query.where(DramaProject.id == project_id)
    return (await db.execute(query.order_by(DramaAsset.id).execution_options(populate_existing=True))).all()


async def _check(db, asset, state, binding, document=None) -> tuple[dict, object]:
    """核对一笔绑定：造型仍为锁定最新版、目标未改指、母版文件摘要一致。"""
    from app.services.drama.character_identity import binding_issue, canonical_sheet, canvas_issue

    reason = binding_issue(state, binding)
    if reason is None and document is not None:
        reason = canvas_issue(document, asset.id, binding["target"])
        # 产线派发的节点由制片资料推导，画布尚未摆放该节点不影响身份
        reason = None if reason == "target_missing" else reason
    name = state.get("name") or asset.name or f"#{asset.id}"
    if reason:
        raise IdentityReferenceError("IDENTITY_" + reason.upper(), _MESSAGES[reason].format(name=name, rev=binding["look_revision"]))
    look = state["looks"][binding["look_id"]][binding["look_revision"] - 1]
    sheet = look["canonical_sheet"]
    try:
        row, digest = await canonical_sheet(db, asset, sheet["asset_id"], lock=False)
    except HTTPException as exc:
        raise IdentityReferenceError("IDENTITY_SHEET_UNREADABLE", f"角色「{name}」的母版无法读取：{exc.detail}") from exc
    pin = {"asset_id": asset.id, "sha256": digest}
    if digest != sheet["sha256"] or binding["canonical_sheet"].get("sha256") != digest or row.params.get(SHEET_KEY) != pin:
        raise IdentityReferenceError("IDENTITY_SHEET_MISMATCH", f"角色「{name}」的母版文件与锁定版本的 SHA256 不符，已停止生成")
    return {"character_id": state["character_id"], "character_asset_id": asset.id, "name": name,
            "look_id": binding["look_id"], "look_revision": binding["look_revision"],
            "sheet_asset_id": sheet["asset_id"], "sha256": digest, "layout": sheet["layout"],
            "role": "reference_image", "target": dict(binding["target"])}, row


async def resolve(db, task) -> list[dict]:
    """列出任务应使用的角色母版。同一角色在多个相关节点有绑定时，取最靠近生成目标的一笔。"""
    from app.services.drama.character_identity import latest_bindings, valid_state

    targets, pid, document = await _targets(db, task)
    if not targets:
        return []
    refs, seen, allowed = [], set(), pid is None
    for asset, project in await _characters(db, task.requested_by, pid):
        try:
            state = valid_state(asset, project)
        except HTTPException as exc:
            raise IdentityReferenceError("IDENTITY_INVALID", str(exc.detail)) from exc
        bindings = latest_bindings(state) if state else {}
        for key, extra in targets:
            binding = bindings.get(key)
            scope = (asset.id, extra.get("shot_id"))
            if binding is None or binding.get("unbound_at") or scope in seen:
                continue
            if not allowed:
                await authorize(db, task.requested_by, pid)
                allowed = True
            ref, _ = await _check(db, asset, state, binding, document)
            seen.add(scope)
            refs.append({**ref, **extra})
    return refs


async def verify(db, user_id: int, refs: list[dict]) -> list[tuple[dict, object]]:
    """执行或重试前重新核对固定清单；任何身份变化都拒绝沿用，返回（引用，母版资产）。"""
    from app.services.drama.character_identity import binding_key, latest_bindings, valid_state

    result = []
    for ref in refs:
        asset = await db.get(DramaAsset, ref["character_asset_id"], populate_existing=True)
        if asset is None:
            raise IdentityReferenceError("IDENTITY_MISSING", f"角色「{ref['name']}」已不存在", refs)
        project = await authorize(db, user_id, asset.project_id)
        try:
            state = valid_state(asset, project)
        except HTTPException as exc:
            raise IdentityReferenceError("IDENTITY_INVALID", str(exc.detail), refs) from exc
        binding = latest_bindings(state).get(binding_key(ref["target"])) if state else None
        if binding is None:
            raise IdentityReferenceError("IDENTITY_UNBOUND", _MESSAGES["unbound"].format(name=ref["name"]), refs)
        current, row = await _check(db, asset, state, binding)
        if any(current[k] != ref[k] for k in ("character_id", "look_id", "look_revision", "sha256", "sheet_asset_id")):
            raise IdentityReferenceError("IDENTITY_CHANGED", f"角色「{ref['name']}」的绑定在提交后已更换，请重新提交生成", refs)
        result.append((ref, row))
    return result


async def attach(db, body, user_id: int) -> None:
    """创建任务前写入固定清单；客户端自带的同名字段一律丢弃。"""
    if body.payload is None:
        return
    body.payload.pop(PAYLOAD_KEY, None)
    probe = TaskRun(domain=body.domain, task_type=body.task_type, requested_by=user_id, payload=body.payload,
                    project_id=body.project_id, drama_project_id=body.drama_project_id,
                    fragment_id=body.fragment_id, shot_id=body.shot_id)
    if refs := await resolve(db, probe):
        digest = hashlib.sha256(json.dumps(refs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        body.payload[PAYLOAD_KEY] = {"schema": 1, "refs": refs, "refs_sha256": digest, "support": {}}


async def record_refusal(body, user_id: int, exc: IdentityReferenceError) -> None:
    """派发前就被拒绝时没有 TaskRun，另存一笔失败任务保留原因；不含外键，避免等待调用者持有的项目锁。"""
    now = datetime.now(UTC)
    manifest = (body.payload or {}).get(PAYLOAD_KEY) or {"schema": 1, "refs": exc.refs, "support": {}}
    try:
        async with AsyncSessionLocal() as db:
            if db.get_bind().dialect.name == "postgresql":
                await db.execute(text("SET LOCAL lock_timeout = '2s'"))
            task = TaskRun(domain=body.domain, task_type=body.task_type, status="failed", requested_by=user_id,
                           error_code=exc.code, error_message=str(exc)[:500], finished_at=now, cancelable=False,
                           billing_status="none", payload={
                               PAYLOAD_KEY: manifest, "refused_before_dispatch": True,
                               "drama_project_id": body.drama_project_id, "project_id": body.project_id,
                               "fragment_id": body.fragment_id, "shot_id": body.shot_id,
                               "model_id": (body.payload or {}).get("model_id")})
            db.add(task)
            await db.flush()
            db.add(TaskEvent(task_id=task.id, event_type="identity.reference.refused", status="failed",
                             message=str(exc)[:500], payload={"code": exc.code, "refs": manifest["refs"], "support": manifest["support"]}))
            await db.commit()
    except Exception:  # noqa: BLE001 - 留痕失败不得掩盖真正的拒绝原因
        logger.warning("identity refusal could not be recorded code=%s", exc.code, exc_info=True)
