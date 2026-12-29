"""W4123：導演台工作流端點對一般 projects 表專案的授權（RED→GREEN）。

背景：#W4117/#W4118 的 /api/director-workflow/{status,plan,render,assemble,inpaint}
以 _require_drama_project_access（只查 drama_projects）做 project_id 授權，
但前端 DirectorConsole 帶的是一般專案（projects 表）id——
projects 表有 id=2（user 1 擁有），drama_projects 為空，導致 /status/2 等一律 404。

修正目標：授權同時收兩表（drama_projects 或 projects），
擁有者（或 admin）通過；不符或不存在仍一律 404（不洩漏存在性）。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api import director_core as core_api
from app.api import director_workflow as dw
from app.models import Project
from app.models_drama import DramaProject

OWNER = SimpleNamespace(id=1, role="user")
OTHER = SimpleNamespace(id=2, role="user")
ADMIN = SimpleNamespace(id=3, role="admin")

GENERAL_PROJECT = SimpleNamespace(id=2, user_id=1)   # projects 表，user 1 擁有
FOREIGN_PROJECT = SimpleNamespace(id=3, user_id=2)  # projects 表，user 2 擁有
DRAMA_PROJECT = SimpleNamespace(id=7, user_id=1)    # drama_projects，user 1 擁有


class FakeDB:
    """db.get(model, pid)：DramaProject 與 Project 分別查各自表。"""

    def __init__(self, drama_projects=None, projects=None) -> None:
        self.drama_projects = dict(drama_projects or {})
        self.projects = dict(projects or {})

    async def get(self, model, pid):
        pid = int(pid)
        if model is DramaProject:
            return self.drama_projects.get(pid)
        if model is Project:
            return self.projects.get(pid)
        return None


def _plan_body(**kw):
    base = {"mode": "mv", "models": ["m1"], "allowed_models": ["m1"],
            "project_id": 2,
            "shots": [{"shot_no": 1, "prompt": "p", "duration_s": 5}]}
    base.update(kw)
    return base


def make_client(tmp_path, monkeypatch, db, user=OWNER):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    app = FastAPI()
    app.include_router(dw.router, prefix="/api")
    app.dependency_overrides[dw.get_current_user] = lambda: user
    app.dependency_overrides[dw.get_db] = lambda: db
    return TestClient(app)


# ------------------------------------------------------------------ status：一般專案不再 404
def test_status_accepts_owned_general_project(tmp_path, monkeypatch):
    db = FakeDB(projects={2: GENERAL_PROJECT})
    c = make_client(tmp_path, monkeypatch, db)
    r = c.get("/api/director-workflow/status/2")
    assert r.status_code == 200, r.text
    assert r.json()["generated"] == []


def test_status_still_404_for_foreign_general_project(tmp_path, monkeypatch):
    db = FakeDB(projects={3: FOREIGN_PROJECT})
    c = make_client(tmp_path, monkeypatch, db)
    assert c.get("/api/director-workflow/status/3").status_code == 404


def test_status_still_404_for_missing_project(tmp_path, monkeypatch):
    c = make_client(tmp_path, monkeypatch, FakeDB())
    assert c.get("/api/director-workflow/status/999").status_code == 404


def test_status_admin_allowed_on_general_project(tmp_path, monkeypatch):
    db = FakeDB(projects={2: GENERAL_PROJECT})
    c = make_client(tmp_path, monkeypatch, db, user=ADMIN)
    assert c.get("/api/director-workflow/status/2").status_code == 200


# ------------------------------------------------------------------ plan：一般專案通過授權
def test_plan_passes_authorization_for_owned_general_project(tmp_path, monkeypatch):
    db = FakeDB(projects={2: GENERAL_PROJECT})
    c = make_client(tmp_path, monkeypatch, db)
    r = c.post("/api/director-workflow/plan", json=_plan_body())
    assert r.status_code == 200, r.text


def test_plan_still_404_for_foreign_general_project(tmp_path, monkeypatch):
    db = FakeDB(projects={3: FOREIGN_PROJECT})
    c = make_client(tmp_path, monkeypatch, db)
    r = c.post("/api/director-workflow/plan", json=_plan_body(project_id=3))
    assert r.status_code == 404


# ------------------------------------------------------------------ 直接測 _require_drama_project_access
def test_require_drama_project_access_accepts_general_project():
    db = FakeDB(projects={2: GENERAL_PROJECT})
    asyncio.run(core_api._require_drama_project_access(OWNER, db, 2))


def test_require_drama_project_access_accepts_drama_project():
    db = FakeDB(drama_projects={7: DRAMA_PROJECT})
    asyncio.run(core_api._require_drama_project_access(OWNER, db, 7))


def test_require_drama_project_access_rejects_foreign_general_project():
    db = FakeDB(projects={3: FOREIGN_PROJECT})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(core_api._require_drama_project_access(OWNER, db, 3))
    assert exc.value.status_code == 404


def test_require_drama_project_access_rejects_missing():
    db = FakeDB()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(core_api._require_drama_project_access(OWNER, db, 999))
    assert exc.value.status_code == 404
