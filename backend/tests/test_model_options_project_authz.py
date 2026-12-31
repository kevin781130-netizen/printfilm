"""W4350：model-options 端點的專案授權同時收 projects 表與 drama_projects（RED→GREEN）。

背景：get_owned_project_id 原本只查 projects 表，user 專案 3（在 drama_projects）會 404
PROJECT_NOT_FOUND，導演台「模型自選設定」整頁空白。修正後 drama_projects 專案
（同 user／admin）可透過 GET/PUT model-options 存 model-selection。
"""
from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import model_options as mo
from app.models import Project
from app.models_drama import DramaProject

OWNER = SimpleNamespace(id=1, role="user")
OTHER = SimpleNamespace(id=2, role="user")
ADMIN = SimpleNamespace(id=3, role="admin")

GENERAL_PROJECT = SimpleNamespace(id=2, user_id=1)   # projects 表，user 1 擁有
FOREIGN_GENERAL = SimpleNamespace(id=3, user_id=2)  # projects 表，user 2 擁有
DRAMA_PROJECT = SimpleNamespace(id=3, user_id=1)   # drama_projects，user 1 擁有
FOREIGN_DRAMA = SimpleNamespace(id=7, user_id=2)  # drama_projects，user 2 擁有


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


def make_client(tmp_path, monkeypatch, db, user=OWNER):
    monkeypatch.setenv("FILMPRINT_MODEL_SELECTION_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(mo.router, prefix="/api")
    app.dependency_overrides[mo.get_current_user] = lambda: user
    app.dependency_overrides[mo.get_db] = lambda: db
    return TestClient(app)


def test_model_options_accepts_owned_drama_project(tmp_path, monkeypatch):
    db = FakeDB(drama_projects={3: DRAMA_PROJECT})
    c = make_client(tmp_path, monkeypatch, db)
    r = c.get("/api/projects/3/model-options")
    assert r.status_code == 200, r.text


def test_model_options_still_accepts_owned_general_project(tmp_path, monkeypatch):
    db = FakeDB(projects={2: GENERAL_PROJECT})
    c = make_client(tmp_path, monkeypatch, db)
    r = c.get("/api/projects/2/model-options")
    assert r.status_code == 200, r.text


def test_model_options_rejects_foreign_drama_project(tmp_path, monkeypatch):
    db = FakeDB(drama_projects={7: FOREIGN_DRAMA})
    c = make_client(tmp_path, monkeypatch, db)
    assert c.get("/api/projects/7/model-options").status_code == 404


def test_model_options_rejects_foreign_general_project(tmp_path, monkeypatch):
    db = FakeDB(projects={3: FOREIGN_GENERAL})
    c = make_client(tmp_path, monkeypatch, db)
    assert c.get("/api/projects/3/model-options").status_code == 404


def test_model_options_rejects_missing_project(tmp_path, monkeypatch):
    db = FakeDB()
    c = make_client(tmp_path, monkeypatch, db)
    assert c.get("/api/projects/999/model-options").status_code == 404


def test_model_selection_put_works_for_drama_project(tmp_path, monkeypatch):
    db = FakeDB(drama_projects={3: DRAMA_PROJECT})
    c = make_client(tmp_path, monkeypatch, db)
    r = c.put("/api/projects/3/model-selection", json={"revision": 0, "selection": {"music": "ace-step"}})
    assert r.status_code == 200, r.text


def test_model_selection_put_rejects_foreign_drama_project(tmp_path, monkeypatch):
    db = FakeDB(drama_projects={7: FOREIGN_DRAMA})
    c = make_client(tmp_path, monkeypatch, db)
    r = c.put("/api/projects/7/model-selection", json={"revision": 0, "selection": {"music": "ace-step"}})
    assert r.status_code == 404


def test_model_options_admin_allowed_on_drama_project(tmp_path, monkeypatch):
    db = FakeDB(drama_projects={7: FOREIGN_DRAMA})
    c = make_client(tmp_path, monkeypatch, db, user=ADMIN)
    assert c.get("/api/projects/7/model-options").status_code == 200
