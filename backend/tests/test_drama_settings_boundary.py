"""FIX-001: API data contracts use no real DB, network or generation.

The ASGI app contains only the existing scripts router, with fake auth/storage.
Provider routing is tested with MockTransport, never a real inference server.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.api.drama import agents, scripts
from app.config import Settings
from app.database import get_db
from app.deps import get_current_user
from app.services import llm_client, model_settings
from app.services.model_settings import RoutingSnapshot
from app.schemas_routing import DefaultModels


@pytest.fixture
def data_app(monkeypatch):
    script = SimpleNamespace(id=1, project_id=12, name="Saved", source="Existing source",
                             summary={"seriesTitle": "Saved"}, episode_content=None,
                             params={"summary_status": "failed", "summary_error": "Provider 401"})
    project = SimpleNamespace(id=12, script=script, team_id=None, title="Saved", params={})
    db = SimpleNamespace(commit=AsyncMock(), refresh=AsyncMock())
    monkeypatch.setattr(scripts, "get_owned_drama_project", AsyncMock(return_value=project))
    # Any accidental inference or dispatch is a hard failure.
    for target in ("app.services.llm_client.chat_completions",
                   "app.services.drama.llm.chat_completions",
                   "app.services.drama.jobs.dispatch_script_summary_job",
                   "app.services.drama.jobs.dispatch_episode_scripts_job"):
        monkeypatch.setattr(target, AsyncMock(side_effect=AssertionError("Implicit generation")))
    app = FastAPI()
    app.include_router(scripts.router, prefix="/api/drama")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1)
    return app, db


async def test_read_summary_and_settings_survive_provider_401_without_llm(data_app):
    app, db = data_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/drama/scripts/12")
        assert response.status_code == 200
        assert response.json()["summary"]["seriesTitle"] == "Saved"
        assert response.json()["params"]["summary_status"] == "failed"
        db.commit.assert_not_awaited()


async def test_manual_summary_source_and_settings_save_without_llm(data_app):
    app, db = data_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for patch in ({"summary": {"seriesTitle": "Manual", "synopsis": "Stored"}},
                      {"image_style_id": "anime"}, {"source": "Manual source"}):
            response = await client.patch("/api/drama/scripts/12", json=patch)
            assert response.status_code == 200
        saved = (await client.get("/api/drama/scripts/12")).json()
        assert saved["summary"] == {"seriesTitle": "Manual", "synopsis": "Stored"}
        assert saved["params"]["image_style_id"] == "anime"
        assert saved["source"] == "Manual source"
        assert db.commit.await_count == 3


async def test_only_explicit_summary_post_uses_existing_dispatch_contract(data_app, monkeypatch):
    app, db = data_app
    project = await scripts.get_owned_drama_project()
    project.script.source = "Existing creative source with enough characters for the command."
    user = SimpleNamespace(id=1)
    app.include_router(agents.router, prefix="/api/drama")
    app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(agents, "get_owned_drama_project", AsyncMock(return_value=project))
    dispatch = AsyncMock(return_value=123)
    monkeypatch.setattr(agents, "dispatch_script_summary_job", dispatch)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/drama/scripts/12")).status_code == 200
        dispatch.assert_not_awaited()
        response = await client.post("/api/drama/agents/script_summary", json={"project_id": 12})
        assert response.status_code == 200
        assert response.json()["task_id"] == 123
        assert response.json()["status"] == "generating"
        dispatch.assert_awaited_once_with(db, user, 12)


@pytest.mark.parametrize("status", [401, 503])
async def test_local_provider_failure_without_cloud_credentials_never_falls_back(monkeypatch, status):
    settings = Settings(_env_file=None, local_text_enabled=True, local_text_model="qwen-local",
                        cloud_text_enabled=False, cloud_text_api_key="", openai_api_key="")
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr(llm_client, "get_settings", lambda: settings)
    monkeypatch.setattr(model_settings, "get_settings", lambda: settings)
    monkeypatch.setattr(model_settings, "_routing_snapshot", RoutingSnapshot([], [], DefaultModels()))
    calls = []

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(status, json={"error": {"message": "Provider rejected request"}})

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    with pytest.raises(RuntimeError, match=str(status)):
        await llm_client.chat_completions("test system", "test user", model_id="local:qwen-local")
    assert calls == ["http://127.0.0.1:1234/v1/chat/completions"]
