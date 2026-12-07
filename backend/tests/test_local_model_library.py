import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import DefaultModels
from app.services import llm_client, model_settings
from app.services.model_settings import RoutingSnapshot

spec = importlib.util.spec_from_file_location('model_library', Path(__file__).resolve().parents[2] / 'scripts/model_library.py')
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)


@pytest.fixture
def configured_library(tmp_path, monkeypatch):
    catalog = tmp_path / 'catalog.json'
    settings = Settings(_env_file=None, local_text_enabled=True, local_text_model='default-model', local_text_catalog_file=catalog, openai_api_key='cloud-secret')
    monkeypatch.setattr('app.config.get_settings', lambda: settings)
    monkeypatch.setattr(llm_client, 'get_settings', lambda: settings)
    monkeypatch.setattr(model_settings, '_routing_snapshot', RoutingSnapshot([], [], DefaultModels()))
    return catalog


def publish(path, models):
    path.write_text(json.dumps({'schema_version': 1, 'text_models': models}), encoding='utf-8')


async def test_new_catalog_model_routes_exactly_to_local_provider_without_restart(configured_library, monkeypatch):
    publish(configured_library, ['new/model'])
    calls = []
    original = httpx.AsyncClient

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': 'local-model-ready'}}]})

    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    assert await llm_client.chat_completions('system', 'user', model_id='local:new/model') == 'local-model-ready'
    assert len(calls) == 1
    assert str(calls[0].url) == 'http://127.0.0.1:1234/v1/chat/completions'
    assert json.loads(calls[0].content)['model'] == 'new/model'
    assert 'authorization' not in calls[0].headers
    assert model_settings.get_routing_snapshot().default_models.text_model == 'local:default-model'
    publish(configured_library, [])
    with pytest.raises(llm_client.LlmUnavailableError):
        llm_client.prepare_chat_request('system', 'user', model_id='local:new/model')
    assert len(calls) == 1


@pytest.mark.parametrize('payload', [
    {'schema_version': 2, 'text_models': ['bad']},
    {'schema_version': 1, 'text_models': ['same', 'SAME']},
    {'schema_version': 1, 'text_models': ['bad\nmodel']},
    {'schema_version': 1, 'text_models': 'not-a-list'},
    {'schema_version': 1, 'text_models': [None]},
])
def test_invalid_catalog_cannot_expand_runtime_routes(configured_library, payload):
    configured_library.write_text(json.dumps(payload))
    assert [m.id for m in model_settings.get_routing_snapshot().logical_models] == ['local:default-model']


def test_catalog_update_and_missing_file_do_not_leave_stale_models(configured_library):
    publish(configured_library, ['one'])
    assert 'local:one' in {m.id for m in model_settings.get_routing_snapshot().logical_models}
    configured_library.write_text('{incomplete')
    assert [m.id for m in model_settings.get_routing_snapshot().logical_models] == ['local:default-model']
    configured_library.unlink()
    assert [m.id for m in model_settings.get_routing_snapshot().logical_models] == ['local:default-model']


def test_stable_gguf_import_uses_literal_path_and_never_moves_weights(tmp_path, monkeypatch):
    library.initialize(tmp_path)
    weight = tmp_path / 'LLM/model with spaces.gguf'
    weight.write_bytes(b'GGUF\x03\x00\x00\x00' + b'fixture')
    original = weight.read_bytes()
    calls = []

    def execute(lms, args, **kwargs):
        calls.append(args)
        return '[]' if args == ['ls', '--json'] else ''

    monkeypatch.setattr(library, 'command', execute)
    first = library.synchronize(tmp_path, 'trusted-lms', import_models=True)
    assert first['files'][0]['status'] == 'WAITING_FOR_STABLE_FILE'
    assert all(args[0] != 'import' for args in calls)
    second = library.synchronize(tmp_path, 'trusted-lms', import_models=True)
    imported = [args for args in calls if args[0] == 'import']
    assert len(imported) == 1
    assert imported[0][1] == str(weight)
    assert '--symbolic-link' in imported[0] and '--copy' not in imported[0]
    assert second['files'][0]['status'] == 'IMPORTED_RUNTIME_UNVERIFIED'
    assert weight.read_bytes() == original
    library.synchronize(tmp_path, 'trusted-lms', import_models=True)
    assert len([args for args in calls if args[0] == 'import']) == 1


def test_media_and_invalid_files_never_trigger_inference_or_import(tmp_path, monkeypatch):
    library.initialize(tmp_path)
    (tmp_path / 'Image/unknown.gguf').write_bytes(b'GGUF\x03\x00\x00\x00')
    (tmp_path / 'LLM/corrupt.gguf').write_bytes(b'invalid')
    (tmp_path / 'LLM/mmproj.gguf').write_bytes(b'GGUF\x03\x00\x00\x00')
    (tmp_path / 'LLM/untrusted.py').write_text('raise RuntimeError("must never run")')
    calls = []
    monkeypatch.setattr(library, 'command', lambda lms, args, **kwargs: calls.append(args) or '[]')
    report = library.synchronize(tmp_path, 'trusted-lms', import_models=True)
    statuses = {entry['path']: entry['status'] for entry in report['files']}
    assert statuses['Image/unknown.gguf'] == 'ADAPTER_REQUIRED'
    assert statuses['LLM/corrupt.gguf'] == 'INVALID_FORMAT'
    assert statuses['LLM/mmproj.gguf'] == 'COMPANION_OR_SHARD_REQUIRES_EXPLICIT_IMPORT'
    assert calls == [['ls', '--json']]


def test_embedding_models_are_excluded_and_engine_failure_clears_catalog(tmp_path, monkeypatch):
    output = json.dumps([{'type': 'llm', 'format': 'gguf', 'modelKey': 'chat'}, {'type': 'embedding', 'format': 'gguf', 'modelKey': 'embed'}])
    assert library.text_model_ids(output) == ['chat']
    monkeypatch.setattr(library, 'command', lambda *args, **kwargs: output)
    assert library.synchronize(tmp_path, 'lms')['text_models'] == ['chat']

    def offline(*args, **kwargs):
        raise RuntimeError('engine offline')

    monkeypatch.setattr(library, 'command', offline)
    assert library.synchronize(tmp_path, 'lms')['text_models'] == []
    assert json.loads((tmp_path / '.printfilm/catalog.json').read_text())['engine_status'] == 'OFFLINE'


def test_oversized_catalog_is_rejected_and_preserves_default(configured_library):
    # > 1 MiB catalog must fail closed without dropping the configured default model
    padding = "x" * 1_100_000
    configured_library.write_text(json.dumps({"schema_version": 1, "text_models": ["extra"], "pad": padding}), encoding="utf-8")
    snapshot = model_settings.get_routing_snapshot()
    assert [m.id for m in snapshot.logical_models] == ["local:default-model"]
    assert snapshot.default_models.text_model == "local:default-model"


def test_saved_default_persists_across_catalog_updates_and_reload(configured_library, monkeypatch):
    publish(configured_library, ["alpha-model", "beta-model"])
    # Simulate a persisted DB default pointing to a catalog model surviving restart
    saved_snapshot = RoutingSnapshot([], [], DefaultModels(text_model="local:beta-model"))
    monkeypatch.setattr(model_settings, "_routing_snapshot", saved_snapshot)
    first = model_settings.get_routing_snapshot()
    assert first.default_models.text_model == "local:beta-model"
    assert {"local:default-model", "local:alpha-model", "local:beta-model"}.issubset(
        {m.id for m in first.logical_models}
    )
    # Updating catalog while keeping beta-model preserves saved default and never drops configured default
    publish(configured_library, ["beta-model", "gamma-model"])
    second = model_settings.get_routing_snapshot()
    assert second.default_models.text_model == "local:beta-model"
    assert "local:default-model" in {m.id for m in second.logical_models}
    assert "local:gamma-model" in {m.id for m in second.logical_models}
    assert "local:alpha-model" not in {m.id for m in second.logical_models}


def test_default_model_casefold_deduplication_with_catalog(configured_library):
    publish(configured_library, ["DEFAULT-MODEL", "other-model"])
    snapshot = model_settings.get_routing_snapshot()
    ids = [m.id for m in snapshot.logical_models]
    assert ids == ["local:default-model", "local:other-model"]



def test_default_model_root_uses_per_user_home_when_not_configured(tmp_path):
    assert library.default_model_root(home=tmp_path, environ={}) == tmp_path / "PrintFilm" / "models"


def test_default_model_root_accepts_explicit_absolute_override(tmp_path):
    custom = tmp_path / "models-on-another-drive"
    assert library.default_model_root(environ={"FILMPRINT_MODEL_ROOT": str(custom)}) == custom


def test_default_model_root_rejects_relative_override():
    with pytest.raises(ValueError, match="absolute path"):
        library.default_model_root(environ={"FILMPRINT_MODEL_ROOT": "models"})


def test_initialize_creates_full_layout_idempotently_without_touching_weights(tmp_path):
    library.initialize(tmp_path)
    expected = [tmp_path / category for category in library.CATEGORIES]
    assert all(path.is_dir() for path in expected)

    existing_weight = tmp_path / "LLM" / "keep.gguf"
    existing_weight.write_bytes(b"existing-user-model")
    library.initialize(tmp_path)

    assert existing_weight.read_bytes() == b"existing-user-model"
    assert (tmp_path / ".printfilm").is_dir()
