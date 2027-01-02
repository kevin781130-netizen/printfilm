"""W4355：generate-character / generate-scene 必須依專案影像模型選擇（fineview-h3i-v2 → ComfyUI）出圖，
而不是一律走 tela CLI 預設 checkpoint。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import director_workflow as dw
from app.services import tela_serve_client as tela

OWNER = SimpleNamespace(id=1, role="user")


class FakeDB:
    async def get(self, model, pid):
        return SimpleNamespace(id=int(pid), user_id=1)


def make_client(tmp_path, monkeypatch):
    monkeypatch.setattr(dw, "STATIC_ROOT", tmp_path)
    app = FastAPI()
    app.include_router(dw.router, prefix="/api")
    app.dependency_overrides[dw.get_current_user] = lambda: OWNER
    app.dependency_overrides[dw.get_db] = lambda: FakeDB()
    return TestClient(app)


def _spy(monkeypatch, name):
    seen = {}

    def fake(*args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs

    monkeypatch.setattr(dw.tela, name, fake)
    return seen


def test_character_uses_comfy_renderer_when_image_model_is_fineview(tmp_path, monkeypatch):
    monkeypatch.setattr(dw, "_project_image_model", lambda pid: "fineview-h3i-v2")
    sentinel = lambda *a, **k: None  # noqa: E731
    monkeypatch.setattr(dw, "_still_renderer_for", lambda model: sentinel)
    seen = _spy(monkeypatch, "render_character")
    r = make_client(tmp_path, monkeypatch).post("/api/director-workflow/generate-character/3", json={
        "role_slot": 1, "name": "阿明", "description": "28 歲男性", "confirm_gpu": True})
    assert r.status_code == 200, r.text
    assert seen["kwargs"]["still_renderer"] is sentinel


def test_scene_uses_comfy_renderer_when_image_model_is_fineview(tmp_path, monkeypatch):
    monkeypatch.setattr(dw, "_project_image_model", lambda pid: "fineview-h3i-v2")
    sentinel = lambda *a, **k: None  # noqa: E731
    monkeypatch.setattr(dw, "_still_renderer_for", lambda model: sentinel)
    seen = _spy(monkeypatch, "render_scene")
    r = make_client(tmp_path, monkeypatch).post("/api/director-workflow/generate-scene/3", json={
        "scene_slot": 1, "name": "便利店", "description": "夜間", "confirm_gpu": True})
    assert r.status_code == 200, r.text
    assert seen["kwargs"]["still_renderer"] is sentinel


def test_no_selection_keeps_tela_default(tmp_path, monkeypatch):
    monkeypatch.setattr(dw, "_project_image_model", lambda pid: None)
    seen = _spy(monkeypatch, "render_character")
    r = make_client(tmp_path, monkeypatch).post("/api/director-workflow/generate-character/3", json={
        "role_slot": 1, "name": "阿明", "description": "x", "confirm_gpu": True})
    assert r.status_code == 200, r.text
    assert seen["kwargs"].get("still_renderer") is None


def test_still_renderer_for_unknown_model_is_none():
    assert dw._still_renderer_for("some-unknown-model") is None
    assert dw._still_renderer_for(None) is None
    assert callable(dw._still_renderer_for("fineview-h3i-v2"))


def test_render_character_calls_still_renderer_for_sheet_and_head(tmp_path):
    from PIL import Image
    calls = []

    def still(prompt, size, out_path):
        calls.append((size, prompt))
        Image.new("RGB", size, (9, 9, 9)).save(out_path, "PNG")

    tela.render_character(tmp_path, 1, "阿明", "28 歲男性", still_renderer=still,
                          runner=lambda cmd: (_ for _ in ()).throw(AssertionError("tela CLI must not run")))
    assert [c[0] for c in calls] == [(2304, 1536), (1024, 1024)]
    assert (tmp_path / "role1_sheet.png").is_file() and (tmp_path / "role1_head.png").is_file()


def test_render_scene_calls_still_renderer(tmp_path):
    from PIL import Image
    calls = []

    def still(prompt, size, out_path):
        calls.append(size)
        Image.new("RGB", size, (9, 9, 9)).save(out_path, "PNG")

    out = tmp_path / "scene1_main.png"
    tela.render_scene(out, "便利店", "夜間", "冷光", "main", still_renderer=still,
                      runner=lambda cmd: (_ for _ in ()).throw(AssertionError("tela CLI must not run")))
    assert calls == [(1536, 1024)] and out.is_file()


def test_ref_image_with_comfy_renderer_is_rejected(tmp_path):
    import pytest
    with pytest.raises(tela.TelaRenderError):
        tela.render_character(tmp_path, 1, "a", "b", ref_image_path="x.png",
                              still_renderer=lambda *a: None)
