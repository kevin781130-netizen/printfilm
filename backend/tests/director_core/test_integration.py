"""KNIFE 01-E integration tests：B (adapters) → A (ShotContract) → C (RevisionManager) → D (dispatcher/API)。

透過 wiring 安裝的真實 A+B+C+D 服務跑通：
- production Shot 經 B 的 production_to_contract 轉成 contract，再經 A 的 ShotContract 驗證
- 經 D 的 POST /commands（shot.update）後 C 的 revision 遞增
- 過期 expected_revision → 409 REVISION_CONFLICT
- 修改 locked 欄位 → 409 FIELD_LOCKED
- snapshot 後 restore
- 讀取 history
- 同一個 command_id 送兩次，只執行一次
- 6 種 director_mode 全部通過 validate
"""
from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.director_core.wiring  # noqa: F401  # 匯入即安裝接線（api._default）
from app.api import director_core as api
from app.deps import get_current_user
from app.director_core import adapters
from app.director_core.contract import DirectorMode, ShotContract
from app.director_core.dispatcher import ValidationFailed
from app.director_core.revisions import RevisionManager

USER = type("U", (), {"id": 42})()


async def _test_project_access(user, db, project_id) -> None:
    """K01-P1-2-FIX-2：測試用 project_access 鉤子（僅注入測試 wire，不改正式程式）。

    既有整合測試跑在無 DB 環境；正式碼已改為 fail-closed（DB 例外 → 503），
    故本測試以 fixture 注入此鉤子：只放行測試使用者 USER(id=42)，其餘一律 404。
    未弱化、未刪除任何既有斷言。"""
    from fastapi import HTTPException

    if int(getattr(user, "id", -1)) != 42:
        raise HTTPException(status_code=404, detail="Shot 專案不存在")


def base_shot(shot_id: str, **over: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "shot_id": shot_id,
        "project_id": 1,
        "director_mode": "motion_comic",
    }
    state.update(over)
    return state


@pytest.fixture
def svc():
    import app.director_core.wiring as wiring

    svc = wiring.install()
    assert api._default is svc
    # K01-P1-2-FIX-2：注入測試用授權鉤子（wiring 的 CoreServices 無 DB 授權環境）。
    svc.project_access = _test_project_access
    return svc


@pytest.fixture
def client(svc):
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: USER
    return TestClient(app, raise_server_exceptions=False)


# ------------------------------------------------------------------ B → A
def test_production_shot_adapter_output_passes_shot_contract_and_roundtrip():
    prod = {
        "shot_id": "shot_p1",
        "project_id": 3,
        "revision": 1,
        "target_duration_sec": 12.5,
        "camera": "legacy-cam",
        "approval_status": "approved",
        "execution_mode": {"model": "seedance"},
        "custom_field": {"a": 1},
    }
    contract = adapters.production_to_contract(prod)
    validated = ShotContract.model_validate(contract)
    dumped = validated.model_dump(mode="json")
    assert dumped["duration"] == 12.5
    assert dumped["camera"] == {"legacy_label": "legacy-cam"}
    assert dumped["approval_state"] == "approved"
    assert dumped["generation_profile"] == {"execution_mode": {"model": "seedance"}}
    assert dumped["extensions"]["production"]["custom_field"] == {"a": 1}
    back = adapters.contract_to_production(dumped)
    assert back["shot_id"] == "shot_p1"
    assert back["target_duration_sec"] == 12.5
    assert back["camera"] == "legacy-cam"
    assert back["approval_status"] == "approved"
    assert back["execution_mode"] == {"model": "seedance"}
    assert back["custom_field"] == {"a": 1}


def test_wiring_uses_c_revision_manager_and_a_shot_contract(svc):
    assert isinstance(svc.store, RevisionManager)
    shot = {"shot_id": "shot_w", "project_id": 1, "director_mode": "music_video", "revision": 1}
    out = svc.validator.validate(shot)
    assert out["shot_id"] == "shot_w"
    with pytest.raises(ValidationFailed):
        svc.validator.validate({"shot_id": "x"})


# ------------------------------------------------------------------ D API: shot.update
def test_shot_update_increments_revision(client, svc):
    store = svc.store
    store.create("shot_u1", base_shot("shot_u1"))
    r = client.post("/api/director-core/commands", json={
        "command_id": "c-u1", "target_object_id": "shot_u1", "operation": "shot.update",
        "expected_revision": 1, "parameters": {"changes": {"title": "t1"}},
    })
    assert r.status_code == 200
    body = r.json()
    assert body["execution_status"] == "succeeded"
    assert body["replayed"] is False
    assert body["result"]["revision"] == 2
    shot = store.get("shot_u1")
    assert shot["revision"] == 2
    assert shot["title"] == "t1"


def test_stale_expected_revision_returns_409(client, svc):
    store = svc.store
    store.create("shot_r1", base_shot("shot_r1"))
    r = client.post("/api/director-core/commands", json={
        "command_id": "c-r1", "target_object_id": "shot_r1", "operation": "shot.update",
        "expected_revision": 99, "parameters": {"changes": {"title": "x"}},
    })
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "REVISION_CONFLICT"


def test_locked_field_change_returns_409(client, svc):
    store = svc.store
    store.create("shot_l1", base_shot("shot_l1", locked_fields=["title"]))
    r = client.post("/api/director-core/commands", json={
        "command_id": "c-l1", "target_object_id": "shot_l1", "operation": "shot.update",
        "expected_revision": 1, "parameters": {"changes": {"title": "new"}},
    })
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "FIELD_LOCKED"


# ------------------------------------------------------------------ snapshot / restore
def test_snapshot_then_restore(client, svc):
    store = svc.store
    store.create("shot_s1", base_shot("shot_s1", title="t0"))
    snap = store.snapshot("shot_s1")
    r = client.post("/api/director-core/commands", json={
        "command_id": "c-s1", "target_object_id": "shot_s1", "operation": "shot.update",
        "expected_revision": 1, "parameters": {"changes": {"title": "t1"}},
    })
    assert r.status_code == 200
    assert store.get("shot_s1")["revision"] == 2
    restored = store.restore("shot_s1", snap["snapshot_id"], expected_revision=2)
    assert restored["title"] == "t0"
    assert restored["revision"] == 3
    assert store.get("shot_s1")["title"] == "t0"


# ------------------------------------------------------------------ history
def test_history_via_api(client, svc):
    store = svc.store
    store.create("shot_h1", base_shot("shot_h1"))
    r = client.post("/api/director-core/commands", json={
        "command_id": "c-h1", "target_object_id": "shot_h1", "operation": "shot.update",
        "expected_revision": 1, "parameters": {"changes": {"title": "t1"}},
    })
    assert r.status_code == 200
    r = client.get("/api/director-core/shots/shot_h1/history")
    assert r.status_code == 200
    body = r.json()
    assert body["shot_id"] == "shot_h1"
    kinds = [e["kind"] for e in body["history"]]
    assert "create" in kinds and "change" in kinds


# ------------------------------------------------------------------ idempotency
def test_same_command_id_executes_once(client, svc):
    store = svc.store
    store.create("shot_i1", base_shot("shot_i1"))
    cmd = {"command_id": "cmd-i1", "target_object_id": "shot_i1", "operation": "shot.update",
           "expected_revision": 1, "parameters": {"changes": {"title": "t1"}}}
    r1 = client.post("/api/director-core/commands", json=cmd)
    r2 = client.post("/api/director-core/commands", json=cmd)
    assert r1.status_code == 200 and r1.json()["replayed"] is False
    assert r2.status_code == 200 and r2.json()["replayed"] is True
    assert store.get("shot_i1")["revision"] == 2


# ------------------------------------------------------------------ 6 director modes
@pytest.mark.parametrize("mode", [m.value for m in DirectorMode])
def test_all_six_director_modes_validate(client, mode):
    r = client.post("/api/director-core/shots/validate", json={
        "shot": {"shot_id": "shot_m", "project_id": 1, "director_mode": mode, "revision": 1},
    })
    assert r.status_code == 200
    assert r.json()["valid"] is True


# ------------------------------------------------------------------ wiring auto-install (K01-E-FIX)
def test_import_app_main_installs_wiring_without_manual_import():
    """只 import app.main（不手動 import wiring）時，接線必須已生效。"""
    import subprocess
    import sys
    from pathlib import Path

    backend_dir = Path(__file__).resolve().parents[2]
    code_lines = [
        "import sys",
        "sys.path.insert(0, %r)" % (str(backend_dir),),
        "import app.main",
        "from app.api import director_core as api",
        "assert api._default is not None, 'wiring not installed by import app.main'",
        "from fastapi import FastAPI",
        "from fastapi.testclient import TestClient",
        "from app.deps import get_current_user",
        "app = FastAPI()",
        "app.include_router(api.router, prefix='/api')",
        "app.dependency_overrides[get_current_user] = lambda: type('U', (), {'id': 1})()",
        "c = TestClient(app)",
        "r = c.get('/api/director-core/modules')",
        "assert r.status_code != 503, r.status_code",
    ]
    code = "\n".join(code_lines)
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, (res.stdout, res.stderr)
