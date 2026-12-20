"""角色母版的发送层：判断能力、把母版加入请求、发送前核对真实请求体、记录 Provider 结果。

“接受”只代表 Provider 的 HTTP 接口收下了含母版的请求，不代表模型一定采用，更不代表角色一致。
"""
from __future__ import annotations

import base64
import functools
import hashlib
import re
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.services.drama.reference_resolver import PAYLOAD_KEY, IdentityReferenceError, placeholder

_scope: ContextVar[dict | None] = ContextVar("identity_scope", default=None)
_expected: ContextVar[list | None] = ContextVar("identity_expected", default=None)
_uploads: ContextVar[list | None] = ContextVar("identity_uploads", default=None)
_SUBMIT = re.compile(r"/(responses|images/generations|videos|videos/generations|contents/generations/tasks|vid_gen)/?$")
_FRAME_KEYS = {"first_frame", "last_frame", "init_image", "end_image", "input_reference", "image"}
_SHORT = {"front_left_right": "正面、左侧面、右侧面", "front_side_back": "正面、侧面、背面"}


# ------------------------------------------------------------------ 能力判断与建单

def reference_support(capability: str, route: dict, params: dict, count: int) -> dict[str, Any]:
    """按实际路由与请求模式判断角色参考能力；只有首尾帧的引擎一律判为不支持。"""
    from app.services.engine_channels import LOCAL_ENGINE_CHANNEL_IDS
    from app.services.tokenfree_image import is_gpt_image_25

    protocol, upstream = route.get("protocol"), route.get("upstream_model") or ""
    local = route.get("channel_id") in LOCAL_ENGINE_CHANNEL_IDS
    info = {"channel_id": route.get("channel_id"), "protocol": protocol, "upstream_model": upstream}

    def result(status, reason):
        return {**info, "status": status, "reason": reason}

    roles = {x.get("role") for x in params.get("content") or [] if isinstance(x, dict)}
    if params.get("first_frame") or params.get("last_frame") or roles & {"first_frame", "last_frame"}:
        return result("unsupported", "首尾帧模式不能同时使用角色参考图，请改用全能参考模式")
    if protocol == "sdcpp":
        return result("unsupported", "该本地视频引擎只支持首帧与尾帧，没有角色参考图输入")
    if capability == "image" and not local and is_gpt_image_25(upstream):
        return result("unsupported", "该模型的出图接口只接收文字，参考图网址不会作为图片输入")
    if protocol == "comfyui":
        return _workflow_support(capability, upstream, params, count, result)
    if local:
        return result("unverified", "母版会随请求送出，但本地引擎是否采用取决于已加载的模型")
    return result("supported", "母版以参考图角色写入请求体")


def _workflow_support(capability, upstream, params, count, result):
    """ComfyUI 依 Workflow 宣告的参考图槽位判断。"""
    from app.services.comfyui.workflow_registry import get_workflow_registry

    try:
        template = get_workflow_registry().select(upstream, output_type=capability, has_reference=True,
                                                  workflow_id=params.get("workflow_id"))
    except Exception as exc:  # noqa: BLE001 - 找不到可用模板即不支持
        return result("unsupported", f"没有可接收参考图的 Workflow：{exc}")
    slots = [s for s in template.data.get("reference_media") or [] if (s.get("param") or "reference_images") == "reference_images"]
    if len(slots) < count:
        return result("unsupported", f"Workflow {template.key} 只有 {len(slots)} 个参考图槽位，本镜需要 {count} 个")
    return result("unverified", f"母版会送入 Workflow {template.key} 的参考图槽位，身份效果取决于该 Workflow")


def plan_references(payload: dict, capability: str, params: dict, route: dict, target: int | None) -> dict:
    """建单时把母版占位计入参考图数量，并写下能力结论；不支持就拒绝建单。"""
    manifest = payload.get(PAYLOAD_KEY) or {}
    refs = [r for r in manifest.get("refs") or [] if r.get("shot_id") in (None, target)]
    if not refs:
        return params
    support = reference_support(capability, route, {**params, "workflow_id": payload.get("workflow_id")}, len(refs))
    manifest["support"][f"{capability}:{target or 0}"] = support
    if support["status"] == "unsupported":
        raise IdentityReferenceError("IDENTITY_REFERENCE_UNSUPPORTED",
                                     f"所选模型不支持角色母版：{support['reason']}。请更换模型，或先解除此处的角色绑定", refs)
    if isinstance(params.get("content"), list):
        return {**params, "content": merge_content(params["content"], refs, placeholder)}
    return {**params, "reference_images": [*(params.get("reference_images") or []), *map(placeholder, refs)]}


def swap_covers(payloads: list[dict], refs: list[dict]) -> list[dict]:
    """漫剧参考资产：已绑定角色改用母版占位，不再附带旧封面；未引用的已绑定角色补一项。"""
    bound = {r["character_asset_id"]: r for r in refs}
    result = [{**p, "cover": placeholder(bound[p["id"]]), "url": ""} if p["id"] in bound else p for p in payloads]
    present = {p["id"] for p in payloads}
    return result + [{"id": aid, "type": "character", "assetType": "image", "name": r["name"],
                      "cover": placeholder(r), "url": "", "params": {}} for aid, r in bound.items() if aid not in present]


# ------------------------------------------------------------------ 请求组装

def _note(ref: dict, index: int) -> str:
    """提示模型母版用途，避免把三视图排版画进成品。"""
    return (f"图片{index}是角色「{ref['name']}」的三视图设定图（{_SHORT.get(ref['layout'], '多角度')}），"
            "只用于保持该角色的脸、发型、体型与服装一致，不要画出三视图排版")


def merge_content(content: list, refs: list[dict], url_of) -> list:
    """把母版写入 content[]：有占位就替换，没有就追加到参考图之后，并说明是第几张图。"""
    items, notes = [dict(x) if isinstance(x, dict) else x for x in content], []
    for ref in refs:
        images = [x for x in items if isinstance(x, dict) and x.get("type") == "image_url"]
        mark = placeholder(ref)
        slot = next((x for x in images if (x.get("image_url") or {}).get("url") == mark), None)
        if slot is None:
            slot = {"type": "image_url", "role": "reference_image"}
            items.append(slot)
            images.append(slot)
        slot.update(image_url={"url": url_of(ref)}, role="reference_image")
        notes.append(_note(ref, next(i for i, x in enumerate(images, 1) if x is slot)))
    text = next((x for x in items if isinstance(x, dict) and x.get("type") == "text"), None)
    if text is None:
        items.insert(0, {"type": "text", "text": "。".join(notes)})
    elif notes[0] not in str(text.get("text")):
        text["text"] = f"{text.get('text') or ''}\n" + "。".join(notes)
    return items


def active_refs(shot_no: int | None = None) -> list[dict]:
    """当前任务（科普为当前镜头）需要的母版。"""
    scope = _scope.get()
    if not scope:
        return []
    if shot_no is None:
        from app.services.media_models.runtime import current_operation
        shot_no = (current_operation.get() or {}).get("shot_no")
    if shot_no is None and any(r.get("shot_no") is not None for r in scope["refs"]):
        raise IdentityReferenceError("IDENTITY_SHOT_UNKNOWN", "无法确认当前镜头，已停止生成以免套用其他镜头的角色", scope["refs"])
    return [r for r in scope["refs"] if r.get("shot_no") in (None, shot_no)]


def _signed(ref: dict) -> str:
    """为本次请求签发短效网址；文件为已核对摘要的私有副本。"""
    from app.services import private_media
    return private_media.ref_url(_scope.get()["files"][placeholder(ref)])


@contextmanager
def _expect(refs: list[dict]):
    """标记本次调用必须带上的母版，供发送前核对。"""
    token, uploads = _expected.set(refs), _uploads.set([])
    try:
        yield
    finally:
        _expected.reset(token)
        _uploads.reset(uploads)


def image_references(fn):
    """包装 gen_image：母版排在最前，避免被参考图数量上限截掉。"""
    @functools.wraps(fn)
    async def wrapper(self, prompt, negative="", ref_urls=None, **kw):
        refs = active_refs(kw.get("shot_no") if _scope.get() else None)
        if not refs:
            return await fn(self, prompt, negative, ref_urls, **kw)
        notes = "。".join(_note(r, i) for i, r in enumerate(refs, 1))
        with _expect(refs):
            return await fn(self, f"{prompt}。{notes}", negative, [*map(_signed, refs), *(ref_urls or [])], **kw)
    return wrapper


def video_references(fn):
    """包装 gen_video_i2v：分镜图保持第一张，母版作为其后的参考图。"""
    @functools.wraps(fn)
    async def wrapper(self, image_url, prompt, duration, **kw):
        refs = active_refs()
        if not refs:
            return await fn(self, image_url, prompt, duration, **kw)
        extra = list(kw.pop("extra_image_urls", None) or [])
        notes = "。".join(["图片1是本镜画面，请从该构图开始"] + [_note(r, i) for i, r in enumerate(refs, len(extra) + 2)])
        with _expect(refs):
            return await fn(self, image_url, f"{prompt}\n{notes}", duration,
                            extra_image_urls=[*extra, *map(_signed, refs)], **kw)
    return wrapper


def body_references(fn):
    """包装多模态视频请求体：替换占位或追加母版。"""
    @functools.wraps(fn)
    async def wrapper(self, body, **kw):
        refs = active_refs()
        if not refs:
            return await fn(self, body, **kw)
        with _expect(refs):
            return await fn(self, {**body, "content": merge_content(body.get("content") or [], refs, _signed)}, **kw)
    return wrapper


# ------------------------------------------------------------------ 发送前核对与结果留痕

def _leaves(value: Any, path: str = "", role: str = ""):
    """展开请求体的字符串与其 JSON 路径、所在项目的 role。"""
    if isinstance(value, dict):
        own = str(value.get("role") or role)
        for key, item in value.items():
            yield from _leaves(item, f"{path}.{key}", own)
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _leaves(item, f"{path}[{index}]", role)
    elif isinstance(value, str):
        yield path, role, value


def _media_digest(value: str) -> tuple[str, Path | None] | None:
    """把请求中的图片输入还原成实际字节摘要；普通文字里的网址不算图片输入。"""
    from app.services import private_media

    if value.startswith(("http://", "https://")) and not re.search(r"\s", value):
        path = private_media.resolve_ref_url(value)
        return (hashlib.sha256(path.read_bytes()).hexdigest(), path) if path else None
    encoded = value.partition(";base64,")[2] if value.startswith("data:image/") else value if len(value) > 4096 else ""
    try:
        return (hashlib.sha256(base64.b64decode(encoded, validate=True)).hexdigest(), None) if encoded else None
    except ValueError:
        return None


def _evidence(ref: dict, where: str, sent: str, transform: str = "none") -> dict:
    """单张母版的送出证据；不含网址、令牌或图片内容。"""
    return {"character_id": ref["character_id"], "character_asset_id": ref["character_asset_id"], "name": ref["name"],
            "look_id": ref["look_id"], "look_revision": ref["look_revision"], "sheet_asset_id": ref["sheet_asset_id"],
            "sha256": ref["sha256"], "sent_sha256": sent, "transform": transform, "payload_path": where,
            "shot_id": ref.get("shot_id")}


def _missing(refs: list[dict]) -> IdentityReferenceError:
    """母版没有进入请求体：说明最可能的原因。"""
    from app.config import get_settings
    host = urlsplit(get_settings().public_base_url).hostname or ""
    why = "PUBLIC_BASE_URL 不是公网地址，云端模型无法读取私有母版" if host in {"localhost", "127.0.0.1", "::1"} else "模型接口没有角色参考图输入"
    return IdentityReferenceError("IDENTITY_REFERENCE_NOT_SENT",
                                  f"角色「{'、'.join(r['name'] for r in refs)}」的母版没有进入生成请求（{why}），已在发送前停止", refs)


def verify_reference_bundle(bundle: dict[str, Any] | None, *, max_reference_images: int | None = None) -> dict[str, Any] | None:
    """發送前可選的 `h3.reference_bundle.v1` 驗證掛勾；未傳 bundle 時直接放行，不影響既有流程。"""
    if bundle is None:
        return None
    from app.services.reference_bundle import MAX_REFERENCE_IMAGES, ReferenceBundleError, validate_reference_bundle

    limit = MAX_REFERENCE_IMAGES if max_reference_images is None else int(max_reference_images)
    try:
        return validate_reference_bundle(bundle, max_reference_images=limit)
    except ReferenceBundleError as exc:
        raise IdentityReferenceError(exc.code, str(exc), []) from exc


def inspect_submission(method: str, endpoint: str, kwargs: dict, *, bundle: dict[str, Any] | None = None) -> list[dict]:
    """在 HTTP 发出前核对真实请求体；缺少母版、摘要不符或被放进首尾帧都不发送。"""
    if bundle is not None:
        verify_reference_bundle(bundle)
    refs = _expected.get()
    if not refs or method != "POST" or not _SUBMIT.search(urlsplit(endpoint).path):
        return []
    files, found = _scope.get()["files"], {}
    for path, role, value in _leaves(kwargs.get("json")):
        media = _media_digest(value)
        if media is None or role in {"first_frame", "last_frame"} or _FRAME_KEYS & set(re.findall(r"\w+", path)):
            continue
        digest, file = media
        for ref in refs:
            staged = files[placeholder(ref)]
            if digest == ref["sha256"]:
                found.setdefault(placeholder(ref), _evidence(ref, path.lstrip("."), digest))
            elif file is not None and file.name.startswith(staged.stem + "_ar"):
                # 仅为满足上游宽高比加黑边，来源仍是已核对的母版
                found.setdefault(placeholder(ref), _evidence(ref, path.lstrip("."), digest, "letterbox"))
    if lost := [r for r in refs if placeholder(r) not in found]:
        raise _missing(lost)
    return list(found.values())


def note_upload(data: bytes) -> None:
    """ComfyUI 先上传图片再提交 Workflow；记下实际上传的字节摘要。"""
    if (uploads := _uploads.get()) is not None:
        uploads.append(hashlib.sha256(data).hexdigest())


def inspect_uploads() -> list[dict]:
    """提交 Workflow 前确认每张母版都已上传到参考图槽位。"""
    refs, uploads = _expected.get() or [], _uploads.get() or []
    if lost := [r for r in refs if r["sha256"] not in uploads]:
        raise _missing(lost)
    return [_evidence(r, f"upload/image[{uploads.index(r['sha256'])}]", r["sha256"]) for r in refs]


async def record_submission(evidence: list[dict], *, provider: str, endpoint: str, status_code: int | None,
                            accepted: bool, error: str | None = None) -> None:
    """按 Provider 的真实回应追加事件；超时与断线记为未确认，不当成成功。"""
    if not evidence:
        return
    from app.services.billing.context import get_current_task_run_id
    from app.services.tasks.upstream import record_event

    if scope := _scope.get():
        scope["sent"] = True
    outcome = "accepted" if accepted else "unconfirmed" if status_code is None else "rejected"
    if (task_id := get_current_task_run_id()) is not None:
        await record_event(task_id, f"identity.reference.{outcome}", {
            "provider": provider, "endpoint": urlsplit(endpoint).path, "status_code": status_code,
            "references": evidence, "error": (error or "")[:500] or None,
            "note": "Provider 已收下含母版的请求；模型是否采用无法由接口确认" if accepted else None})


@asynccontextmanager
async def identity_scope(task):
    """执行任务前重新核对清单并准备私有副本；已有上游任务编号的恢复流程不再重复提交，因此跳过。"""
    refs = ((task.payload or {}).get(PAYLOAD_KEY) or {}).get("refs") or []
    if not refs or task.provider_task_id:
        yield
        return
    from app.database import AsyncSessionLocal
    from app.services import private_media
    from app.services.drama.reference_resolver import verify
    from app.services.studio_tools import save_upload

    files: dict[str, Path] = {}
    async with AsyncSessionLocal() as db:
        for ref, row in await verify(db, task.requested_by, refs):
            source = private_media.resolve_private(row.url)
            data = source.read_bytes() if source else b""
            if hashlib.sha256(data).hexdigest() != ref["sha256"]:
                raise IdentityReferenceError("IDENTITY_SHEET_MISMATCH", f"角色「{ref['name']}」的母版文件已变化，已停止生成", refs)
            if placeholder(ref) not in files:
                files[placeholder(ref)] = save_upload(task.requested_by, data, source.name)
    scope = {"refs": refs, "files": files, "sent": False}
    token = _scope.set(scope)
    try:
        yield
    finally:
        _scope.reset(token)


async def report_unsent(task, result: Any) -> None:
    """任务完成却没有任何含母版的请求（模拟模式或复用既有素材）时如实留痕，不冒充成功。"""
    from app.services.tasks.upstream import record_event

    scope = _scope.get()
    if scope and not scope["sent"] and not (isinstance(result, dict) and result.get("deferred")):
        await record_event(task.id, "identity.reference.not_sent", {
            "references": [{k: r[k] for k in ("character_id", "look_id", "look_revision", "sha256")} for r in scope["refs"]],
            "note": "本次没有向任何 Provider 送出角色母版（模拟模式或沿用既有素材）"})
