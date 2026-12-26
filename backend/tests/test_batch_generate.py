"""Step 3 批量派發 API、計畫服務與字幕開關（burn_subtitles）測試：閘門、擁有者、clean feed 契約、絕不觸發 GPU。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.services.batch_plan import BatchPlanError, BatchPlanService, STATUS, validate_gates

S1 = {"script_confirmed": True, "storyboard_confirmed": True, "turnaround_locked": True}
SKIP = {"mode": "skipped"}


def _shots(blocking="skip"):
    return [{"shot_id": "s1", "duration_sec": 5, "blocking": blocking},
            {"shot_id": "s2", "duration_sec": 3.5, "blocking": "skip"}]


def _create(svc, **kw):
    args = dict(step1=S1, step2=SKIP, shots=_shots(), burn_subtitles=True,
                model_selection={"tts": "indextts2"}, latest_blocking_job_id=None)
    args.update(kw)
    return svc.create(1, **args)


# ============================ 服務層 ============================

def test_plan_burned_default_atomic_and_never_started(tmp_path):
    svc = BatchPlanService(tmp_path)
    plan = _create(svc)
    assert plan["status"] == STATUS == "queued_awaiting_gpu_approval"
    assert plan["gpu_started"] is False and plan["subtitle_mode"] == "burned"
    d = tmp_path / "1" / plan["batch_job_id"]
    assert json.loads((d / "plan.json").read_text(encoding="utf-8"))["batch_job_id"] == plan["batch_job_id"]
    assert not (d / "cutpilot_handoff.json").exists()
    assert "cues_file" not in plan["shots"][0]
    assert [p.name for p in (tmp_path / "1").iterdir()] == [plan["batch_job_id"]]  # 無暫存殘留


def test_plan_clean_feed_defers_cutpilot_handoff_to_output_layer(tmp_path):
    plan = _create(BatchPlanService(tmp_path), burn_subtitles=False)
    assert plan["subtitle_mode"] == "clean_feed"
    assert plan["cutpilot_handoff"] == "deferred_to_output_layer"
    d = tmp_path / "1" / plan["batch_job_id"]
    # CutPilot 契約需要真實母帶 sha256——計畫期不落地，改由無字幕輸出層產出。
    assert not (d / "cutpilot_handoff.json").exists()
    assert str(tmp_path) not in json.dumps(plan)


@pytest.mark.parametrize("bad", [None, "false", 0, 1, "no"])
def test_burn_subtitles_must_be_real_bool(tmp_path, bad):
    with pytest.raises(BatchPlanError) as e:
        _create(BatchPlanService(tmp_path), burn_subtitles=bad)
    assert e.value.code == "BURN_SUBTITLES_INVALID"
    assert not (tmp_path / "1").exists()


@pytest.mark.parametrize("k", ["script_confirmed", "storyboard_confirmed", "turnaround_locked"])
@pytest.mark.parametrize("v", [False, None, "true", 1])
def test_step1_each_flag_must_be_exactly_true(tmp_path, k, v):
    with pytest.raises(BatchPlanError) as e:
        _create(BatchPlanService(tmp_path), step1={**S1, k: v})
    assert e.value.code == "STEP1_NOT_CONFIRMED" and not (tmp_path / "1").exists()


def test_step1_missing_or_garbage_rejected(tmp_path):
    for s1 in (None, {}, [], "x"):
        with pytest.raises(BatchPlanError) as e:
            _create(BatchPlanService(tmp_path), step1=s1)
        assert e.value.code == "STEP1_NOT_CONFIRMED"


def test_step2_must_be_approved_or_skipped(tmp_path):
    for s2 in (None, {}, {"mode": "pending"}, {"mode": "APPROVED"}):
        with pytest.raises(BatchPlanError) as e:
            _create(BatchPlanService(tmp_path), step2=s2)
        assert e.value.code == "STEP2_NOT_CONFIRMED"


def test_step2_approved_requires_latest_blocking_job(tmp_path):
    svc = BatchPlanService(tmp_path)
    for jid, latest in (("a" * 32, None), (None, "a" * 32), ("b" * 32, "a" * 32)):
        with pytest.raises(BatchPlanError) as e:
            _create(svc, step2={"mode": "approved", "blocking_job_id": jid}, latest_blocking_job_id=latest)
        assert e.value.code == "BLOCKING_JOB_MISMATCH"
    ok = _create(svc, step2={"mode": "approved", "blocking_job_id": "a" * 32},
                 shots=_shots("use"), latest_blocking_job_id="a" * 32)
    assert ok["gates"] == {"step1": "confirmed", "step2": "approved"}


def test_skipped_blocking_cannot_coexist_with_use(tmp_path):
    with pytest.raises(BatchPlanError) as e:
        _create(BatchPlanService(tmp_path), shots=_shots("use"))
    assert e.value.code == "STEP2_NOT_CONFIRMED"


@pytest.mark.parametrize("shots", [
    [], None, "x", [{"shot_id": "../x", "duration_sec": 1, "blocking": "skip"}],
    [{"shot_id": "a", "duration_sec": 0, "blocking": "skip"}],
    [{"shot_id": "a", "duration_sec": 16, "blocking": "skip"}],
    [{"shot_id": "a", "duration_sec": float("nan"), "blocking": "skip"}],
    [{"shot_id": "a", "duration_sec": True, "blocking": "skip"}],
    [{"shot_id": "a", "duration_sec": 1, "blocking": "maybe"}],
    [{"shot_id": "a", "duration_sec": 1, "blocking": "skip"}] * 2,
    [{"shot_id": f"s{i}", "duration_sec": 1, "blocking": "skip"} for i in range(201)],
])
def test_shot_list_validation(tmp_path, shots):
    with pytest.raises(BatchPlanError) as e:
        _create(BatchPlanService(tmp_path), shots=shots)
    assert e.value.code in ("SHOTS_INVALID",)


def test_write_failure_leaves_no_partial_dir(tmp_path, monkeypatch):
    svc = BatchPlanService(tmp_path)

    def boom(path, data):
        raise OSError("disk")

    monkeypatch.setattr(BatchPlanService, "_write_json", staticmethod(boom))
    with pytest.raises(OSError):
        _create(svc, burn_subtitles=False)
    assert list((tmp_path / "1").iterdir()) == []


def test_shot_id_rejects_trailing_newline(tmp_path):
    # `$` 在 Python re 會匹配結尾換行前——帳本/檔名等 ID 一律 \Z 明確拒收。
    svc = BatchPlanService(tmp_path)
    with pytest.raises(BatchPlanError) as e:
        _create(svc, shots=[{"shot_id": "a\n", "duration_sec": 1, "blocking": "skip"}])
    assert e.value.code == "SHOTS_INVALID"


def test_idempotent_replay_returns_same_plan(tmp_path):
    svc = BatchPlanService(tmp_path)
    first = _create(svc, burn_subtitles=False, idempotency_key="client-key-1")
    second = _create(svc, burn_subtitles=False, idempotency_key="client-key-1")
    assert second["batch_job_id"] == first["batch_job_id"]
    assert second.get("idempotent_replay") is True
    assert len(list((tmp_path / "1").iterdir())) == 1  # 沒有第二份計畫


def test_idempotency_different_payload_creates_new_plan(tmp_path):
    svc = BatchPlanService(tmp_path)
    first = _create(svc, idempotency_key="client-key-1")
    second = _create(svc, idempotency_key="client-key-1", shots=_shots("use"),
                     step2={"mode": "approved", "blocking_job_id": "a" * 32},
                     latest_blocking_job_id="a" * 32)
    assert second["batch_job_id"] != first["batch_job_id"]
    assert second.get("idempotent_replay") is None


def test_idempotency_no_key_always_creates(tmp_path):
    svc = BatchPlanService(tmp_path)
    a = _create(svc, burn_subtitles=False)
    b = _create(svc, burn_subtitles=False)
    assert a["batch_job_id"] != b["batch_job_id"]


def test_idempotency_key_validation(tmp_path):
    with pytest.raises(BatchPlanError) as e:
        _create(BatchPlanService(tmp_path), idempotency_key="")
    assert e.value.code == "IDEMPOTENCY_KEY_INVALID"


def test_project_id_validation(tmp_path):
    for pid in (0, -1, "1", True, None):
        with pytest.raises(BatchPlanError):
            BatchPlanService(tmp_path).project_root(pid)


def test_service_module_has_no_process_or_network_imports():
    import re
    for rel in ("services/batch_plan.py", "api/batch_generate.py"):
        src = (Path(__file__).parents[1] / "app" / rel).read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import|from)\s+(subprocess|socket|httpx|requests|asyncio\.subprocess|app\.services\.(comfy|gpu))", src, re.M), rel
        assert "os.system" not in src and "Popen" not in src


# ============================ HTTP 層 ============================

@pytest.fixture
def api(tmp_path):
    pytest.importorskip("jose", reason="app.deps needs python-jose (present in filmprint venv, absent in py3.11)")
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from app.api import batch_generate as mod
    from app.api import blocking as blk
    from app.api import model_options as mo
    from app.services.model_options import ModelCatalog, SelectionStore

    app = FastAPI()
    app.include_router(mod.router, prefix="/api")
    svc = BatchPlanService(tmp_path / "batches")
    store = SelectionStore(tmp_path / "sel", ModelCatalog())

    class FakeBlocking:
        latest_id: str | None = None

        def latest(self, pid):
            return {"job_id": self.latest_id} if self.latest_id else None

    fb = FakeBlocking()
    app.dependency_overrides[mod.get_plan_service] = lambda: svc
    app.dependency_overrides[mo.get_store] = lambda: store
    app.dependency_overrides[blk.get_service] = lambda: fb

    async def owned(project_id: int):
        if project_id != 1:
            raise HTTPException(status_code=404, detail={"code": "PROJECT_NOT_FOUND"})
        return project_id

    app.dependency_overrides[mo.get_owned_project_id] = owned
    return TestClient(app), tmp_path, fb


def _body(**over):
    b = {"step1": S1, "step2": SKIP, "shots": _shots(), "burn_subtitles": True}
    b.update(over)
    return b


def test_api_happy_path_default_burn_true_and_never_leaks_paths(api):
    client, tmp, _ = api
    body = _body()
    del body["burn_subtitles"]  # 預設 true
    r = client.post("/api/projects/1/batch-generate", json=body)
    assert r.status_code == 200
    j = r.json()
    assert j["status"] == "queued_awaiting_gpu_approval" and j["burn_subtitles"] is True and j["gpu_started"] is False
    assert len(j["batch_job_id"]) == 32 and str(tmp) not in r.text
    assert (tmp / "batches" / "1" / j["batch_job_id"] / "plan.json").is_file()
    assert j["model_selection"] == {}  # 未選擇時為空，不臆測


def test_api_clean_feed_defers_handoff(api):
    client, tmp, _ = api
    j = client.post("/api/projects/1/batch-generate", json=_body(burn_subtitles=False)).json()
    assert j["subtitle_mode"] == "clean_feed"
    assert j["cutpilot_handoff"] == "deferred_to_output_layer"
    assert not (tmp / "batches" / "1" / j["batch_job_id"] / "cutpilot_handoff.json").exists()


def test_api_idempotent_replay_returns_existing_plan(api):
    client, tmp, _ = api
    body = _body(burn_subtitles=False, idempotency_key="k-1")
    first = client.post("/api/projects/1/batch-generate", json=body)
    assert first.status_code == 200
    second = client.post("/api/projects/1/batch-generate", json=body)
    assert second.status_code == 200
    assert second.json()["batch_job_id"] == first.json()["batch_job_id"]
    assert second.json().get("idempotent_replay") is True
    assert len(list((tmp / "batches" / "1").iterdir())) == 1


def test_api_non_owner_404_and_nothing_written(api):
    client, tmp, _ = api
    assert client.post("/api/projects/2/batch-generate", json=_body()).status_code == 404
    assert not (tmp / "batches").exists()


def test_api_unconfirmed_gate_is_409_and_nothing_written(api):
    client, tmp, _ = api
    r = client.post("/api/projects/1/batch-generate", json=_body(step1={**S1, "turnaround_locked": False}))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "STEP1_NOT_CONFIRMED"
    r = client.post("/api/projects/1/batch-generate", json=_body(shots=_shots("use")))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "STEP2_NOT_CONFIRMED"
    assert not (tmp / "batches").exists()


def test_api_approved_blocking_must_match_latest(api):
    client, _, fb = api
    body = _body(step2={"mode": "approved", "blocking_job_id": "a" * 32}, shots=_shots("use"))
    assert client.post("/api/projects/1/batch-generate", json=body).json()["detail"]["code"] == "BLOCKING_JOB_MISMATCH"
    fb.latest_id = "a" * 32
    assert client.post("/api/projects/1/batch-generate", json=body).status_code == 200
    fb.latest_id = "b" * 32  # 改分鏡重生白模後，舊核准失效
    assert client.post("/api/projects/1/batch-generate", json=body).status_code == 409


@pytest.mark.parametrize("patch", [
    {"burn_subtitles": "false"}, {"extra": 1}, {"shots": []}, {"step1": {"script_confirmed": True}},
    {"step2": {"mode": "x"}}, {"shots": [{"shot_id": "a", "duration_sec": 1, "blocking": "skip", "path": "C:/x"}]},
])
def test_api_schema_rejects_garbage(api, patch):
    client, tmp, _ = api
    assert client.post("/api/projects/1/batch-generate", json=_body(**patch)).status_code == 422
    assert not (tmp / "batches").exists()


def test_api_snapshots_selected_models(api):
    client, tmp, _ = api
    j = client.post("/api/projects/1/batch-generate", json=_body()).json()
    assert isinstance(j["model_selection"], dict)


def test_api_never_spawns_subprocess(api, monkeypatch):
    client, _, _ = api

    def boom(*a, **k):
        raise AssertionError("subprocess must not be used")

    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(subprocess, "run", boom)
    assert client.post("/api/projects/1/batch-generate", json=_body(burn_subtitles=False)).status_code == 200


# ============================ 後期管線 burn_subtitles ============================

def test_validate_gates_is_pure_function():
    out = validate_gates(S1, SKIP, _shots(), latest_blocking_job_id=None)
    assert [s["shot_id"] for s in out] == ["s1", "s2"]
