"""Trusted provider adapter contract and exact-match registry.

Adapters are reviewed application code. Model packs and provider metadata are
data only: they cannot import, register, or execute adapter code. The existing
task runtime remains the owner of scheduling, persistence, retries, billing,
and task recovery.
"""
from __future__ import annotations

import ipaddress
import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

ProviderCapability = Literal["text", "image", "video", "audio", "3d", "vision"]
ProviderTaskStatus = Literal[
    "queued", "running", "cancel_pending", "succeeded", "failed", "cancelled", "unknown"
]

_PROVIDER_CAPABILITIES = frozenset({"text", "image", "video", "audio", "3d", "vision"})
_PROVIDER_STATUSES = frozenset(
    {"queued", "running", "cancel_pending", "succeeded", "failed", "cancelled", "unknown"}
)
_IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,127}$")


class ProviderAdapterRequiredError(RuntimeError):
    """No reviewed adapter matches this exact provider protocol and capability."""

    code = "PROVIDER_ADAPTER_REQUIRED"

    def __init__(self, protocol: str, api_format: str, capability: str):
        self.protocol = protocol
        self.api_format = api_format
        self.capability = capability
        super().__init__(
            f"PROVIDER_ADAPTER_REQUIRED: no trusted adapter for "
            f"{protocol}/{api_format}/{capability}"
        )


class ProviderOperationUnsupportedError(RuntimeError):
    """The selected provider adapter does not implement an optional lifecycle operation."""

    code = "PROVIDER_OPERATION_UNSUPPORTED"

    def __init__(self, adapter_id: str, operation: str):
        self.adapter_id = adapter_id
        self.operation = operation
        super().__init__(f"{adapter_id} does not support {operation}")


@dataclass(frozen=True, slots=True)
class ProviderConnection:
    """Pinned provider endpoint; the credential is deliberately excluded from repr/equality."""

    provider_id: str
    protocol: str
    api_format: str
    base_url: str
    upstream_model: str
    api_key: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        for name in ("provider_id", "protocol", "api_format", "base_url", "upstream_model"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        protocol = self.protocol.strip().casefold()
        api_format = self.api_format.strip().casefold()
        if protocol == "auto":
            raise ValueError("provider protocol must be resolved before adapter selection")
        if not _IDENTIFIER.fullmatch(protocol) or not _IDENTIFIER.fullmatch(api_format):
            raise ValueError("provider protocol/api_format contains unsupported characters")
        base_url = self.base_url.strip().rstrip("/")
        try:
            parsed = urlsplit(base_url)
            _ = parsed.port
        except ValueError:
            raise ValueError("provider base_url is invalid") from None
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("provider base_url must be an HTTP(S) origin/path without credentials or query")
        if parsed.scheme == "http":
            host = parsed.hostname.casefold()
            try:
                is_loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                is_loopback = host == "localhost"
            if not is_loopback:
                raise ValueError("plain HTTP is allowed only for loopback provider endpoints")
        object.__setattr__(self, "provider_id", self.provider_id.strip())
        object.__setattr__(self, "protocol", protocol)
        object.__setattr__(self, "api_format", api_format)
        object.__setattr__(self, "base_url", base_url)
        object.__setattr__(self, "upstream_model", self.upstream_model.strip())
        if not isinstance(self.api_key, str):
            object.__setattr__(self, "api_key", "")

    @classmethod
    def from_route(cls, route: Any) -> "ProviderConnection":
        """Create a secret-bearing connection from a resolved, task-pinned route."""
        def value(name: str) -> Any:
            return route.get(name) if isinstance(route, Mapping) else getattr(route, name)
        return cls(
            provider_id=value("channel_id"),
            protocol=value("protocol"),
            api_format=value("api_format"),
            base_url=value("base_url"),
            upstream_model=value("upstream_model"),
            api_key=value("api_key") or "",
        )

    def public_metadata(self) -> dict[str, str]:
        """Credential-free route identity suitable for logs and task metadata."""
        return {
            "provider_id": self.provider_id,
            "protocol": self.protocol,
            "api_format": self.api_format,
            "base_url": self.base_url,
            "upstream_model": self.upstream_model,
        }


@dataclass(frozen=True, slots=True)
class ProviderRequest:
    """One admitted operation; parameters contain no provider credentials."""

    operation_id: str
    capability: ProviderCapability
    model_id: str
    parameters: Mapping[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.operation_id, str) or not self.operation_id.strip():
            raise ValueError("operation_id must be a non-empty string")
        if self.capability not in _PROVIDER_CAPABILITIES:
            raise ValueError(f"unsupported provider capability: {self.capability}")
        if not isinstance(self.model_id, str) or not self.model_id.strip():
            raise ValueError("model_id must be a non-empty string")
        if not isinstance(self.parameters, Mapping):
            raise ValueError("parameters must be a mapping")


ProviderReadinessState = Literal[
    "CONFIGURED", "AVAILABLE", "READY", "UNAVAILABLE", "EXTERNAL_BLOCKED"
]
_PROVIDER_READINESS_STATES = frozenset(
    {"CONFIGURED", "AVAILABLE", "READY", "UNAVAILABLE", "EXTERNAL_BLOCKED"}
)


@dataclass(frozen=True, slots=True)
class ProviderProbeResult:
    reachable: bool
    authenticated: bool | None = None
    latency_ms: float | None = None
    message: str = ""
    error_code: str = ""
    readiness_state: ProviderReadinessState = "UNAVAILABLE"
    model_found: bool | None = None
    available_models: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.readiness_state not in _PROVIDER_READINESS_STATES:
            raise ValueError(f"unsupported provider readiness_state: {self.readiness_state}")


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    supported_capabilities: frozenset[str]
    supports_polling: bool = False
    supports_cancel: bool = False
    supports_streaming: bool = False

    def __post_init__(self) -> None:
        capabilities = frozenset(self.supported_capabilities)
        unknown = capabilities - _PROVIDER_CAPABILITIES
        if unknown:
            raise ValueError(f"unknown provider capabilities: {', '.join(sorted(unknown))}")
        object.__setattr__(self, "supported_capabilities", capabilities)


@dataclass(frozen=True, slots=True)
class ProviderAsset:
    uri: str
    media_type: str
    role: str = "primary"
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProviderResult:
    status: ProviderTaskStatus
    provider_task_id: str = ""
    text: str = ""
    assets: tuple[ProviderAsset, ...] = ()
    usage: Mapping[str, Any] = field(default_factory=dict)
    error_code: str = ""
    error_message: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in _PROVIDER_STATUSES:
            raise ValueError(f"unsupported provider task status: {self.status}")


@dataclass(frozen=True, slots=True)
class ProviderSubmission:
    status: ProviderTaskStatus
    provider_task_id: str = ""
    result: ProviderResult | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in _PROVIDER_STATUSES:
            raise ValueError(f"unsupported provider task status: {self.status}")
        if self.status in {"queued", "running"} and not self.provider_task_id:
            raise ValueError("asynchronous provider submission requires provider_task_id")


@dataclass(frozen=True, slots=True)
class ProviderDelivery:
    """Normalized provider output; platform storage and asset identity remain platform-owned."""

    text: str = ""
    assets: tuple[ProviderAsset, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


class ProviderAdapter(ABC):
    """Reviewed provider implementation; it must not own scheduling or billing."""

    adapter_id: str = ""
    protocols: tuple[str, ...] = ()
    api_formats: tuple[str, ...] = ()
    supported_capabilities: tuple[str, ...] = ()

    @abstractmethod
    async def probe(self, connection: ProviderConnection) -> ProviderProbeResult:
        """Check reachability/authentication without changing provider state."""

    @abstractmethod
    def capabilities(self, connection: ProviderConnection, model_id: str) -> ProviderCapabilities:
        """Return the actual feature set for this endpoint and model."""

    @abstractmethod
    async def submit(
        self, connection: ProviderConnection, request: ProviderRequest
    ) -> ProviderSubmission:
        """Submit exactly one already-admitted operation; honor idempotency_key."""

    def stream(
        self, connection: ProviderConnection, request: ProviderRequest
    ) -> AsyncIterator[str]:
        raise ProviderOperationUnsupportedError(self.adapter_id, "stream")

    async def poll(
        self, connection: ProviderConnection, provider_task_id: str
    ) -> ProviderResult:
        raise ProviderOperationUnsupportedError(self.adapter_id, "poll")

    async def cancel(
        self, connection: ProviderConnection, provider_task_id: str
    ) -> ProviderResult:
        raise ProviderOperationUnsupportedError(self.adapter_id, "cancel")

    @abstractmethod
    async def deliver(
        self, connection: ProviderConnection, result: ProviderResult
    ) -> ProviderDelivery:
        """Normalize final output; do not write platform storage or billing records."""


class ProviderAdapterRegistry:
    """Exact-match registry; never guesses a provider, protocol, or capability."""

    def __init__(self) -> None:
        self._adapters_by_id: dict[str, ProviderAdapter] = {}
        self._routes: dict[tuple[str, str, str], ProviderAdapter] = {}

    @staticmethod
    def _key(value: str, field_name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} must be a non-empty string")
        key = value.strip().casefold()
        if not _IDENTIFIER.fullmatch(key):
            raise ValueError(f"{field_name} contains unsupported characters")
        return key

    def register(self, adapter: ProviderAdapter) -> ProviderAdapter:
        if not isinstance(adapter, ProviderAdapter):
            raise TypeError("adapter must inherit ProviderAdapter")
        adapter_id = self._key(adapter.adapter_id, "adapter_id")
        protocols = tuple(self._key(value, "protocol") for value in adapter.protocols)
        api_formats = tuple(self._key(value, "api_format") for value in adapter.api_formats)
        capabilities = tuple(self._key(value, "capability") for value in adapter.supported_capabilities)
        if not protocols or not api_formats or not capabilities:
            raise ValueError("adapter must declare protocols, api_formats and capabilities")
        if "auto" in protocols:
            raise ValueError("adapter must declare a concrete protocol, not auto")
        if len(protocols) != len(set(protocols)) or len(api_formats) != len(set(api_formats)):
            raise ValueError("adapter protocol and api_format declarations must be unique")
        if len(capabilities) != len(set(capabilities)):
            raise ValueError("adapter capabilities must be unique")
        unknown = set(capabilities) - _PROVIDER_CAPABILITIES
        if unknown:
            raise ValueError(f"adapter declares unknown capabilities: {', '.join(sorted(unknown))}")
        if adapter_id in self._adapters_by_id:
            raise ValueError(f"provider adapter already registered: {adapter_id}")
        keys = [
            (protocol, api_format, capability)
            for protocol in protocols
            for api_format in api_formats
            for capability in capabilities
        ]
        collisions = [key for key in keys if key in self._routes]
        if collisions:
            formatted = ", ".join("/".join(key) for key in collisions)
            raise ValueError(f"provider adapter route already registered: {formatted}")
        self._adapters_by_id[adapter_id] = adapter
        for key in keys:
            self._routes[key] = adapter
        return adapter

    def resolve(self, protocol: str, api_format: str, capability: str) -> ProviderAdapter:
        protocol_key = self._key(protocol, "protocol")
        format_key = self._key(api_format, "api_format")
        capability_key = self._key(capability, "capability")
        if protocol_key == "auto":
            raise ProviderAdapterRequiredError(protocol_key, format_key, capability_key)
        if capability_key not in _PROVIDER_CAPABILITIES:
            raise ProviderAdapterRequiredError(protocol_key, format_key, capability_key)
        adapter = self._routes.get((protocol_key, format_key, capability_key))
        if adapter is None:
            raise ProviderAdapterRequiredError(protocol_key, format_key, capability_key)
        return adapter

    def resolve_request(
        self, connection: ProviderConnection, request: ProviderRequest
    ) -> tuple[ProviderAdapter, ProviderCapabilities]:
        if connection.upstream_model.casefold() != request.model_id.casefold():
            raise ValueError("provider request model does not match the pinned route")
        adapter = self.resolve(connection.protocol, connection.api_format, request.capability)
        features = adapter.capabilities(connection, request.model_id)
        if not isinstance(features, ProviderCapabilities):
            raise TypeError("adapter capabilities() must return ProviderCapabilities")
        if not features.supported_capabilities.issubset(set(adapter.supported_capabilities)):
            raise ValueError("adapter capabilities() cannot claim undeclared capabilities")
        if request.capability not in features.supported_capabilities:
            raise ProviderAdapterRequiredError(connection.protocol, connection.api_format, request.capability)
        if features.supports_polling and type(adapter).poll is ProviderAdapter.poll:
            raise ValueError("adapter claims polling support but does not implement poll()")
        if features.supports_cancel and type(adapter).cancel is ProviderAdapter.cancel:
            raise ValueError("adapter claims cancellation support but does not implement cancel()")
        if features.supports_streaming and type(adapter).stream is ProviderAdapter.stream:
            raise ValueError("adapter claims streaming support but does not implement stream()")
        return adapter, features

    def adapters(self) -> tuple[ProviderAdapter, ...]:
        return tuple(self._adapters_by_id.values())


_DEFAULT_REGISTRY = ProviderAdapterRegistry()


def register_provider_adapter(adapter: ProviderAdapter) -> ProviderAdapter:
    """Register reviewed application code only; never call from a model-pack manifest."""
    return _DEFAULT_REGISTRY.register(adapter)


def resolve_provider_adapter(protocol: str, api_format: str, capability: str) -> ProviderAdapter:
    return _DEFAULT_REGISTRY.resolve(protocol, api_format, capability)


def resolve_provider_request(
    connection: ProviderConnection, request: ProviderRequest
) -> tuple[ProviderAdapter, ProviderCapabilities]:
    return _DEFAULT_REGISTRY.resolve_request(connection, request)


def provider_adapters() -> tuple[ProviderAdapter, ...]:
    return _DEFAULT_REGISTRY.adapters()
