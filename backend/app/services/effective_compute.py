"""Local extension: one source policy over the existing routing snapshot.

This is not a registry. Discovery is a short-lived readiness cache for existing
loopback text channels; it never loads models, submits tasks or persists config.
"""
from __future__ import annotations

import time
from dataclasses import replace
from urllib.parse import urlsplit

import httpx

_discovery: dict[str, dict] = {}
_refreshing = False


def source_of(channel) -> str:
    return "local" if urlsplit(channel.base_url).hostname in {"127.0.0.1", "localhost", "::1"} else "cloud"


def source_for(snapshot, capability: str) -> str | None:
    sources = getattr(snapshot, 'compute_sources', {})
    selected = sources.get(capability)
    if selected:
        return selected
    if capability == "text" and sources:
        default = snapshot.default_models.text_model
        model = next((m for m in snapshot.logical_models if m.id == default), None)
        if model:
            binding = next(iter(sorted((b for b in model.bindings if b.enabled),
                                       key=lambda b: (b.priority, -(b.weight or 100), b.id))), None)
            channel = next((c for c in snapshot.channels if binding and c.id == binding.channel_id), None)
            if channel:
                return source_of(channel)
        return 'unconfigured'
    return None


def route_allowed(snapshot, capability: str, route) -> bool:
    # Text models are explicitly provider-scoped; image/video alone use the
    # global compute-source switch. Dynamic universal-local-text still requires
    # a fresh discovery record before dispatch.
    if capability == "text":
        if source_for(snapshot, capability) == "unconfigured":
            return False
        record = _discovery.get(route.channel_id)
        if record is None:
            return True  # explicitly configured provider-scoped text route
        return bool(time.monotonic() - record["at"] < 60
                    and record["status"] == "ready" and route.upstream_model in record["ids"])
    expected = source_for(snapshot, capability)
    if route.channel_id == "__runtime__":
        return expected in {None, "cloud"}
    channel = next((c for c in snapshot.channels if c.id == route.channel_id), None)
    if expected and (channel is None or source_of(channel) != expected):
        return False
    return True


async def refresh_local_text_models(snapshot, *, force: bool = False) -> None:
    global _refreshing
    if _refreshing:
        return
    _refreshing = True
    try:
        from app.services.model_routing_config import resolve_channel_model_capability
        for channel in snapshot.channels:
            if not channel.enabled or source_of(channel) != "local":
                continue
            if not any(resolve_channel_model_capability(channel, mid) == "text" for mid in channel.models):
                continue
            old = _discovery.get(channel.id)
            if not force and old and time.monotonic() - old["at"] < 30:
                continue
            parsed = urlsplit(channel.base_url)
            if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path.rstrip('/') != '/v1':
                _discovery[channel.id] = {"at": time.monotonic(), "ids": [], "status": "invalid_endpoint"}
                continue
            try:
                headers = {"Authorization": f"Bearer {channel.api_key}"} if channel.api_key else {}
                async with httpx.AsyncClient(timeout=3, follow_redirects=False, trust_env=False) as client:
                    response = await client.get(channel.base_url.rstrip('/') + '/models', headers=headers)
                    response.raise_for_status()
                    data = response.json()["data"]
                    if not isinstance(data, list) or len(data) > 1000:
                        raise ValueError("Invalid model list")
                    ids = list(dict.fromkeys(row['id'] for row in data if isinstance(row, dict)
                               and isinstance(row.get('id'), str) and 0 < len(row['id']) <= 122
                               and 'embedding' not in row['id'].lower() and row.get('type') != 'embedding'
                               and not any(ord(c) < 32 for c in row['id'])))
                    _discovery[channel.id] = {"at": time.monotonic(), "ids": ids, "status": "ready"}
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                _discovery[channel.id] = {"at": time.monotonic(), "ids": [], "status": "offline"}
    finally:
        _refreshing = False


def discovered_snapshot(snapshot):
    from app.schemas_routing import LogicalModel, LogicalModelBinding
    if not _discovery:
        return snapshot
    channels, models = list(snapshot.channels), list(snapshot.logical_models)
    for channel in snapshot.channels:
        record = _discovery.get(channel.id)
        if not record:
            continue
        ids = record['ids'] if record['status'] == 'ready' and time.monotonic() - record['at'] < 60 else []
        channels = [c.model_copy(update={'models': ids}) if c.id == channel.id else c for c in channels]
        existing = [m for m in models if m.capability == 'text' and any(b.channel_id == channel.id for b in m.bindings)]
        # Preserve existing logical IDs for exact matches; never rewrite stored projects.
        for mid in ids:
            if any(any(b.channel_id == channel.id and b.upstream_model == mid for b in m.bindings) for m in existing):
                continue
            prefix = 'local' if channel.id == 'universal-local-text' else channel.id
            if len(f'{prefix}:{mid}') > 128:
                continue
            models.append(LogicalModel(id=f'{prefix}:{mid}', name=mid, capability='text', bindings=[
                LogicalModelBinding(id=f'{channel.id}:{mid}', channel_id=channel.id, upstream_model=mid)]))
    return replace(snapshot, channels=channels, logical_models=models)


def model_options(capability: str) -> list[dict]:
    from app.services.model_settings import get_routing_snapshot
    from app.services.logical_model_router import resolve_logical_model
    snapshot = get_routing_snapshot()
    expected_source = source_for(snapshot, capability)
    if capability == "text" and expected_source == "unconfigured":
        return []
    rows = []
    for model in snapshot.logical_models:
        if not model.enabled or model.capability != capability:
            continue
        route = resolve_logical_model(capability, model.id)
        if not route:
            continue
        source = source_of(route)
        if expected_source and expected_source != "unconfigured" and source != expected_source:
            continue
        rows.append({'id': model.id, 'label': f'{route.upstream_model if capability == "text" else model.name or model.id} [{"本机" if source == "local" else "云端"} · {route.channel_name}]',
                     'provider': route.channel_id, 'compute_source': source})
    return rows


def filter_media_catalog(catalog: dict) -> dict:
    from app.services.logical_model_router import resolve_logical_model, resolve_logical_model_id
    from app.services.model_settings import get_routing_snapshot
    snapshot = get_routing_snapshot()
    catalog['compute_sources'] = {cap: source_for(snapshot, cap) for cap in ('image', 'video', 'text')}
    catalog['routing_errors'] = {}
    for cap in ('image', 'video'):
        rows = []
        for row in catalog[f'{cap}_models']:
            route = resolve_logical_model(cap, resolve_logical_model_id(cap, row['id']))
            if not route:
                continue
            source = source_of(route)
            rows.append({**row, 'provider': route.channel_id, 'compute_source': source,
                         'label': f'{row["label"]} [{"本机" if source == "local" else "云端"} · {route.channel_name}]'})
        catalog[f'{cap}_models'] = rows
        attr = f'{cap}_model'
        if catalog['defaults'][attr] not in {r['id'] for r in rows}:
            catalog['defaults'][attr] = ''
        if not rows:
            catalog['routing_errors'][cap] = '没有符合运算来源的可用模型，请检查模型、Provider 与有效凭证。'
    catalog['text_models'] = model_options('text')
    catalog['local_text_discovery'] = {key: {'status': value['status'], 'model_ids': value['ids']}
                                       for key, value in _discovery.items()}
    return catalog
