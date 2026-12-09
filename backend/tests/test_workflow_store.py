"""Workflow 匯入／審核／版本／啟用／節點信任：持久化進既有 Workflow Registry，不另建平行系統。"""
from __future__ import annotations

import copy

import pytest

from app.services.comfyui import trust, workflow_store as store
from app.services.comfyui.workflow_registry import get_workflow_registry, reset_workflow_registry
from tests.comfyui_fixtures import PDMD, _object_info

BASE = "minimax-h3-image.t2i"


def _info(**overrides):
    info = _object_info()
    for name, spec in info.items():
        spec.setdefault("python_module", "nodes")
    info["SaveImage"]["output_node"] = True
    info["MiniMaxH3ImageConditioning"]["python_module"] = "comfy_extras.nodes_minimax_h3"
    info.update(overrides)
    return info


def _body(workflow_id="my-h3-edit", **patch):
    t = get_workflow_registry().get(BASE, "1.0.0").data
    mapping = {k: copy.deepcopy(t[k]) for k in ("task_category", "output_type", "model_family", "served_model_ids", "required_models",
                                                  "parameters", "reference_media", "lora_anchors", "lora_policy", "outputs")}
    body = {"workflow_id": workflow_id, "name": "我的 Workflow", "prompt": copy.deepcopy(t["prompt"]), "mapping": mapping, "import_format": "api"}
    body.update(patch)
    return body


def _find(workflow_id, version=None):
    from app.services.comfyui.workflow_registry import WorkflowRegistryError
    try:
        return get_workflow_registry().get(workflow_id, version)
    except WorkflowRegistryError:
        return None


@pytest.fixture(autouse=True)
def _clean_registry():
    reset_workflow_registry()
    yield
    reset_workflow_registry()


# ---- 節點信任
def test_trust_classification_accepts_core_and_whitelisted_custom_but_rejects_cloud_and_unknown():
    info = {"A": {"python_module": "nodes"}, "B": {"python_module": "comfy_extras.nodes_x"}, "C": {"python_module": "custom_nodes.ph3_image_wash"},
            "D": {"python_module": "custom_nodes.evil_pack.nodes"}, "E": {"python_module": "comfy_api_nodes.nodes_openai"}, "F": {}}
    prompt = {str(i): {"class_type": c, "inputs": {}} for i, c in enumerate("ABCDEFG")}
    problems = {p["node"]: p["code"] for p in trust.check_node_trust(prompt, info, trusted_custom=frozenset({"ph3_image_wash"}))}
    assert problems == {"3": "NODE_NOT_TRUSTED", "4": "NODE_NOT_TRUSTED", "5": "NODE_NOT_TRUSTED", "6": "MISSING_NODE"}


def test_template_cannot_declare_itself_trusted():
    body = _body()
    body["mapping"]["trusted_custom_nodes"] = ["evil_pack"]
    data = store.build_template(body, "1.0.0")
    assert "trusted_custom_nodes" not in data


# ---- 映射驗證（fail closed）
@pytest.mark.parametrize("mutate,code", [
    (lambda b: b.update(workflow_id="Bad ID!"), "WORKFLOW_ID_INVALID"),
    (lambda b: b["mapping"]["parameters"]["prompt"].update(targets=[["5", "nope"]]), "ANCHOR_INVALID"),
    (lambda b: b["mapping"]["parameters"]["prompt"].update(targets=[["7", "model"]]), "ANCHOR_INVALID"),     # 連線輸入不可當參數錨點
    (lambda b: b["mapping"].update(outputs=[]), "MAPPING_INVALID"),
    (lambda b: b["mapping"].update(required_models=[]), "MAPPING_INVALID"),
    (lambda b: b["mapping"].update(served_model_ids=[]), "MAPPING_INVALID"),
    (lambda b: b["mapping"]["parameters"].update(x={"type": "script", "targets": []}), "MAPPING_INVALID"),
])
def test_build_template_rejects_bad_mappings(mutate, code):
    body = _body()
    mutate(body)
    with pytest.raises(store.WorkflowStoreError) as exc:
        store.build_template(body, "1.0.0")
    assert exc.value.code == code


# ---- 匯入 → 審核 → 啟用 → 版本
async def test_import_is_pending_not_selectable_until_approved_and_versions_are_immutable(db_session):
    row = await store.import_template(db_session, _body(), _info(), actor_id=1)
    assert (row.status, row.enabled, row.version) == ("PENDING_REVIEW", False, "1.0.0")
    assert _find("my-h3-edit") is None and _find("my-h3-edit", "1.0.0") is None   # 待審核不進 Registry
    with pytest.raises(store.WorkflowStoreError) as dup:
        await store.import_template(db_session, _body(version="1.0.0"), _info(), actor_id=1)
    assert dup.value.code == "VERSION_EXISTS"
    approved = await store.approve(db_session, "my-h3-edit", "1.0.0", _info(), actor_id=2, note="ok")
    assert (approved.status, approved.enabled, approved.reviewed_by) == ("APPROVED", True, 2)
    assert _find("my-h3-edit", "1.0.0").status == "APPROVED"
    # 第二次匯入同一 ID：自動遞增成新版本，舊版本保留
    second = await store.import_template(db_session, _body(), _info(), actor_id=1)
    assert second.version == "1.0.1"
    await store.approve(db_session, "my-h3-edit", "1.0.1", _info(), actor_id=2)
    assert _find("my-h3-edit").version == "1.0.1"      # 未指定版本 → 最新啟用版
    assert _find("my-h3-edit", "1.0.0") is not None   # 舊版仍在


async def test_disabled_version_is_not_auto_selected_but_pinned_tasks_can_still_resolve_it(db_session):
    await store.import_template(db_session, _body(), _info(), actor_id=1)
    await store.approve(db_session, "my-h3-edit", "1.0.0", _info(), actor_id=2)
    await store.import_template(db_session, _body(), _info(), actor_id=1)
    await store.approve(db_session, "my-h3-edit", "1.0.1", _info(), actor_id=2)
    await store.set_enabled(db_session, "my-h3-edit", "1.0.1", False)
    reg = get_workflow_registry()
    assert _find("my-h3-edit").version == "1.0.0"                          # 自動選擇回到仍啟用的舊版
    assert _find("my-h3-edit", "1.0.1") is not None                       # 鎖定 1.0.1 的任務仍可取回精確版本
    assert "my-h3-edit@1.0.1" not in [t.key for t in reg.active_templates()]
    await store.set_enabled(db_session, "my-h3-edit", "1.0.0", False)
    assert _find("my-h3-edit") is None


async def test_import_and_approval_refuse_untrusted_or_missing_nodes_and_offline_runtime(db_session):
    bad = _info()
    bad["KSampler"]["python_module"] = "custom_nodes.evil_pack"
    with pytest.raises(store.WorkflowStoreError) as exc:
        await store.import_template(db_session, _body(), bad, actor_id=1)
    assert exc.value.code == "WORKFLOW_CHECK_FAILED" and any(p["code"] == "NODE_NOT_TRUSTED" for p in exc.value.detail)
    cloud = _info()
    cloud["VAEDecode"]["python_module"] = "comfy_api_nodes.nodes_x"
    with pytest.raises(store.WorkflowStoreError):
        await store.import_template(db_session, _body("another-wf"), cloud, actor_id=1)
    await store.import_template(db_session, _body(), _info(), actor_id=1)
    with pytest.raises(store.WorkflowStoreError) as off:
        await store.approve(db_session, "my-h3-edit", "1.0.0", None, actor_id=2)
    assert off.value.code == "RUNTIME_OFFLINE"                                 # Runtime 離線時不可核准
    # 模型檔案不存在 → 依賴檢查失敗
    missing = _info()
    missing["UNETLoader"]["input"]["required"]["unet_name"] = [["other.safetensors"], {}]
    with pytest.raises(store.WorkflowStoreError) as dep:
        await store.approve(db_session, "my-h3-edit", "1.0.0", missing, actor_id=2)
    assert dep.value.code == "WORKFLOW_CHECK_FAILED"


async def test_tampered_row_is_rejected_at_approval_and_dropped_on_reload(db_session):
    from app.services.comfyui.workflow_registry import reload_persisted_templates
    row = await store.import_template(db_session, _body(), _info(), actor_id=1)
    await store.approve(db_session, "my-h3-edit", "1.0.0", _info(), actor_id=2)
    row.data = {**row.data, "prompt": {**row.data["prompt"], "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "x"}}}}
    await db_session.flush()
    assert await reload_persisted_templates(db_session) == 0                    # 雜湊不符 → 不載入
    assert _find("my-h3-edit", "1.0.0") is None


async def test_builtin_workflow_ids_are_reserved(db_session):
    with pytest.raises(store.WorkflowStoreError) as exc:
        await store.import_template(db_session, _body(BASE), _info(), actor_id=1)
    assert exc.value.code == "WORKFLOW_ID_RESERVED"


def test_pin_workflow_version_returns_exact_key(monkeypatch):
    from types import SimpleNamespace
    from app.services.comfyui import dispatch
    monkeypatch.setattr(dispatch, "resolve_media_route", lambda kind, model: SimpleNamespace(protocol="comfyui", upstream_model="minimax-h3-image"))
    assert dispatch.pin_workflow_version("image", "minimax-h3-image", has_reference=False) == f"{BASE}@1.0.0"
    assert dispatch.pin_workflow_version("audio", None, has_reference=False) is None
    monkeypatch.setattr(dispatch, "resolve_media_route", lambda kind, model: SimpleNamespace(protocol="openai", upstream_model="x"))
    assert dispatch.pin_workflow_version("image", "x", has_reference=False) is None


def test_every_admin_workflow_endpoint_depends_on_get_current_admin():
    from app.api.admin.workflows import router
    from app.deps import get_current_admin

    def deps(dependant):
        for sub in dependant.dependencies:
            yield sub.call
            yield from deps(sub)

    assert len(router.routes) >= 8
    for route in router.routes:
        assert get_current_admin in set(deps(route.dependant)), route.path
