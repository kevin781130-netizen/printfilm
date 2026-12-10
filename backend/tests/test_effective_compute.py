"""Source policy contracts; only MockTransport GET /v1/models, never inference."""
import time
import httpx
import pytest

from app.config import Settings
from app.schemas_routing import DefaultModels, LogicalModel, LogicalModelBinding, SystemModelChannel
from app.services import effective_compute as policy, model_settings, llm_client
from app.services.logical_model_router import resolve_logical_model_candidates, resolve_upstream_model
from app.services.model_settings import RoutingSnapshot


def channel(cid, cap, model, local=False, key='test-key'):
    return SystemModelChannel(id=cid, name=cid, base_url='http://127.0.0.1:1234/v1' if local else 'https://cloud.example.test/v1',
                              protocol='openai', models=[model], api_key='' if local else key, has_api_key=not local,
                              advanced_config={'supported_capabilities': [cap], 'model_capabilities': {model: cap}})


def model(mid, cap, cid, upstream):
    return LogicalModel(id=mid, name=mid, capability=cap,
                        bindings=[LogicalModelBinding(id=mid, channel_id=cid, upstream_model=upstream)])


@pytest.fixture
def routing(monkeypatch):
    settings = Settings(_env_file=None, local_text_enabled=False, cloud_text_enabled=False, openai_api_key='')
    monkeypatch.setattr('app.config.get_settings', lambda: settings)
    monkeypatch.setattr(model_settings, 'get_settings', lambda: settings)
    monkeypatch.setattr(llm_client, 'get_settings', lambda: settings)
    monkeypatch.setattr(policy, '_discovery', {})
    monkeypatch.setattr(policy, '_refreshing', False)
    channels = [channel('local-image', 'image', 'seedream-5.0', True), channel('cloud-image', 'image', 'seedream-5.0'),
                channel('lmstudio-local', 'text', 'qwen9b', True), channel('cloud-text', 'text', 'qwen9b')]
    models = [model('local-image:seedream-5.0', 'image', 'local-image', 'seedream-5.0'),
              model('seedream-5.0', 'image', 'cloud-image', 'seedream-5.0'),
              model('lmstudio-local:qwen9b', 'text', 'lmstudio-local', 'qwen9b'),
              model('cloud-text:qwen9b', 'text', 'cloud-text', 'qwen9b')]
    snapshot = RoutingSnapshot(channels, models, DefaultModels(image_model='local-image:seedream-5.0', text_model='lmstudio-local:qwen9b'),
                               compute_sources={'image': 'local', 'video': 'cloud'})
    monkeypatch.setattr(model_settings, '_routing_snapshot', snapshot)
    return snapshot


def test_local_mode_filters_catalog_and_rejects_cloud_dispatch(routing):
    from app.services.media_catalog import catalog_payload
    from app.services.media_models.runtime import pin_route
    assert resolve_logical_model_candidates('image', 'seedream-5.0') == []
    assert resolve_logical_model_candidates('image', 'local-image:seedream-5.0')[0].channel_id == 'local-image'
    rows = catalog_payload()['image_models']
    assert rows and all(row['provider'] == 'local-image' and row['compute_source'] == 'local' for row in rows)
    with pytest.raises(ValueError, match='运算来源'):
        pin_route('image', 'seedream-5.0')


def test_cloud_mode_rejects_local_and_placeholder_credentials(routing):
    routing.compute_sources['image'] = 'cloud'
    assert not resolve_logical_model_candidates('image', 'local-image:seedream-5.0')
    assert resolve_logical_model_candidates('image', 'seedream-5.0')[0].channel_id == 'cloud-image'
    routing.channels[1].api_key = 'dummy'
    assert not resolve_logical_model_candidates('image', 'seedream-5.0')
    with pytest.raises(llm_client.LlmUnavailableError):
        llm_client.resolve_llm_api_key()


async def test_lmstudio_discovery_updates_ids_without_loading_or_guessing(routing, monkeypatch):
    calls, served = [], ['qwen9b']
    original = httpx.AsyncClient
    def respond(request):
        calls.append((request.method, str(request.url)))
        assert request.method == 'GET' and request.url.path == '/v1/models'
        return httpx.Response(200, json={'data': [{'id': mid} for mid in served] + [{'id': 'text-embedding-only'}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    await policy.refresh_local_text_models(routing, force=True)
    assert [row['id'] for row in policy.model_options('text')] == ['lmstudio-local:qwen9b']
    served[:] = ['replacement-model']
    await policy.refresh_local_text_models(routing, force=True)
    assert [row['id'] for row in policy.model_options('text')] == ['lmstudio-local:replacement-model']
    with pytest.raises(ValueError, match='不存在'):
        resolve_upstream_model('text', 'lmstudio-local:qwen9b')
    assert resolve_upstream_model('text', 'lmstudio-local:replacement-model') == 'replacement-model'
    assert len(calls) == 2
    assert len(model_settings._routing_snapshot.logical_models) == 4, 'no registry/database duplication'


async def test_local_offline_never_falls_back_to_cloud(routing, monkeypatch):
    original = httpx.AsyncClient
    calls = []
    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(503)
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    await policy.refresh_local_text_models(routing, force=True)
    assert policy.model_options('text') == []
    with pytest.raises(llm_client.LlmUnavailableError, match='不存在'):
        await llm_client.chat_completions('test', 'test', model_id='lmstudio-local:qwen9b')
    assert calls == ['http://127.0.0.1:1234/v1/models']


def test_expired_discovery_and_saved_route_fail_closed(routing):
    from app.services.media_models.runtime import restore_route
    policy._discovery['lmstudio-local'] = {'at': time.monotonic() - 61, 'ids': ['qwen9b'], 'status': 'ready'}
    assert not resolve_logical_model_candidates('text', 'lmstudio-local:qwen9b')
    route = resolve_logical_model_candidates('image', 'local-image:seedream-5.0')[0]
    routing.compute_sources['image'] = 'cloud'
    with pytest.raises(RuntimeError, match='运算来源'):
        restore_route(route.model_dump(exclude={'api_key'}))


def test_missing_text_default_does_not_expose_cloud_as_an_implicit_source(routing):
    routing.default_models.text_model = ''
    assert policy.source_for(routing, 'text') == 'unconfigured'
    assert policy.model_options('text') == []
    with pytest.raises(ValueError, match='运算来源'):
        resolve_upstream_model('text', 'cloud-text:qwen9b')
