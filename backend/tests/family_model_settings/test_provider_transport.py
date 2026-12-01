from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import certifi
import pytest
from pydantic import SecretStr

from app.services.family_model_settings.errors import (
    FamilyModelEndpointBlocked,
    FamilyModelProviderMediaTypeBlocked,
    FamilyModelProviderResponseTooLarge,
)
from app.services.family_model_settings.network_policy import (
    ProviderNetworkPolicy,
    decode_private_target_allowlist,
)
from app.services.family_model_settings.transport import (
    _PinnedHTTPSConnection,
    EgressProxyHttpDialer,
    PinnedHttpDialer,
    ProviderMedia,
    ProviderResponse,
    ProviderTransport,
    ProviderTransportSettings,
    provider_network_constructor_inventory,
)
from app.services.family_model_settings.probe_contracts import silence_wav
from app.services.family_model_settings.types import ResolvedProviderEndpoint


@dataclass
class FakeResolver:
    answers: tuple[str, ...] = ("93.184.216.34",)

    def resolve_all(self, host: str) -> tuple[str, ...]:
        del host
        return self.answers


@dataclass
class FakeHttpDialer:
    responses: list[ProviderResponse] = field(default_factory=list)
    connected_ips: list[str] = field(default_factory=list)

    def request(
        self,
        *,
        endpoint,
        method: str,
        headers,
        json,
        body,
        max_response_bytes: int,
    ) -> ProviderResponse:
        del method, headers, json, body, max_response_bytes
        self.connected_ips.append(endpoint.resolved_addresses[0])
        return self.responses.pop(0) if self.responses else ProviderResponse(200, {}, b"{}")

    def download(self, *, endpoint, max_bytes: int, allowed_content_types) -> ProviderMedia:
        del max_bytes, allowed_content_types
        self.connected_ips.append(endpoint.resolved_addresses[0])
        return ProviderMedia(content=b"image", content_type="image/png", endpoint=endpoint)


@dataclass
class FakeWebSocketDialer:
    connected_ips: list[str] = field(default_factory=list)

    def connect(self, *, endpoint, headers, connect_timeout_seconds: float):
        del headers, connect_timeout_seconds
        self.connected_ips.append(endpoint.resolved_addresses[0])
        return {"connected": endpoint.normalized_url}


@pytest.fixture()
def resolver() -> FakeResolver:
    return FakeResolver()


@pytest.fixture()
def transport(resolver: FakeResolver) -> ProviderTransport:
    policy = ProviderNetworkPolicy(
        resolver=resolver,
        private_target_allowlist=decode_private_target_allowlist(
            SecretStr('{"http": [], "websocket": []}')
        ),
    )
    return ProviderTransport(
        policy=policy,
        http_dialer=FakeHttpDialer(),
        websocket_dialer=FakeWebSocketDialer(),
        settings=ProviderTransportSettings(
            connect_timeout_seconds=1,
            request_timeout_seconds=2,
            response_max_bytes=8,
            media_max_bytes=16,
            redirect_limit=0,
        ),
    )


def test_transport_reauthorizes_before_each_connect(
    transport: ProviderTransport,
    resolver: FakeResolver,
) -> None:
    http_dialer = transport.http_dialer
    resolver.answers = ("93.184.216.34",)

    transport.request("POST", "https://provider.example/v1/chat", headers={}, json={})
    resolver.answers = ("127.0.0.1",)

    with pytest.raises(FamilyModelEndpointBlocked):
        transport.request("POST", "https://provider.example/v1/chat", headers={}, json={})

    assert http_dialer.connected_ips == ["93.184.216.34"]


def test_redirect_is_not_followed_without_a_new_validated_policy(
    transport: ProviderTransport,
) -> None:
    transport.http_dialer.responses.append(
        ProviderResponse(302, {"location": "http://169.254.169.254/latest"}, b"")
    )

    with pytest.raises(FamilyModelEndpointBlocked):
        transport.request("GET", "https://provider.example/models", headers={})


def test_transport_rejects_response_larger_than_the_configured_bound(
    transport: ProviderTransport,
) -> None:
    transport.http_dialer.responses.append(ProviderResponse(200, {}, b"012345678"))

    with pytest.raises(FamilyModelProviderResponseTooLarge):
        transport.request("GET", "https://provider.example/models", headers={})


def test_media_download_requires_the_adapter_media_host_policy(transport: ProviderTransport) -> None:
    source = transport.policy.authorize("https://provider.example/v1/images", protocol="http")

    media = transport.download_media(
        "https://provider.example/v1/image.png",
        source=source,
        adapter_kind="openai_compatible_http",
    )

    assert media.content == b"image"
    with pytest.raises(FamilyModelEndpointBlocked):
        transport.download_media(
            "https://other.example/image.png",
            source=source,
            adapter_kind="openai_compatible_http",
        )


def test_websocket_uses_the_same_fresh_authorization_boundary(
    transport: ProviderTransport,
    resolver: FakeResolver,
) -> None:
    websocket_dialer = transport.websocket_dialer
    resolver.answers = ("93.184.216.34",)

    connection = transport.connect_websocket("wss://provider.example/realtime", headers={})

    assert connection == {"connected": "wss://provider.example/realtime"}
    assert websocket_dialer.connected_ips == ["93.184.216.34"]


def test_websocket_model_query_survives_authorization_and_dns_is_rechecked(
    transport: ProviderTransport, resolver: FakeResolver,
) -> None:
    url = "wss://provider.example/realtime?model=gpt-realtime"
    assert transport.connect_websocket(url, headers={}) == {"connected": url}
    resolver.answers = ("127.0.0.1",)
    with pytest.raises(FamilyModelEndpointBlocked):
        transport.connect_websocket(url, headers={})
    assert transport.websocket_dialer.connected_ips == ["93.184.216.34"]


def test_signed_media_query_is_sent_to_dialer_without_reencoding(transport: ProviderTransport) -> None:
    source = transport.policy.authorize("https://dashscope.aliyuncs.com/api/v1", protocol="http")
    url = "http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/a.png?Signature=A%2B%2F%3D&Expires=123"
    media = transport.download_media(url, source=source, adapter_kind="dashscope")
    assert media.endpoint.normalized_url == url.replace("http://", "https://", 1)
    assert media.endpoint.base_path == "/a.png?Signature=A%2B%2F%3D&Expires=123"


@pytest.mark.parametrize('dialer_type', [PinnedHttpDialer, EgressProxyHttpDialer])
@pytest.mark.parametrize('mime', ['audio/x-wav', ' Audio/X-WAV ; charset=binary'])
def test_official_wav_alias_survives_dialer_and_transport_checks(dialer_type, mime, monkeypatch):
    settings = ProviderTransportSettings(1, 2, 65536, 65536, 0, 'http://egress.example:8080')
    dialer = dialer_type(settings)
    sample = silence_wav()
    requests = []

    def request(**kwargs):
        requests.append(kwargs)
        return ProviderResponse(200, {'content-type': mime}, sample)

    monkeypatch.setattr(dialer, 'request', request)
    transport = ProviderTransport(policy=ProviderNetworkPolicy(resolver=FakeResolver()), settings=settings, http_dialer=dialer)
    source = transport.policy.authorize('https://dashscope.aliyuncs.com/api/v1', protocol='http')
    media = transport.download_media('http://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/a.wav?Signature=fake',
        source=source, adapter_kind='dashscope')
    assert media.content_type == 'audio/wav' and media.content == sample
    assert len(requests) == 1 and requests[0]['headers'] == {}
    assert requests[0]['max_response_bytes'] == settings.media_max_bytes
    assert requests[0]['endpoint'].normalized_url.startswith('https://')


@pytest.mark.parametrize('dialer_type', [PinnedHttpDialer, EgressProxyHttpDialer])
@pytest.mark.parametrize('mime', ['application/octet-stream', 'text/html', 'audio/x-unknown'])
def test_wav_alias_does_not_allow_unrecognized_media_types(dialer_type, mime, monkeypatch):
    settings = ProviderTransportSettings(1, 2, 65536, 65536, 0, 'http://egress.example:8080')
    dialer = dialer_type(settings)
    monkeypatch.setattr(dialer, 'request', lambda **_: ProviderResponse(200, {'content-type': mime}, b'not media'))
    transport = ProviderTransport(policy=ProviderNetworkPolicy(resolver=FakeResolver()), settings=settings, http_dialer=dialer)
    source = transport.policy.authorize('https://dashscope.aliyuncs.com/api/v1', protocol='http')
    with pytest.raises(FamilyModelProviderMediaTypeBlocked):
        transport.download_media('https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/a.wav', source=source, adapter_kind='dashscope')


def test_model_configuration_modules_cannot_bypass_the_shared_transport() -> None:
    assert provider_network_constructor_inventory() == []


def test_network_constructor_inventory_reports_unapproved_sources(tmp_path: Path) -> None:
    source = tmp_path / "unsafe_adapter.py"
    source.write_text("import httpx\nhttpx.Client()\n", encoding="utf-8")

    assert provider_network_constructor_inventory(root=tmp_path) == ["unsafe_adapter.py:httpx.Client"]


def test_pinned_https_connection_uses_certifi_ca_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_create_default_context(*, cafile: str | None = None):
        captured["cafile"] = cafile
        return object()

    monkeypatch.setattr(
        "app.services.family_model_settings.transport.ssl.create_default_context",
        fake_create_default_context,
    )

    _PinnedHTTPSConnection(
        ResolvedProviderEndpoint(
            normalized_url="https://provider.example/v1",
            scheme="https",
            host="provider.example",
            port=443,
            base_path="/v1",
            resolved_addresses=("93.184.216.34",),
            private_target=False,
        ),
        connect_timeout=1,
        request_timeout=2,
    )

    assert captured == {"cafile": certifi.where()}


@pytest.mark.parametrize(
    "mapped_ip",
    [
        "::ffff:100.100.100.200",
        "::ffff:100.64.0.1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "::ffff:10.0.0.1",
    ],
)
def test_ipv4_mapped_ipv6_addresses_are_blocked_by_network_policy(mapped_ip: str) -> None:
    policy = ProviderNetworkPolicy(
        resolver=FakeResolver(answers=(mapped_ip,)),
        private_target_allowlist=decode_private_target_allowlist(
            SecretStr('{"http": [], "websocket": []}')
        ),
    )
    with pytest.raises(FamilyModelEndpointBlocked):
        policy.authorize("https://provider.example/v1/chat", protocol="http")


def test_pinned_websocket_dialer_pins_authorized_ip_through_egress_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from websockets.client import ClientProtocol
    from websockets.uri import parse_uri

    from app.services.family_model_settings import transport as transport_module

    proxy_captured: dict[str, object] = {}
    connect_captured: dict[str, object] = {}

    class _FakeTunnelSocket:
        def __init__(self) -> None:
            self.timeouts: list[float | None] = []

        def settimeout(self, value: float | None) -> None:
            self.timeouts.append(value)

        def close(self) -> None:
            return None

    tunnel_socket = _FakeTunnelSocket()

    def fake_connect_http_proxy(proxy, ws_uri, deadline, *, ssl=None, **kwargs):
        proxy_captured["proxy"] = proxy
        proxy_captured["ws_uri"] = ws_uri
        proxy_captured["deadline"] = deadline
        proxy_captured["ssl"] = ssl
        return tunnel_socket

    def fake_connect(uri: str, **kwargs: object) -> object:
        connect_captured["uri"] = uri
        connect_captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(transport_module, "connect_http_proxy", fake_connect_http_proxy)
    monkeypatch.setattr(transport_module, "connect_websocket", fake_connect)
    dialer = transport_module.PinnedWebSocketDialer(
        ProviderTransportSettings(1, 2, 65536, 65536, 0, "https://egress.example:8443")
    )
    endpoint = ResolvedProviderEndpoint(
        normalized_url="wss://provider.example/realtime?model=gpt-realtime",
        scheme="wss",
        host="provider.example",
        port=443,
        base_path="/realtime?model=gpt-realtime",
        resolved_addresses=("93.184.216.34",),
        private_target=False,
    )
    dialer.connect(
        endpoint=endpoint,
        headers={"Authorization": "Bearer k", "Host": "spoof.example"},
        connect_timeout_seconds=1.0,
    )

    # Proxy CONNECT targets the authorized IP (no second DNS lookup at proxy).
    assert proxy_captured["ws_uri"].host == "93.184.216.34"
    assert proxy_captured["ws_uri"].port == 443
    assert proxy_captured["ssl"] is not None

    # WebSocket handshake runs over the pre-opened tunnel socket using the origin URI.
    assert connect_captured["uri"] == "wss://provider.example/realtime?model=gpt-realtime"
    kwargs = connect_captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["sock"] is tunnel_socket
    assert tunnel_socket.timeouts == [None]
    assert kwargs["proxy"] is None
    assert kwargs["proxy_ssl"] is proxy_captured["ssl"]
    assert kwargs["server_hostname"] == "provider.example"
    assert kwargs["ssl"] is not None
    assert "Host" not in kwargs["additional_headers"]

    # Verify real websockets.ClientProtocol handshake produces a single canonical Host header.
    protocol = ClientProtocol(parse_uri(str(connect_captured["uri"])))
    request = protocol.connect()
    request.headers.update(kwargs["additional_headers"])
    wire = request.serialize().decode("utf-8")
    host_lines = [line for line in wire.split("\r\n") if line.lower().startswith("host:")]
    assert host_lines == ["Host: provider.example"]
