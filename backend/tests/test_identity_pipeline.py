"""KNIFE 04 派发链：以真实建单、执行器与 Provider Adapter 跑到 HTTP 边界，检查实际请求体。

上游是进程内可控服务，因此只证明“请求里确实有正确母版”，不证明任何真实 Provider 或模型的效果。
"""
import hashlib
import json
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy import delete, select

from app.config import get_settings
from app.models import Project, Shot, Template, ToolRun, User
from app.models_drama import DramaAsset, DramaEpisode, DramaEpisodeFragment
from app.models_tasks import TaskEvent, TaskRun
from app.schemas_tasks import TaskCreateRequest
from app.services import private_media
from app.services.drama.reference_resolver import PAYLOAD_KEY, IdentityReferenceError
from app.services.identity_reference_runtime import reference_support
from app.services.tasks.executor import execute_task_run
from app.services.tasks.service import create_task
from tests.test_character_identity import ctx  # noqa: F401
from tests.test_identity_targets import locked  # noqa: F401
from tests.test_uni08_production_dispatch import d  # noqa: F401
from tests.test_video_task_lifecycle_gpu_lease import _MODEL

pytestmark = pytest.mark.asyncio
CLOUD = {"channel_id": "cloud", "channel_name": "Cloud", "base_url": "https://provider.test/v1", "protocol": "openai", "api_format": "openai"}


@pytest_asyncio.fixture
async def p(locked, monkeypatch):  # noqa: F811
    """捕获每次提交的真实请求体，并即时把签名网址还原成图片字节摘要。"""
    c = locked
    monkeypatch.setattr(get_settings(), "public_base_url", "https://filmprint.test")
    c.sent, c.fail = [], None
    original = c.server.handler

    def handler(request):
        if request.method == "POST" and request.url.path.endswith(("/videos/generations", "/videos", "/responses", "/images/generations")):
            body = json.loads(request.content)
            c.sent.append((request.url.path, body, digests(body)))
            if c.fail:
                return c.fail(request)
            if request.url.path.endswith("/responses"):
                return httpx.Response(200, json={"output": [{"type": "message", "content": [{"type": "output_image", "url": "https://provider.test/out.png"}]}]})
            if request.url.path.endswith("/videos"):
                return httpx.Response(200, json={"id": "cloud-job", "status": "queued"})
        if request.url.path.endswith("/out.png"):
            return httpx.Response(200, content=c.file.read_bytes(), headers={"content-type": "image/png"})
        return original(request)

    c.server.handler = handler

    async def run(task_id):
        """执行一次任务并返回最新状态。"""
        await execute_task_run(task_id)
        return await c.task(task_id)

    async def events(task_id):
        """该任务的身份事件。"""
        async with c.factory() as db:
            return list((await db.scalars(select(TaskEvent).where(TaskEvent.task_id == task_id, TaskEvent.event_type.like("identity.%")).order_by(TaskEvent.id))).all())

    async def role(name, color):
        """另建一个已锁定造型的角色，返回（资产编号、绑定字段、母版摘要）。"""
        file = private_media.private_dir(c.pid) / f"studio_{uuid4().hex}.png"
        Image.new("RGB", (90, 40), color).save(file)
        async with c.factory() as db:
            asset = DramaAsset(project_id=c.pid, type="character", name=name)
            sheet = DramaAsset(project_id=c.pid, type="material", asset_type="image", url=f"/static/generated/p{c.pid}/{file.name}", params={"source": "upload"})
            db.add_all([asset, sheet])
            await db.commit()
            path, aid, sid = f"/api/drama/assets/{asset.id}/identity", asset.id, sheet.id

        async def post(rev, **body):
            res = await c.client.post(path, headers=c.hdr(c.owner), json={"request_id": uuid4().hex, "expected_revision": rev, **body})
            assert res.status_code == 200, res.text
            return res.json()
        out = await post(0, action="propose", sheet_asset_id=sid, layout="front_left_right")
        look = out["receipt"]["look_id"]
        sha = out["looks"][look][0]["canonical_sheet"]["sha256"]
        ids = dict(character_id=out["character_id"], look_id=look, look_revision=1)
        await post(1, action="lock", confirmed=True, sha256=sha, **ids)
        return post, ids, sha

    c.run, c.events, c.role, c.sha = run, events, role, c.lock["sha256"]
    return c


def digests(body):
    """请求体内每个图片输入 → 实际文件摘要；提示词文字里的网址不算。"""
    found = {}

    def walk(value, path=""):
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{path}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{path}[{index}]")
        elif isinstance(value, str) and value.startswith("http") and " " not in value:
            file = private_media.resolve_ref_url(value)
            if file:
                found[path.lstrip(".")] = hashlib.sha256(file.read_bytes()).hexdigest()
    walk(body)
    return found


def route_to(c, monkeypatch, **models):
    """把能力固定到指定路由；沿用既有 pin／restore 接缝。"""
    from app.schemas_routing import ResolvedModelRoute

    def pin(cap, model):
        return {**CLOUD, "capability": cap, "logical_model_id": model, "upstream_model": model, **models.get(cap, {})}
    restore = lambda saved: ResolvedModelRoute(**saved, api_key="loopback-dummy")  # noqa: E731
    monkeypatch.setattr("app.services.media_models.planning.pin_route", pin)
    monkeypatch.setattr("app.services.media_models.runtime.restore_route", restore)
    monkeypatch.setattr("app.services.ark.restore_route", restore)
    for settings in (get_settings(), c.gateway.settings):
        monkeypatch.setattr(settings, "ark_api_key", "loopback-dummy", raising=False)
        monkeypatch.setattr(settings, "ark_mock", False, raising=False)
    monkeypatch.setattr("app.services.pipeline.get_ark", lambda: c.gateway)


async def fragment_task(c, fragment, model=_MODEL):
    """经共用建单入口创建一镜漫剧视频任务。"""
    async with c.factory() as db:
        task = await create_task(db, await db.get(User, c.owner), TaskCreateRequest(
            domain="drama", task_type="fragment_video", drama_project_id=c.pid, episode_id=c.episode, fragment_id=fragment,
            payload={"episode_id": c.episode, "fragment_ids": [fragment], "duration_sec": 5, "resolution": "480p", "model_id": model}))
        return task.id


async def bind_asset_node(c):
    """把角色绑定到产线资产节点。"""
    _, version = await c.load()
    await c.act({**c.ids, "action": "bind_canvas", "node_id": "asset:char-hero", "document_version": version})


async def test_production_video_payload_carries_the_locked_sheet(p):
    c = p
    await bind_asset_node(c)
    res = await c.post(c.operator)
    assert res.status_code == 202, res.text
    tid = res.json()["platform_task_id"]
    manifest = (await c.task(tid)).payload[PAYLOAD_KEY]
    ref = manifest["refs"][0]
    assert (ref["character_id"], ref["look_id"], ref["look_revision"], ref["sha256"]) == (*[c.ids[k] for k in ("character_id", "look_id", "look_revision")], c.sha)
    assert next(iter(manifest["support"].values()))["status"] == "unverified"  # 本地引擎不宣称已支持
    assert "/api/ref/" not in json.dumps((await c.task(tid)).payload)  # 签名网址不落库
    task = await c.run(tid)
    assert task.status == "awaiting_poll", task.error_message
    _, body, images = c.sent[0]
    assert images == {"reference_images[0]": c.sha} and body["first_frame"]
    assert "三视图设定图" in body["prompt"]
    event = (await c.events(tid))[0]
    assert event.event_type == "identity.reference.accepted"
    proof = event.payload["references"][0]
    assert (proof["sha256"], proof["sent_sha256"], proof["payload_path"]) == (c.sha, c.sha, "reference_images[0]")


async def test_canvas_node_and_upstream_character_binding(p, monkeypatch):
    c = p
    from app.services.studio_generation import enqueue_generation
    route_to(c, monkeypatch)
    doc, _ = await c.load()
    doc["nodes"] += [{"id": "hero", "type": "character", "data": {"assetId": c.aid}}, {"id": "img", "type": "image", "data": {}}, {"id": "other", "type": "image", "data": {}}]
    doc["edges"].append({"id": "e", "source": "hero", "target": "img"})
    await c.store(doc)
    _, version = await c.load()
    await c.act({**c.ids, "action": "bind_canvas", "node_id": "hero", "document_version": version})
    ids = {}
    async with c.factory() as db:
        for key, node, extra in (("img", "img", {}), ("other", "other", {}), ("output", "result-new", {"identity_node_id": "img"})):
            out = await enqueue_generation(db, await db.get(User, c.owner), tool_id="t2i", prompt="雨夜窄巷", files=[], drama_project_id=c.pid,
                                           params={"model_id": "seedream-5.0", "node_id": node, "resolution": "2K", "ratio": "16:9", **extra})
            ids[key] = out["platform_task_id"]
        await db.commit()
    assert (await c.run(ids["img"])).status == "succeeded"
    path, body, images = c.sent[0]
    assert path.endswith("/responses") and list(images.values()) == [c.sha]
    assert body["input"][0]["content"][1]["type"] == "input_image"
    assert (await c.events(ids["img"]))[0].payload["references"][0]["payload_path"] == "input[0].content[1].image_url"
    # 未连接的节点不带任何角色
    assert (await c.run(ids["other"])).status == "succeeded"
    assert c.sent[1][2] == {} and not await c.events(ids["other"])
    # 结果写入新节点时，身份仍取自来源节点
    assert (await c.run(ids["output"])).status == "succeeded"
    assert list(c.sent[2][2].values()) == [c.sha]


async def test_drama_fragments_do_not_mix_characters(p, monkeypatch):
    c = p
    route_to(c, monkeypatch)
    post, ids, sha = await c.role("B", "red")
    await c.act({**c.ids, "action": "bind_drama", "episode_id": c.episode, "fragment_id": c.frag})
    await post(2, action="bind_drama", episode_id=c.episode, fragment_id=c.frag2, **ids)
    for fragment, expected, name in ((c.frag, c.sha, "A"), (c.frag2, sha, "B")):
        tid = await fragment_task(c, fragment, "seedance-2.0")
        prepared = await c.run(tid)
        assert prepared.status == "pending", prepared.error_message
        assert "/api/ref/" not in json.dumps(prepared.payload)
        done = await c.run(tid)
        assert done.status == "awaiting_poll", done.error_message
        path, body, images = c.sent[-1]
        assert path.endswith("/videos") and list(images.values()) == [expected]
        item = next(x for x in body["metadata"]["content"] if x["type"] == "image_url")
        assert item["role"] == "reference_image" and f"「{name}」的三视图" in body["prompt"]
    # 解除后重新生成不残留旧身份
    await c.act({"action": "unbind", "character_id": c.ids["character_id"], "kind": "drama", "fragment_id": c.frag})
    async with c.factory() as db:
        task = await db.get(TaskRun, await fragment_task(c, c.frag, "seedance-2.0"))
        assert PAYLOAD_KEY not in task.payload and "identity-sheet:" not in json.dumps(task.billing_snapshot)


@pytest_asyncio.fixture
async def short(p):
    """一部两镜短片，第 1 镜绑定角色。"""
    c = p
    async with c.factory() as db:
        tpl = Template(id=uuid4().hex, name="t", style_prefix="")
        db.add(tpl)
        await db.flush()
        project = Project(user_id=c.owner, template_id=tpl.id, source_text="t", title="t", image_model="seedream-5.0", video_model="seedance-2.0")
        db.add(project)
        await db.flush()
        shots = [Shot(project_id=project.id, shot_no=n, img_prompt="画面", image_url="https://cdn.test/s.png") for n in (1, 2)]
        db.add_all(shots)
        await db.commit()
        c.short, c.shots = project.id, [s.id for s in shots]
        c.shot_version = shots[0].version
    await c.act({**c.ids, "action": "bind_short", "short_project_id": c.short, "shot_id": c.shots[0], "shot_version": c.shot_version})
    yield c
    async with c.factory() as db:
        ids = list(await db.scalars(select(TaskRun.id).where(TaskRun.project_id == c.short)))
        await db.execute(delete(TaskEvent).where(TaskEvent.task_id.in_(ids)))
        for row in await db.scalars(select(TaskRun).where(TaskRun.id.in_(ids))):
            row.project_id = row.shot_id = None
        await db.execute(delete(Shot).where(Shot.project_id == c.short))
        await db.execute(delete(Project).where(Project.id == c.short))
        await db.execute(delete(Template).where(Template.id == tpl.id))
        await db.commit()


async def test_short_shot_image_and_video_use_only_their_own_binding(short, monkeypatch):
    c = short
    route_to(c, monkeypatch)

    async def submit(kind, shot):
        async with c.factory() as db:
            task = await create_task(db, await db.get(User, c.owner), TaskCreateRequest(
                domain="kepu", task_type=kind, project_id=c.short, shot_id=shot, payload={"project_id": c.short, "shot_id": shot}))
        return await c.run(task.id)
    done = await submit("shot_regen_image", c.shots[0])
    assert done.status == "succeeded", done.error_message
    assert list(c.sent[-1][2].values()) == [c.sha]
    # 生成会递增 shot.version，绑定仍有效
    assert (await c.view())["bindings"][0]["stale"] is False
    other = await submit("shot_regen_image", c.shots[1])
    assert other.status == "succeeded" and c.sent[-1][2] == {}
    c.fail = lambda request: httpx.Response(400, json={"error": {"message": "reference rejected"}})
    video = await submit("shot_regen_video", c.shots[0])
    assert video.status == "failed" and c.sha in c.sent[-1][2].values()
    event = (await c.events(video.id))[0]
    assert (event.event_type, event.payload["status_code"]) == ("identity.reference.rejected", 400)


async def test_stale_mismatch_and_unbound_never_reach_the_provider(p):
    c = p
    bind = {**c.ids, "action": "bind_drama", "episode_id": c.episode, "fragment_id": c.frag}
    await c.act(bind)
    queued = [await fragment_task(c, c.frag) for _ in range(3)]
    raw = c.file.read_bytes()
    Image.new("RGB", (90, 40), "black").save(c.file)
    failed = await c.run(queued[0])
    assert (failed.status, failed.error_code) == ("failed", "IDENTITY_SHEET_MISMATCH")
    with pytest.raises(IdentityReferenceError) as caught:
        await fragment_task(c, c.frag)
    assert caught.value.code == "IDENTITY_SHEET_MISMATCH"
    c.file.write_bytes(raw)
    await c.act({"action": "unbind", "character_id": c.ids["character_id"], "kind": "drama", "fragment_id": c.frag})
    assert (await c.run(queued[1])).error_code == "IDENTITY_UNBOUND"
    await c.act(bind)
    await c.act({**c.propose, "look_id": c.ids["look_id"], "request_id": "p2", "expected_revision": c.rev})
    await c.act({**c.lock, "look_revision": 2, "request_id": "l2", "expected_revision": c.rev})
    assert (await c.run(queued[2])).error_code == "IDENTITY_LOOK_REVISED"
    with pytest.raises(IdentityReferenceError, match="已有新锁定版"):
        await fragment_task(c, c.frag)
    assert c.sent == []


async def test_permission_is_checked_at_dispatch_and_execution(p):
    c = p
    from app.printfilm_studio.sharing import CanvasMember
    from app.services.drama.reference_resolver import resolve, verify
    await bind_asset_node(c)
    probe = dict(domain="studio", task_type="tool_video", drama_project_id=c.pid, payload={"node_id": "asset:char-hero"})
    async with c.factory() as db:
        with pytest.raises(IdentityReferenceError) as caught:
            await resolve(db, TaskRun(requested_by=c.outsider, **probe))
        assert caught.value.code == "IDENTITY_FORBIDDEN"
        refs = await resolve(db, TaskRun(requested_by=c.operator, **probe))
        assert len(refs) == 1
        await db.execute(delete(CanvasMember).where(CanvasMember.user_id == c.operator))
        await db.commit()
        with pytest.raises(IdentityReferenceError) as caught:
            await verify(db, c.operator, refs)
        assert caught.value.code == "IDENTITY_FORBIDDEN"


async def test_unsupported_models_refuse_and_leave_an_audit_record(p, monkeypatch):
    c = p
    await bind_asset_node(c)
    route_to(c, monkeypatch, video={"channel_id": "local-video", "protocol": "sdcpp", "api_format": "sdcpp"})
    res = await c.post(c.owner)
    assert res.status_code == 422 and res.json()["detail"]["code"] == "IDENTITY_REFERENCE_UNSUPPORTED", res.text
    assert c.sent == []
    async with c.factory() as db:
        rows = list((await db.scalars(select(TaskRun).where(TaskRun.requested_by == c.owner))).all())
        # SQLite 单写者锁会让独立留痕事务超时；PostgreSQL 必须留下记录
        if db.get_bind().dialect.name == "postgresql":
            assert [r.error_code for r in rows] == ["IDENTITY_REFERENCE_UNSUPPORTED"]
            assert rows[0].status == "failed" and rows[0].payload["refused_before_dispatch"]
            assert next(iter(rows[0].payload[PAYLOAD_KEY]["support"].values()))["status"] == "unsupported"
        assert not list((await db.scalars(select(ToolRun).where(ToolRun.user_id == c.owner))).all())


async def test_capability_matrix_never_overclaims():
    def status(cap, route, **params):
        return reference_support(cap, {**CLOUD, **route}, params, 1)["status"]
    assert status("video", {"upstream_model": "seedance-2.0"}) == "supported"
    assert status("image", {"upstream_model": "seedream-5.0"}) == "supported"
    assert status("image", {"upstream_model": "gpt-image-2.5"}) == "unsupported"
    assert status("video", {"channel_id": "local-video", "protocol": "sdcpp", "upstream_model": "wan"}) == "unsupported"
    assert status("video", {"upstream_model": "seedance-2.0"}, first_frame="x") == "unsupported"
    assert status("video", {"upstream_model": "seedance-2.0"}, content=[{"type": "image_url", "role": "last_frame"}]) == "unsupported"
    assert status("image", {"channel_id": "localai-image", "upstream_model": "flux"}) == "unverified"


async def test_cancel_timeout_and_mock_are_reported_truthfully(p, monkeypatch):
    c = p
    await c.act({**c.ids, "action": "bind_drama", "episode_id": c.episode, "fragment_id": c.frag})
    cancelled = await fragment_task(c, c.frag)
    async with c.factory() as db:
        row = await db.get(TaskRun, cancelled)
        row.status, row.cancel_requested = "cancel_requested", True
        await db.commit()
    assert (await c.run(cancelled)).status == "cancelled" and c.sent == []

    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)
    route_to(c, monkeypatch)
    c.fail = timeout
    tid = await fragment_task(c, c.frag, "seedance-2.0")
    await c.run(tid)
    assert (await c.run(tid)).status == "failed"
    assert [e.event_type for e in await c.events(tid)] == ["identity.reference.unconfirmed"]
    # 重新提交是新任务，重新解析同一锁定母版
    c.fail = None
    again = await fragment_task(c, c.frag, "seedance-2.0")
    await c.run(again)
    assert (await c.run(again)).status == "awaiting_poll" and list(c.sent[-1][2].values()) == [c.sha]
    # 模拟模式不得留下“已接受”
    monkeypatch.setattr(type(c.gateway), "mock", property(lambda self: True))
    count = len(c.sent)
    mocked = await fragment_task(c, c.frag, "seedance-2.0")
    await c.run(mocked)
    await c.run(mocked)
    assert len(c.sent) == count
    assert [e.event_type for e in await c.events(mocked)] == ["identity.reference.not_sent"]


async def test_private_base_url_stops_before_cloud_submission(p, monkeypatch):
    c = p
    route_to(c, monkeypatch)
    monkeypatch.setattr(get_settings(), "public_base_url", "http://127.0.0.1:8000")
    await c.act({**c.ids, "action": "bind_drama", "episode_id": c.episode, "fragment_id": c.frag})
    tid = await fragment_task(c, c.frag, "seedance-2.0")
    await c.run(tid)
    assert (await c.run(tid)).status == "failed" and c.sent == []


async def test_guard_rejects_a_sheet_smuggled_as_text_or_first_frame(p, monkeypatch):
    from app.services import identity_reference_runtime as runtime
    ref = {"sheet_asset_id": 1, "sha256": p.sha, "name": "A", "layout": "front_left_right", "character_id": "c",
           "character_asset_id": 1, "look_id": "l", "look_revision": 1}
    staged = private_media.tools_input_dir(p.owner) / "0123456789ab.png"
    staged.write_bytes(p.file.read_bytes())
    token = runtime._scope.set({"refs": [ref], "files": {runtime.placeholder(ref): staged}, "sent": False})
    url = private_media.ref_url(staged)
    try:
        with runtime._expect([ref]):
            for body in ({"prompt": f"参考 {url}"}, {"first_frame": url}, {"init_image": url},
                         {"content": [{"type": "image_url", "image_url": {"url": url}, "role": "first_frame"}]}):
                with pytest.raises(IdentityReferenceError) as caught:
                    runtime.inspect_submission("POST", "https://x.test/v1/videos", {"json": body})
                assert caught.value.code == "IDENTITY_REFERENCE_NOT_SENT"
            assert runtime.inspect_submission("POST", "https://x.test/v1/videos", {"json": {"reference_images": [url]}})
    finally:
        runtime._scope.reset(token)


async def test_comfyui_workflow_needs_the_uploaded_sheet(p):
    """ComfyUI 以上传字节摘要核对；缺少任何一张母版就不提交 Workflow。"""
    from app.services import identity_reference_runtime as runtime
    ref = {"sheet_asset_id": 1, "sha256": p.sha, "name": "A", "layout": "front_left_right", "character_id": "c",
           "character_asset_id": 1, "look_id": "l", "look_revision": 1}
    assert runtime.inspect_uploads() == []  # 未绑定角色的任务不受影响
    with runtime._expect([ref]):
        runtime.note_upload(b"another image")
        with pytest.raises(IdentityReferenceError) as caught:
            runtime.inspect_uploads()
        assert caught.value.code == "IDENTITY_REFERENCE_NOT_SENT"
        runtime.note_upload(p.file.read_bytes())
        assert runtime.inspect_uploads()[0]["payload_path"] == "upload/image[1]"


async def test_catalog_tells_the_client_which_models_accept_sheets(monkeypatch):
    """模型型录的角色参考能力来自同一判断函数，前端不自行推测。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.services.media_models import catalog
    monkeypatch.setattr(catalog, "active_book", AsyncMock(return_value=None))
    monkeypatch.setattr(catalog, "pin_route", lambda cap, model: {**CLOUD, "upstream_model": model})
    monkeypatch.setattr("app.services.model_settings.get_routing_snapshot", lambda: SimpleNamespace(logical_models=[]))
    monkeypatch.setattr("app.services.model_availability.is_model_enabled", lambda *a: True)
    out = await catalog.priced_catalog(None, {"image_models": [{"id": "seedream-5.0"}, {"id": "gpt-image-2.5"}], "video_models": [{"id": "seedance-2.0"}]})
    assert [m["character_reference"]["status"] for m in out["image_models"] + out["video_models"]] == ["supported", "unsupported", "supported"]
