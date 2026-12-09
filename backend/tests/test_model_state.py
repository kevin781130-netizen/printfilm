"""模型庫狀態機：證據 × 脈絡（模型檔案版本、Runtime 身分、Workflow 版本）→ 有效狀態與派發閘門。"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services import model_state as ms
from app.services.model_state import Evidence, StateContext

T0 = datetime(2026, 12, 9, 12, 0, 0)
FULL = StateContext("files-v1", "comfyui@0.45.0", "wf@1.0.0", "sha-a")


def ev(level, minutes=0, **dims):
    values = {"artifact_fp": "files-v1", "runtime_identity": "comfyui@0.45.0", "workflow_key": "wf@1.0.0", "workflow_sha": "sha-a"}
    values.update(dims)
    return Evidence(level=level, observed_at=T0 + timedelta(minutes=minutes), **values)


def test_state_is_the_highest_current_level_and_existence_is_not_inference():
    only_files = ms.evaluate([ev("DISCOVERED", workflow_key="", workflow_sha="")], FULL)
    assert only_files["state"] == "DISCOVERED" and "INFERENCE_VERIFIED" not in only_files["reached"]
    full = ms.evaluate([ev("DISCOVERED"), ev("REGISTERED"), ev("COMPATIBLE"), ev("AVAILABLE"), ev("LOADED"), ev("INFERENCE_VERIFIED")], FULL)
    assert full["state"] == "INFERENCE_VERIFIED" and full["reached"][0] == "DISCOVERED"
    assert ms.evaluate([], FULL)["state"] == "UNKNOWN"


@pytest.mark.parametrize("changed,expected_stale", [
    ({"artifact_fp": "files-v2"}, "模型檔案變更"),
    ({"workflow_sha": "sha-b"}, "Workflow 內容變更"),
    ({"workflow_key": "wf@2.0.0"}, "Workflow 新版本"),
    ({"runtime_identity": "comfyui@0.46.0"}, "Runtime 升級"),
])
def test_changed_file_workflow_or_runtime_invalidates_old_verification(changed, expected_stale):
    rows = [ev("REGISTERED", workflow_key="", workflow_sha="", artifact_fp="", runtime_identity=""), ev("AVAILABLE"), ev("INFERENCE_VERIFIED")]
    ctx = StateContext(**{**{"artifact_fp": "files-v1", "runtime_identity": "comfyui@0.45.0", "workflow_key": "wf@1.0.0", "workflow_sha": "sha-a"}, **changed})
    result = ms.evaluate(rows, ctx)
    assert result["state"] == "REGISTERED", expected_stale        # 舊的 AVAILABLE／INFERENCE_VERIFIED 不再有效
    assert "INFERENCE_VERIFIED" in result["stale_levels"] and result["needs_reevaluation"] is True
    assert ms.dispatch_gate(result, runtime_online=True) == (False, "EVIDENCE_STALE", "CURRENT_EVIDENCE")


def test_offline_runtime_is_unconfirmed_not_claimed_as_valid():
    rows = [ev("AVAILABLE"), ev("INFERENCE_VERIFIED", minutes=5)]
    offline = StateContext(None, None, "wf@1.0.0", "sha-a")  # Runtime 沒啟動：無法確認檔案與 Runtime 身分
    result = ms.evaluate(rows, offline)
    assert result["state"] == "UNKNOWN" and result["last_known"] == "INFERENCE_VERIFIED" and not result["stale_levels"]
    assert ms.dispatch_gate(result, runtime_online=False) == (True, None, "LAST_VERIFIED_OFFLINE")
    # 離線時 Workflow 已變更：不可再以「上次已驗證」放行
    changed = ms.evaluate(rows, StateContext(None, None, "wf@1.0.0", "sha-CHANGED"))
    assert ms.dispatch_gate(changed, runtime_online=False)[0] is False


def test_never_verified_declared_item_is_configurable_but_not_dispatchable():
    registered_only = ms.evaluate([ev("REGISTERED", artifact_fp="", runtime_identity="")], StateContext(None, None, "wf@1.0.0", "sha-a"))
    assert registered_only["state"] == "REGISTERED"
    assert ms.dispatch_gate(registered_only, runtime_online=False) == (False, "RUNTIME_NOT_VERIFIED", "NONE")


def test_available_with_current_evidence_is_dispatchable_and_newer_negative_evidence_wins():
    assert ms.dispatch_gate(ms.evaluate([ev("AVAILABLE")], FULL), runtime_online=True) == (True, None, "CURRENT_EVIDENCE")
    broken = ms.evaluate([ev("AVAILABLE", minutes=0), ev("MISSING_DEPENDENCY", minutes=10)], FULL)
    assert broken["state"] == "MISSING_DEPENDENCY" and ms.dispatch_gate(broken, runtime_online=True)[0] is False
    healed = ms.evaluate([ev("MISSING_DEPENDENCY", minutes=0), ev("AVAILABLE", minutes=10)], FULL)
    assert healed["state"] == "AVAILABLE"


def test_fingerprint_is_order_independent_and_sensitive_to_content():
    a = ms.fingerprint([{"name": "a", "header": "1"}, {"name": "b", "header": "2"}])
    assert a == ms.fingerprint([{"name": "b", "header": "2"}, {"name": "a", "header": "1"}])
    assert a != ms.fingerprint([{"name": "a", "header": "1"}, {"name": "b", "header": "3"}])


# ---------------------------------------------------------------- 持久化（PostgreSQL 隔離測試庫）


async def test_evidence_is_persisted_deduplicated_and_evaluated_against_context(db_session):
    ctx = StateContext("files-v1", "comfyui@0.45.0", "wf@1.0.0", "sha-a")
    first = await ms.record_evidence(db_session, "model", "localai-image:m", "INFERENCE_VERIFIED", ctx, source="inference", detail={"sha256": "x"})
    again = await ms.record_evidence(db_session, "model", "localai-image:m", "INFERENCE_VERIFIED", ctx, source="inference")
    assert first.id == again.id and again.count == 2
    assert (await ms.subject_state(db_session, "model", "localai-image:m", ctx))["state"] == "INFERENCE_VERIFIED"
    changed_file = StateContext("files-v2", "comfyui@0.45.0", "wf@1.0.0", "sha-a")
    after = await ms.subject_state(db_session, "model", "localai-image:m", changed_file)
    assert after["state"] == "UNKNOWN" and after["stale_levels"] == ["INFERENCE_VERIFIED"]
    with pytest.raises(ValueError):
        await ms.record_evidence(db_session, "model", "x", "NOT_A_STATE", ctx, source="t")
    with pytest.raises(ValueError):
        await ms.record_evidence(db_session, "gpu", "x", "AVAILABLE", ctx, source="t")


# ---------------------------------------------------------------- Catalog：可配置 ≠ 已驗證可派發


def _snapshot():
    channel = SimpleNamespace(id="localai-image", protocol="comfyui", enabled=True, base_url="http://127.0.0.1:8188", models=["minimax-h3-image"])
    return SimpleNamespace(channels=[channel])


async def _catalog(db, monkeypatch, *, online: bool):
    from app.services.comfyui import dispatch, model_evidence, provider
    from tests.comfyui_fixtures import _object_info

    monkeypatch.setattr("app.services.model_settings.get_routing_snapshot", _snapshot)

    async def info(client, refresh=False):
        if not online:
            raise ConnectionError("offline")
        return _object_info()

    async def runtime(client):
        return "comfyui@0.45.0" if online else None

    async def identity(client, folder, name):
        return {"folder": folder, "name": name, "header": "h-" + name}
    monkeypatch.setattr(provider, "cached_object_info", info)
    monkeypatch.setattr(model_evidence, "runtime_identity", runtime)
    monkeypatch.setattr(model_evidence, "file_identity", identity)
    return await dispatch.comfyui_lora_catalog(db)


async def test_declared_lora_with_runtime_offline_and_no_evidence_is_not_dispatchable(db_session, monkeypatch):
    catalog = await _catalog(db_session, monkeypatch, online=False)
    assert catalog["loras"], "Template 宣告的相容 LoRA 應該列出"
    for lora in catalog["loras"]:
        assert lora["status"] == "DECLARED"
        assert lora["configurable"] is True and lora["selectable"] is True      # 可以先存進設定
        assert lora["dispatchable"] is False and lora["dispatch_blocker"] == "RUNTIME_NOT_VERIFIED"   # 但還不能派發
        assert lora["verification"]["state"] in {"UNKNOWN", "REGISTERED"}


async def test_present_lora_is_dispatchable_from_live_object_info_and_verified_state_comes_from_the_ledger(db_session, monkeypatch):
    from app.services.comfyui import model_evidence
    from tests.comfyui_fixtures import PDMD

    catalog = await _catalog(db_session, monkeypatch, online=True)
    pdmd = next(item for item in catalog["loras"] if item["component_id"] == PDMD)
    assert pdmd["status"] == "PRESENT" and pdmd["dispatchable"] is True and pdmd["dispatch_basis"] == "LIVE_OBJECT_INFO"
    assert pdmd["verification"]["state"] != "INFERENCE_VERIFIED"            # 存在 ≠ 真實推論通過
    # 記錄一次真實推論通過後，同一脈絡下狀態升為 INFERENCE_VERIFIED
    from app.services.comfyui.contract import template_digest
    from app.services.comfyui.workflow_registry import get_workflow_registry

    template = get_workflow_registry().get("minimax-h3-image.t2i", "1.0.0")
    lctx = StateContext(ms.fingerprint([{"folder": "loras", "name": PDMD, "header": "h-" + PDMD}]), "comfyui@0.45.0", template.key, template_digest(template.data))
    await ms.record_evidence(db_session, "lora", model_evidence.lora_subject_id("localai-image:minimax-h3-image", PDMD), "INFERENCE_VERIFIED", lctx, source="inference")
    verified = await _catalog(db_session, monkeypatch, online=True)
    assert next(i for i in verified["loras"] if i["component_id"] == PDMD)["verification"]["state"] == "INFERENCE_VERIFIED"
    # Runtime 離線後：上次已驗證 → 仍可派發（LAST_VERIFIED_OFFLINE）；沒驗證過的另一個 LoRA 不行
    offline = await _catalog(db_session, monkeypatch, online=False)
    by_name = {item["component_id"]: item for item in offline["loras"]}
    assert by_name[PDMD]["dispatchable"] is True and by_name[PDMD]["dispatch_basis"] == "LAST_VERIFIED_OFFLINE"
    other = next(name for name in by_name if name != PDMD)
    assert by_name[other]["dispatchable"] is False
