"""W3907: production dispatch wiring outside the GPU stage (spec D:/AI/tmp/DISPATCH_WIRING_SPEC.md).

A: handlers._run_studio_generation hands execute_generation a trusted registry / authorization / route log.
B: real routes are registered from settings only (default off, construct-only, idempotent, once at startup).
C: the backend (never the request) maps model_id -> fl2va_manifest_id from a fixed registered list.
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import fl2va_real_route as real_routes
from app.services import studio_generation as studio
from app.services.fl2va_dispatch import Fl2vaDispatchError, GpuAuthorization
from app.services.fl2va_manifest import Fl2vaManifestRegistry
from app.services.fl2va_route_log import RouteLog
from app.services.tasks import handlers
from tests.test_studio_generation import studio as studio_db  # noqa: F401  (sqlite fixture)

APP = Path(__file__).resolve().parents[1] / "app"
GRANT, ROUTING, REAL, WORKFLOW, COMFY, LOG = (f"FILMPRINT_FL2VA_{n}" for n in
                                              ("GPU_GRANT", "ROUTING", "REAL_ROUTE", "WORKFLOW", "COMFY_URL", "ROUTE_LOG"))
BASELINE = ("minimax-h3-fl2va", "minimax-h3-ref2va-comfyui")


def rt():
    from app.services import fl2va_runtime
    return fl2va_runtime


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    for name in (GRANT, ROUTING, REAL, WORKFLOW, COMFY):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(LOG, str(tmp_path / "logs" / "fl2va_route.log"))
    real_routes.clear()
    try:
        rt().reset_for_tests()
    except ImportError:
        pass
    yield
    real_routes.clear()
    try:
        rt().reset_for_tests()
    except ImportError:
        pass


# ------------------------------------------------------------------ A
async def test_handler_passes_trusted_dependencies(monkeypatch):
    seen = {}

    async def spy(task, **kwargs):
        seen.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(studio, "execute_generation", spy)
    monkeypatch.setenv(GRANT, "operator-a")
    assert await handlers._run_studio_generation(SimpleNamespace(id=1)) == {"ok": True}
    assert isinstance(seen["fl2va_registry"], Fl2vaManifestRegistry)
    assert isinstance(seen["fl2va_log"], RouteLog)
    assert type(seen["fl2va_authorization"]) is GpuAuthorization and seen["fl2va_authorization"].granted_by == "operator-a"


def test_authorization_defaults_to_refusal_and_needs_a_real_operator_name(monkeypatch):
    assert rt().get_authorization() is None
    for blank in ("", "   ", "\n"):
        monkeypatch.setenv(GRANT, blank)
        assert rt().get_authorization() is None
    monkeypatch.setenv(GRANT, " op-1 ")
    assert rt().get_authorization() == GpuAuthorization(granted_by="op-1")


def test_registry_is_a_singleton_with_the_baseline_manifests_and_no_loras():
    r = rt().get_registry()
    assert r is rt().get_registry()
    assert sorted(r.entries()) == sorted(BASELINE)
    for mid in BASELINE:
        assert r.get(mid)["lora_refs"] == []


def test_route_log_is_created_inside_an_existing_directory(tmp_path):
    log = rt().get_route_log()
    assert isinstance(log, RouteLog) and log is rt().get_route_log()
    assert log.path == tmp_path / "logs" / "fl2va_route.log" and log.path.is_file()


class FakeAdapter:
    def __init__(self):
        self.calls = []

    def resolve_channel(self, model_id):
        from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID
        return LOCAL_COMFYUI_VIDEO_CHANNEL_ID

    async def submit_video(self, **kw):
        self.calls.append(kw)
        return "fake-comfy-task"


def _task_session(monkeypatch, params):
    run = SimpleNamespace(id=3, user_id=4, kind="video", tool_id="t2v", prompt="rainy alley", params=params)
    task = SimpleNamespace(id=5, requested_by=4, payload={"run_id": 3}, result_payload=None, provider_task_id=None)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def get(self, model, pk, **kw):
            return {studio.ToolRun: run, studio.TaskRun: task, studio.User: SimpleNamespace(id=4)}[model]

        async def commit(self):
            pass

    async def event(*a, **k):
        pass

    monkeypatch.setattr(studio, "AsyncSessionLocal", Session)
    monkeypatch.setattr(studio, "append_task_event", event)
    return task


def _params(**over):
    p = {"fl2va_manifest_id": "minimax-h3-fl2va", "duration": "5s", "resolution": "480p", "ratio": "9:16", "model_id": "MiniMax-H3"}
    p.update(over)
    return p


async def test_handler_refuses_without_a_server_side_grant(monkeypatch):
    task = _task_session(monkeypatch, _params())
    real_routes.register(real_routes.RealRoute(route_id="r", engine="minimax-h3-fl2va-comfyui", manifest_id="minimax-h3-fl2va",
                                               est_cost=1.0, adapter=FakeAdapter()))
    with pytest.raises(Fl2vaDispatchError) as e:
        await handlers._run_studio_generation(task)
    assert e.value.cause == "GPU_NOT_ENABLED"


async def test_handler_dispatches_to_a_registered_real_route_when_granted(monkeypatch):
    task = _task_session(monkeypatch, _params())
    adapter = FakeAdapter()
    real_routes.register(real_routes.RealRoute(route_id="r", engine="minimax-h3-fl2va-comfyui", manifest_id="minimax-h3-fl2va",
                                               est_cost=1.0, adapter=adapter))
    monkeypatch.setenv(GRANT, "operator-a")
    data = await handlers._run_studio_generation(task)
    assert data == {"awaiting_poll": True}
    assert task.provider_task_id == "fake-comfy-task"
    assert len(adapter.calls) == 1 and adapter.calls[0]["prompt"] == "rainy alley"
    assert rt().get_route_log().path.read_text(encoding="utf-8").strip()


async def test_payload_cannot_carry_the_authorization(monkeypatch):
    task = _task_session(monkeypatch, _params(gpu_authorized=True, granted_by="attacker"))
    task.payload.update(gpu_authorized=True, granted_by="attacker")
    adapter = FakeAdapter()
    real_routes.register(real_routes.RealRoute(route_id="r", engine="minimax-h3-fl2va-comfyui", manifest_id="minimax-h3-fl2va",
                                               est_cost=1.0, adapter=adapter))
    with pytest.raises(Fl2vaDispatchError) as e:
        await handlers._run_studio_generation(task)
    assert e.value.cause == "GPU_NOT_ENABLED" and adapter.calls == []


def test_execute_generation_signature_is_unchanged():
    sig = inspect.signature(studio.execute_generation)
    assert list(sig.parameters) == ["task", "fl2va_registry", "fl2va_authorization", "fl2va_log"]
    assert all(p.default is None for n, p in sig.parameters.items() if n != "task")


# ------------------------------------------------------------------ B
def test_real_routes_default_off_and_never_construct_an_adapter(monkeypatch, tmp_path):
    from app.services import comfyui_h3_video

    wf = tmp_path / "wf.json"
    wf.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(WORKFLOW, str(wf))          # fully configured, but the enabling flag is not set

    calls = []                                     # a spy, not a raise: startup swallows exceptions by design
    monkeypatch.setattr(comfyui_h3_video, "ComfyUiH3VideoAdapter", lambda *a, **k: calls.append("adapter"))
    monkeypatch.setattr(rt(), "_h3_route_adapter_class", lambda: calls.append("class"))
    assert rt().register_real_routes_from_settings() == 0
    assert calls == []
    assert real_routes.registered() == ()


def test_real_route_registers_once_without_touching_the_network(monkeypatch, tmp_path, caplog):
    import urllib.request
    from app.services.comfyui_h3_video import ComfyUiH3VideoAdapter

    def no_net(*a, **k):
        raise AssertionError("registration must not connect")

    monkeypatch.setattr(urllib.request, "urlopen", no_net)
    wf = tmp_path / "wf.json"
    wf.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(REAL, "1")
    monkeypatch.setenv(WORKFLOW, str(wf))
    monkeypatch.setenv(COMFY, "http://127.0.0.1:8189")
    assert rt().register_real_routes_from_settings() == 1
    caplog.clear()
    assert rt().register_real_routes_from_settings() == 0        # idempotent: skipped before any duplicate-id error
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    (route,) = real_routes.registered()
    assert isinstance(route.adapter, ComfyUiH3VideoAdapter)
    assert route.manifest_id == "minimax-h3-fl2va" and route.engine == "minimax-h3-fl2va-comfyui"
    assert route.manifest_id in rt().get_registry().entries()


@pytest.mark.parametrize("workflow", [None, "", "missing.json"])
def test_real_route_enabled_without_a_workflow_file_fails_closed(monkeypatch, workflow):
    monkeypatch.setenv(REAL, "1")
    if workflow is not None:
        monkeypatch.setenv(WORKFLOW, workflow)
    assert rt().register_real_routes_from_settings() == 0
    assert real_routes.registered() == ()


def test_startup_calls_the_registration_exactly_once():
    tree = ast.parse((APP / "main.py").read_text(encoding="utf-8"))
    startup = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "on_startup")
    calls = [n for n in ast.walk(startup) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", getattr(n.func, "id", "")) == "register_real_routes_from_settings"]
    assert len(calls) == 1


# ------------------------------------------------------------------ C
def test_mapping_only_targets_registered_manifests():
    assert set(rt().MANIFEST_BY_MODEL.values()) <= set(rt().get_registry().entries())
    assert dict(rt().MANIFEST_BY_MODEL) == {"minimax-h3": "minimax-h3-fl2va"}


def test_manifest_routing_is_off_by_default_and_strips_a_client_supplied_id():
    out = rt().apply_manifest_route("t2v", {"model_id": "MiniMax-H3", "fl2va_manifest_id": "evil"}, [])
    assert "fl2va_manifest_id" not in out and out["model_id"] == "MiniMax-H3"


@pytest.mark.parametrize("model", ["MiniMax-H3", "minimax-h3", " MINIMAX-H3 "])
def test_mapping_writes_the_server_chosen_manifest(monkeypatch, model):
    monkeypatch.setenv(ROUTING, "1")
    out = rt().apply_manifest_route("t2v", {"model_id": model, "fl2va_manifest_id": "evil", "duration": "5s"}, [])
    assert out["fl2va_manifest_id"] == "minimax-h3-fl2va" and out["duration"] == "5s"


@pytest.mark.parametrize("tool,params,files", [
    ("t2v", {"model_id": "other-model"}, []),
    ("t2v", {"model_id": "minimax-h3-fl2va"}, []),          # UI capability id: no trusted strategy, not mapped
    ("t2v", {"model_id": "h3-t2v-basic"}, []),
    ("t2v", {"model_id": ""}, []),
    ("t2v", {}, []),
    ("t2i", {"model_id": "MiniMax-H3"}, []),
    ("t2v", {"model_id": "MiniMax-H3"}, ["a.png"]),
    ("t2v", {"model_id": "MiniMax-H3", "lora_selections": [{"lora": "x"}]}, []),
    ("t2v", {"model_id": "MiniMax-H3", "video_mode": "first_last_frame"}, []),
    ("t2v", {"model_id": "MiniMax-H3", "references": [{"x": 1}]}, []),
])
def test_ineligible_requests_keep_the_legacy_route(monkeypatch, tool, params, files):
    monkeypatch.setenv(ROUTING, "1")
    out = rt().apply_manifest_route(tool, {**params, "fl2va_manifest_id": "evil"}, files)
    assert "fl2va_manifest_id" not in out


async def test_enqueue_generation_applies_the_mapping(studio_db, monkeypatch):
    sessions, user, _ = studio_db
    from app.models import ToolRun

    async def run(**params):
        async with sessions() as db:
            data = await studio.enqueue_generation(db, user, tool_id="t2v", prompt="rainy alley",
                                                   params={"duration": "5s", "model_id": "MiniMax-H3", **params}, files=[])
            await db.commit()
            return (await db.get(ToolRun, data["run_id"])).params

    assert "fl2va_manifest_id" not in await run(fl2va_manifest_id="evil")        # off: stripped
    monkeypatch.setenv(ROUTING, "1")
    assert (await run(fl2va_manifest_id="evil"))["fl2va_manifest_id"] == "minimax-h3-fl2va"


def test_run_tool_has_no_user_controllable_manifest_field():
    from app.api import tools
    assert "fl2va_manifest_id" not in inspect.signature(tools.run_tool).parameters


def test_real_route_adapter_resolves_the_studio_model_id(monkeypatch, tmp_path):
    from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID
    wf = tmp_path / "wf.json"
    wf.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(REAL, "1")
    monkeypatch.setenv(WORKFLOW, str(wf))
    assert rt().register_real_routes_from_settings() == 1
    adapter = real_routes.registered()[0].adapter
    for model in ("MiniMax-H3", "minimax-h3", "h3-t2v-basic"):
        assert adapter.resolve_channel(model) == LOCAL_COMFYUI_VIDEO_CHANNEL_ID
    assert adapter.resolve_channel("doubao-seedance-2-5-260628") is None
