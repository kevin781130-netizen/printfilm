"""G3-S4：首幀生成與核准路由。TestClient＋假 adapter（假 executor/gate），不碰 GPU/ComfyUI、不連真 DB。

寫入一律走 S4a canvas save(trusted_first_frame_write=True)——以 spy 驗證 kwarg，另以真
canvas.service.save（假 DB＋真 decode/CAS）驗證 trusted 路徑端到端保留 first_frame。
"""
from __future__ import annotations

import hashlib
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.printfilm_studio import production_routes as pr
from app.services import storage

SID = "shot-01"
PNG = b"\x89PNG\r\n\x1a\n" + b"FIRSTFRAME-BYTES" * 4
PNG2 = b"\x89PNG\r\n\x1a\n" + b"SECOND-FRAME-BYTES" * 4
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


def base_document():
    shot = {"approval_status": "approved", "execution_mode": "video", "revision": 2,
            "previs": {"sha256": sha(b"P"), "artifact_path": "generated/p7/previs.png", "stale": False}}
    return {"version": 1, "nodes": [], "edges": [],
            "production": {"schema_version": 1, "project_id": 7, "assets": {}, "shots": {SID: shot}}}


class FakeDB:
    def __init__(self, document, version=4):
        self.row = SimpleNamespace(id=11, project_id=7, team_id=1, document=document, document_version=version)
        self.commits = 0

    async def scalar(self, stmt):
        from sqlalchemy.sql.dml import Update as SAUpdate

        if isinstance(stmt, SAUpdate):
            # 真實 CAS 語義：把 update values 套到 row（select → row；update returning id）。
            params = stmt.compile().params
            if "document" in params:
                self.row.document = params["document"]
            if "document_version" in params:
                self.row.document_version = params["document_version"]
            return self.row.id
        return self.row

    async def commit(self):
        self.commits += 1

    async def refresh(self, row):
        pass

    async def rollback(self):
        pass


class Env:
    """TestClient＋假 DB／假 project_for／spy save／假 adapter factory（絕不觸發 GPU 路徑）。"""

    def __init__(self, tmp_path, monkeypatch):
        self.static_root = tmp_path / "static"
        self.static_root.mkdir()
        monkeypatch.setattr(storage, "STATIC_ROOT", str(self.static_root))
        monkeypatch.setattr(pr, "ensure_enabled", lambda: None)

        self.db = FakeDB(base_document())
        app = FastAPI()
        app.include_router(pr.router)
        app.dependency_overrides[pr.get_db] = lambda: self.db
        self.user = SimpleNamespace(id=9, email="owner@x.test")
        app.dependency_overrides[pr.get_current_user] = lambda: self.user
        self.client = TestClient(app)

        import app.printfilm_studio.sharing as sharing

        async def fake_project_for(db, project_id, user, *, lock=False):
            return SimpleNamespace(id=project_id, team_id=1)

        monkeypatch.setattr(sharing, "project_for", fake_project_for)

        import app.printfilm_studio.canvas.service as canvas_service

        self.saves = []
        real_save = canvas_service.save

        async def spy_save(db, project, user, document, expected_version, **kw):
            self.saves.append({"document": deepcopy(document), "expected_version": expected_version, **kw})
            self.db.row.document = deepcopy(document)  # 模擬持久化：下一個請求讀得到新狀態
            self.db.row.document_version = expected_version + 1
            return SimpleNamespace(id=11, document=deepcopy(document), document_version=expected_version + 1)

        monkeypatch.setattr(canvas_service, "save", spy_save)
        self.real_save = real_save

        import app.printfilm_studio.project_paths as project_paths

        self.refs = {}

        def fake_resolve(project_id, value, *, is_url=False, **kw):
            if is_url:
                rel = str(value).removeprefix("/static/")
                target = self.refs.get(rel)
                if target is None:
                    import app.printfilm_studio.project_paths as pp
                    raise pp.ProjectPathError()  # 真類別無參數建構
                return target
            target = tmp_path / str(value)
            if not target.is_file():
                import app.printfilm_studio.project_paths as pp
                raise pp.ProjectPathError()
            return target

        monkeypatch.setattr(project_paths, "resolve_project_file", fake_resolve)

        self.calls = []

        def fake_factory():
            def generate(**kw):
                self.calls.append(kw)
                png_rel = kw["client_request_id"]
                png = self.static_root / "generated" / f"p{kw['project_id']}" / "first_frames" / f"{png_rel}.png"
                png.parent.mkdir(parents=True, exist_ok=True)
                data = PNG if kw.get("client_request_id") == "crid-1" else PNG2
                png.write_bytes(data)
                return {"png_path": str(png), "sha256": sha(data), "width": 1024, "height": 576,
                        "generated_at": 1700000000.0, "client_request_id": png_rel}
            return SimpleNamespace(generate=generate)

        monkeypatch.setattr(pr, "_new_first_frame_adapter", fake_factory)

    # -- helpers ------------------------------------------------------------
    def generate(self, shot_id=SID, **over):
        body = {"prompt": "一鏈銀色光斑劃過鏡面", "aspect_ratio": "16:9", "client_request_id": "crid-1"}
        body.update(over)
        return self.client.post(f"/printfilm-studio/projects/7/production/shots/{shot_id}/first-frame", json=body)

    def approve(self, sha256, decision="approve", shot_id=SID):
        return self.client.post("/printfilm-studio/projects/7/production/first-frame/approve", json={
            "shot_id": shot_id, "decision": decision, "expected_first_frame_sha256": sha256})

    def saved_shot(self):
        doc = self.saves[-1]["document"]
        return doc["production"]["shots"][SID]["first_frame"]


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def test_generate_persists_first_frame_and_trusted_save(env):
    r = env.generate()
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["shot_id"] == SID and data["document_version"] == 5
    ff = data["first_frame"]
    assert ff["sha256"] == sha(PNG) and ff["width"] == 1024 and ff["height"] == 576
    assert ff["media_url"] == "/static/generated/p7/first_frames/crid-1.png"
    assert ff["approval_state"] == "pending" and ff["stale"] is False and ff["stale_reason"] == ""
    assert ff["generation"]["status"] == "succeeded"
    assert "artifact_path" not in ff and "client_request_id" not in ff  # 對外視圖不含伺服端路徑
    # 落庫（spy save）：trusted_first_frame_write 必為 True，且記錄 artifact_path=S1 原生絕對路徑
    assert len(env.saves) == 1
    assert env.saves[0]["trusted_first_frame_write"] is True
    assert env.saves[0]["expected_version"] == 4
    stored = env.saved_shot()
    assert stored["artifact_path"].endswith("first_frames\\crid-1.png") or stored["artifact_path"].endswith("first_frames/crid-1.png")
    assert stored["sha256"] == sha(PNG) and stored["generation"]["client_request_id"] == "crid-1"
    # 呼叫 S1 的參數直通
    assert env.calls[0]["prompt"].startswith("一鏈") and env.calls[0]["aspect_ratio"] == "16:9"


def test_generate_pending_not_approved(env):
    env.generate()
    from app.printfilm_studio.production_pipeline import first_frame_is_approved
    doc = env.saves[-1]["document"]
    shot = doc["production"]["shots"][SID]
    assert shot["first_frame"]["approval_state"] == "pending"
    assert shot["first_frame"]["approved_sha256"] is None
    assert first_frame_is_approved(shot) is False  # 未核准：S3 派發閘門會擋


def test_approve_then_idempotent_replay(env):
    env.generate()
    r1 = env.approve(sha(PNG))
    assert r1.status_code == 200, r1.text
    assert r1.json()["first_frame"]["approval_state"] == "approved"
    assert env.saves[-1]["document"]["production"]["shots"][SID]["first_frame"]["approver"] == "owner@x.test"
    before = len(env.saves)
    r2 = env.approve(sha(PNG))  # 同決策＋同 sha → S2 冪等回放：狀態值不變（路由端允許 CAS 重存相同內容）
    assert r2.status_code == 200, r2.text
    assert r2.json()["first_frame"]["approval_state"] == "approved"
    assert r2.json()["first_frame"]["sha256"] == sha(PNG)
    stored2 = env.saved_shot()
    assert stored2["approval_state"] == "approved" and stored2["sha256"] == sha(PNG)
    assert stored2["approver"] == "owner@x.test"  # 冪等：approver 不被覆寫


def test_approve_sha_mismatch_409(env):
    env.generate()
    r = env.approve("f" * 64)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "STALE_FIRST_FRAME"
    assert env.saves[-1]["document"]["production"]["shots"][SID]["first_frame"]["approval_state"] == "pending"


def test_reject_and_reapprove_resets(env):
    env.generate()
    r = env.approve(sha(PNG), decision="reject")
    assert r.status_code == 200, r.text
    ff = env.saves[-1]["document"]["production"]["shots"][SID]["first_frame"]
    assert ff["approval_state"] == "rejected" and ff["approved_sha256"] is None
    r2 = env.approve(sha(PNG), decision="rejected")  # 別名正規化
    assert r2.status_code == 200 and r2.json()["first_frame"]["approval_state"] == "rejected"
    # 重新生成（同 crid → 冪等回放；改 crid → 新 sha 重置核准）
    body = {"prompt": "p2", "client_request_id": "crid-2"}
    r3 = env.generate(**body)
    assert r3.status_code == 200
    ff2 = env.saves[-1]["document"]["production"]["shots"][SID]["first_frame"]
    assert ff2["sha256"] == sha(PNG2) and ff2["approval_state"] == "pending"  # sha 變更→核准重置
    # 同 sha 再生不重置：crid-1 冪等再生（S2 保留核准）
    r4 = env.generate(prompt="p3", client_request_id="crid-2")
    assert r4.status_code == 200
    ff3 = env.saves[-1]["document"]["production"]["shots"][SID]["first_frame"]
    assert ff3["sha256"] == sha(PNG2) and ff3["approval_state"] == "pending"  # 同 sha、原本 pending→維持


def test_invalid_decision_422(env):
    env.generate()
    r = env.client.post("/printfilm-studio/projects/7/production/first-frame/approve", json={
        "shot_id": SID, "decision": "maybe", "expected_first_frame_sha256": sha(PNG)})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "INVALID_FIRST_FRAME_DECISION"


def test_generate_unknown_shot_404(env):
    r = env.generate(shot_id="nope")
    assert r.status_code == 404, r.text
    assert r.json()["detail"]["code"] == "SHOT_NOT_FOUND"


def test_reference_media_url_resolved_and_bad_url_422(env):
    ref = env.static_root / "generated" / "p7" / "refs" / "a.png"
    ref.parent.mkdir(parents=True, exist_ok=True)
    ref.write_bytes(PNG)
    env.refs["generated/p7/refs/a.png"] = ref
    r = env.generate(reference_media_urls=["/static/generated/p7/refs/a.png"])
    assert r.status_code == 200
    assert env.calls[-1]["reference_paths"] == [str(ref)]
    r2 = env.generate(reference_media_urls=["/static/generated/p7/refs/missing.png"])
    assert r2.status_code == 422
    assert r2.json()["detail"]["code"] == "PATH_OUTSIDE_PROJECT"


def test_legacy_director_route_unchanged(env):
    r = env.client.patch(f"/printfilm-studio/projects/7/production/shots/{SID}/director", json={"approval_status": "approved"})
    assert r.status_code == 200, r.text
    assert r.json()["shot"]["approval_status"] == "approved"


def test_real_canvas_save_trusted_path_keeps_first_frame(tmp_path, monkeypatch):
    """真 canvas.service.save（真 decode＋CAS，假 DB）：trusted=True 端到端保留 first_frame。"""
    from app.printfilm_studio.canvas.service import save
    from app.printfilm_studio.production_pipeline import set_first_frame
    import app.printfilm_studio.sharing as sharing

    async def fake_project_for(db, project_id, user, *, lock=False):
        return SimpleNamespace(id=project_id, team_id=1)

    monkeypatch.setattr(sharing, "project_for", fake_project_for)
    doc, version = base_document(), 4
    record = {"sha256": sha(PNG), "media_url": "/static/generated/p7/first_frames/crid-1.png",
              "artifact_path": "generated/p7/first_frames/crid-1.png", "width": 1024, "height": 576,
              "generated_at": 1700000000.0, "client_request_id": "crid-1",
              "generation": {"client_request_id": "crid-1", "status": "succeeded"}, "stale": False, "stale_reason": ""}
    new_doc, ff = set_first_frame(doc, project_id=7, shot_id=SID, first_frame=record)
    db = FakeDB(doc, version)
    project = SimpleNamespace(id=7, team_id=1)
    user = SimpleNamespace(id=9, email="owner@x.test")
    row = save.__wrapped__ if hasattr(save, "__wrapped__") else save  # noqa: F841
    import asyncio

    saved = asyncio.run(save(db, project, user, new_doc, version, trusted_first_frame_write=True))
    assert saved.document_version == 5
    kept = saved.document["production"]["shots"][SID]["first_frame"]
    assert kept["sha256"] == sha(PNG) and kept["approval_state"] == "pending"  # 經 decode 後仍在
    assert kept["generation"]["status"] == "succeeded"
