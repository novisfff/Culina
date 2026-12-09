from __future__ import annotations

import codecs
from itertools import chain
import json
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.services.family_model_settings.errors import FamilyModelProviderTransportError
from app.services.family_model_settings.transport import ProviderResponse, ProviderTransport
from app.services.family_model_settings.streaming import ProviderStreamResponse
from app.ai.runtime.execution_guard import current_stream_cancel_check
from app.services.family_model_settings.types import (
    DispatchCredential,
    ResolvedCapabilityBinding,
)


_SAFE_MEDIA_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]{0,31}/[a-z0-9][a-z0-9.+-]{0,63}$")
_SSE_LEADING_PREFIXES = (b"data:", b"event:", b"id:", b"retry:", b":")
_HEARTBEAT_SSE_EVENTS = frozenset({"ping", "heartbeat", "keepalive", "keep-alive"})


def _safe_media_type(raw_content_type: str | None) -> str:
    if not raw_content_type or not raw_content_type.strip():
        return "missing"
    media_type = raw_content_type.split(";", 1)[0].strip().lower()
    return media_type if _SAFE_MEDIA_TYPE_RE.fullmatch(media_type) else "other"


class FamilyProviderHttpStatusError(FamilyModelProviderTransportError):
    """A safe, status-only provider rejection.

    Provider response payloads can contain customer data and credentials.  The
    runtime needs a status code for the existing optional-parameter handling,
    but deliberately never retains or renders the remote response body.
    """

    def __init__(self, status_code: int) -> None:
        self.code = "family_model_provider_http_rejected"
        self.status_code = status_code
        Exception.__init__(self, f"{self.code} (http_status={status_code})")


class FamilyProviderResponseInvalidError(FamilyModelProviderTransportError):
    """Safe, payload-free diagnostic subtype for invalid provider responses."""

    def __init__(
        self,
        *,
        reason: str,
        status_code: int | None = None,
        content_type: str | None = None,
        events_received: int | None = None,
    ) -> None:
        self.code = "family_model_provider_response_invalid"
        self.reason = reason
        self.status_code = status_code
        self.content_type = _safe_media_type(content_type)
        self.events_received = events_received
        parts = [f"reason={reason}"]
        if status_code is not None:
            parts.append(f"http_status={status_code}")
        parts.append(f"content_type={self.content_type}")
        if events_received is not None:
            parts.append(f"events={events_received}")
        Exception.__init__(self, f"{self.code} ({', '.join(parts)})")


def binding_endpoint_url(binding: ResolvedCapabilityBinding, suffix: str) -> str:
    """Append an adapter-owned path without accepting a caller-provided URL."""

    parsed = urlsplit(binding.endpoint.normalized_url)
    base_path = parsed.path.rstrip("/")
    path = f"{base_path}/{suffix.lstrip('/')}"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def dashscope_compatible_endpoint_url(binding: ResolvedCapabilityBinding, suffix: str) -> str:
    """Map DashScope native `/api/v1` (or prefixed `.../api/v1`) base paths to `.../compatible-mode/v1` while preserving authorized origin."""

    parsed = urlsplit(binding.endpoint.normalized_url)
    base_path = parsed.path.rstrip("/")
    if not base_path or base_path == "/api/v1":
        base_path = "/compatible-mode/v1"
    elif base_path.endswith("/api/v1"):
        base_path = f"{base_path[:-len('/api/v1')]}/compatible-mode/v1"
    path = f"{base_path}/{suffix.lstrip('/')}"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _authorization_headers(
    binding: ResolvedCapabilityBinding,
    credential: DispatchCredential,
    *,
    stream: bool,
) -> dict[str, str]:
    headers = {
        "Accept": "text/event-stream" if stream else "application/json",
        "Content-Type": "application/json",
    }
    if binding.auth_mode == "api_key":
        if not credential.api_key:
            raise FamilyModelProviderTransportError("family_model_secret_unavailable")
        headers["Authorization"] = f"Bearer {credential.api_key}"
    return headers


def _json_object(response: ProviderResponse) -> dict[str, Any]:
    content_type = response.header("content-type")
    if not response.content or not response.content.strip():
        raise FamilyProviderResponseInvalidError(
            reason="non_sse_empty_body",
            status_code=response.status_code,
            content_type=content_type,
        )
    try:
        payload = response.json()
    except FamilyModelProviderTransportError as exc:
        raise FamilyProviderResponseInvalidError(
            reason="non_sse_invalid_json",
            status_code=response.status_code,
            content_type=content_type,
        ) from exc
    if not isinstance(payload, dict):
        raise FamilyProviderResponseInvalidError(
            reason="non_sse_non_object",
            status_code=response.status_code,
            content_type=content_type,
        )
    return payload


def _sse_lines(
    chunks: Iterator[bytes],
    *,
    status_code: int | None = None,
    content_type: str | None = None,
) -> Iterator[str]:
    decoder = codecs.getincrementaldecoder("utf-8-sig")("strict")
    pending = ""
    after_cr = False
    try:
        for chunk in chunks:
            text = decoder.decode(chunk)
            start = 0
            for index, char in enumerate(text):
                if after_cr:
                    after_cr = False
                    if char == "\n":
                        start = index + 1
                        continue
                if char in "\r\n":
                    yield pending + text[start:index]
                    pending = ""
                    start = index + 1
                    after_cr = char == "\r"
            pending += text[start:]
        pending += decoder.decode(b"", final=True)
        if pending:
            yield pending
    except UnicodeDecodeError as exc:
        raise FamilyProviderResponseInvalidError(
            reason="sse_utf8_invalid",
            status_code=status_code,
            content_type=content_type,
        ) from exc


def _peek_sse_or_collect(chunks: Iterator[bytes]) -> tuple[bool, Iterator[bytes] | bytes]:
    """Sniff leading bytes when Content-Type is not text/event-stream.

    Some OpenAI-compatible gateways stream valid SSE frames under a generic
    Content-Type (e.g. `application/octet-stream` or `text/plain`).  If the
    leading bytes match an SSE field/comment prefix, replay the buffered bytes
    incrementally into the SSE parser instead of buffering the full body.
    """
    buffered: list[bytes] = []
    probe = bytearray()
    for chunk in chunks:
        buffered.append(chunk)
        probe.extend(chunk)
        trimmed = bytes(probe)
        if b"\xef\xbb\xbf".startswith(trimmed) and len(trimmed) < 3:
            continue
        if trimmed.startswith(b"\xef\xbb\xbf"):
            trimmed = trimmed[3:]
        trimmed = trimmed.lstrip(b" \t\r\n")
        if not trimmed:
            if len(probe) >= 64:
                break
            continue
        if any(trimmed.startswith(prefix) for prefix in _SSE_LEADING_PREFIXES):
            return True, chain(buffered, chunks)
        if any(prefix.startswith(trimmed) for prefix in _SSE_LEADING_PREFIXES):
            if len(probe) < 16:
                continue
        break
    return False, b"".join(buffered) + b"".join(chunks)


def _unwrap_nested_sse_lines(
    data_lines: list[str],
    *,
    event_name: str | None,
) -> tuple[list[str], str | None] | None:
    """Unwrap one layer of proxy-duplicated SSE lines (e.g. `data:data: {...}`).

    Some gateways (such as Spring WebFlux SSE relays) re-encode an upstream SSE
    stream line-by-line as `data:<upstream-line>`, producing `data:data: {...}`,
    `data:data: [DONE]`, and `data:` separator lines.  Only unwrap when every
    non-empty line in the event is itself a valid SSE field/comment line so
    malformed payloads still fail closed.
    """
    non_empty = [line for line in data_lines if line.strip()]
    if not non_empty:
        return None
    inner_data_lines: list[str] = []
    inner_event_name: str | None = None
    for line in non_empty:
        if line.startswith("data:"):
            value = line[5:]
            inner_data_lines.append(value[1:] if value.startswith(" ") else value)
        elif line.startswith("event:"):
            inner_event_name = line[6:].strip().lower() or None
        elif line.startswith(("id:", "retry:", ":")):
            continue
        else:
            return None
    return inner_data_lines, (inner_event_name if inner_event_name is not None else event_name)


def _parse_sse_event_payloads(
    data_lines: list[str],
    *,
    event_name: str | None,
    status_code: int,
    content_type: str | None,
    events_received: int,
    allow_nested_unwrap: bool = True,
) -> tuple[list[dict[str, Any]], bool]:
    """Parse one SSE event's `data:` lines into `(payloads, saw_done)`.

    Standard single-line and multiline JSON events parse on the first
    `json.loads`.  If a relay double-wraps SSE frames (`data:data: {...}`),
    unwrap one nested SSE layer only when every non-empty line is a valid SSE
    field/comment line.  If a non-compliant proxy omits blank lines between
    consecutive single-line `data:` frames (e.g. `data: {...}\\ndata: [DONE]`),
    recover line-by-line only when every non-empty line is either `[DONE]` or a
    valid JSON object; otherwise fail closed.
    """
    raw = "\n".join(data_lines).strip()
    if not raw:
        return [], False
    if raw == "[DONE]":
        return [], True
    if allow_nested_unwrap:
        unwrapped = _unwrap_nested_sse_lines(data_lines, event_name=event_name)
        if unwrapped is not None:
            inner_data_lines, inner_event_name = unwrapped
            return _parse_sse_event_payloads(
                inner_data_lines,
                event_name=inner_event_name,
                status_code=status_code,
                content_type=content_type,
                events_received=events_received,
                allow_nested_unwrap=False,
            )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        if event_name in _HEARTBEAT_SSE_EVENTS:
            return [], False
        if len(data_lines) > 1:
            recovered: list[dict[str, Any]] = []
            saw_done = False
            all_valid = True
            for item in data_lines:
                piece = item.strip()
                if not piece:
                    continue
                if piece == "[DONE]":
                    saw_done = True
                    break
                try:
                    parsed = json.loads(piece)
                except json.JSONDecodeError:
                    all_valid = False
                    break
                if not isinstance(parsed, dict):
                    all_valid = False
                    break
                recovered.append(parsed)
            if all_valid and (recovered or saw_done):
                return recovered, saw_done
        raise FamilyProviderResponseInvalidError(
            reason="sse_invalid_json",
            status_code=status_code,
            content_type=content_type,
            events_received=events_received,
        ) from exc
    if not isinstance(payload, dict):
        if event_name in _HEARTBEAT_SSE_EVENTS:
            return [], False
        raise FamilyProviderResponseInvalidError(
            reason="sse_non_object",
            status_code=status_code,
            content_type=content_type,
            events_received=events_received,
        )
    return [payload], False


def _sse_events(response: ProviderStreamResponse) -> Iterator[dict[str, Any]]:
    """Emit complete events immediately, never treat a truncated SSE as success."""
    chunks = response.iter_bytes(check_cancel=current_stream_cancel_check())
    content_type = response.header("content-type")
    try:
        if "text/event-stream" in (content_type or "").lower():
            sse_chunks: Iterator[bytes] = chunks
        else:
            is_sse, sniffed = _peek_sse_or_collect(chunks)
            if not is_sse:
                assert isinstance(sniffed, bytes)
                payload = _json_object(ProviderResponse(response.status_code, response.headers, sniffed))
                if "error" in payload:
                    raise FamilyModelProviderTransportError("family_model_provider_stream_rejected")
                yield payload
                return
            assert not isinstance(sniffed, bytes)
            sse_chunks = sniffed

        data_lines: list[str] = []
        event_name: str | None = None
        events_received = 0
        for line in _sse_lines(
            sse_chunks,
            status_code=response.status_code,
            content_type=content_type,
        ):
            if line.strip():
                if line.startswith("data:"):
                    value = line[5:]
                    data_lines.append(value[1:] if value.startswith(" ") else value)
                elif line.startswith("event:"):
                    event_name = line[6:].strip().lower() or None
                continue
            if not data_lines:
                event_name = None
                continue
            payloads, saw_done = _parse_sse_event_payloads(
                data_lines,
                event_name=event_name,
                status_code=response.status_code,
                content_type=content_type,
                events_received=events_received,
            )
            data_lines.clear()
            event_name = None
            for payload in payloads:
                if "error" in payload:
                    raise FamilyModelProviderTransportError("family_model_provider_stream_rejected")
                events_received += 1
                yield payload
                if payload.get("type") in {"response.completed", "response.failed", "response.incomplete"}:
                    return
            if saw_done:
                return
        raise FamilyModelProviderTransportError("family_model_provider_stream_incomplete")
    finally:
        chunks.close()


class _OwnedEventStream(Iterator[dict[str, Any]]):
    """Own the already-open response, including close before the first next()."""

    def __init__(self, response: ProviderStreamResponse, stack: ExitStack):
        self._events = _sse_events(response)
        self._stack = stack

    def __next__(self) -> dict[str, Any]:
        try:
            return next(self._events)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        try:
            self._events.close()
        finally:
            self._stack.close()


@contextmanager
def closing_provider_stream(stream: Any) -> Iterator[Any]:
    # SDK/test iterators need not implement context managers. Real family
    # streams must close deterministically if a message callback raises.
    try:
        yield stream
    finally:
        close = getattr(stream, "close", None)
        if close is not None:
            close()


@dataclass(slots=True)
class DeferredBindingTransport:
    """Transport facade that resolves the dispatch-pinned secret just in time."""

    binding: ResolvedCapabilityBinding
    transport: ProviderTransport
    resolve_credential: Callable[
        [ResolvedCapabilityBinding, str | None], DispatchCredential
    ]
    endpoint_url_builder: Callable[
        [ResolvedCapabilityBinding, str], str
    ] = binding_endpoint_url

    def request_json(
        self,
        *,
        suffix: str,
        payload: Mapping[str, Any],
        stream: bool,
    ) -> dict[str, Any] | Iterator[dict[str, Any]]:
        credential: DispatchCredential | None = None
        try:
            credential = self.resolve_credential(self.binding, None)
            if stream:
                return self._stream_json(suffix=suffix, payload=payload, credential=credential)
            response = self.transport.request(
                "POST",
                self.endpoint_url_builder(self.binding, suffix),
                headers=_authorization_headers(
                    self.binding,
                    credential,
                    stream=stream,
                ),
                json=dict(payload),
            )
        finally:
            # DispatchCredential is a short-lived boundary object.  Dropping
            # our reference here avoids keeping plaintext beyond one send.
            credential = None
        if not 200 <= response.status_code < 300:
            raise FamilyProviderHttpStatusError(response.status_code)
        return _json_object(response)

    def _stream_json(
        self, *, suffix: str, payload: Mapping[str, Any],
        credential: DispatchCredential,
    ) -> Iterator[dict[str, Any]]:
        stack = ExitStack()
        try:
            response = stack.enter_context(self.transport.stream_request(
                "POST", self.endpoint_url_builder(self.binding, suffix),
                headers=_authorization_headers(self.binding, credential, stream=True),
                json=dict(payload),
            ))
            if not 200 <= response.status_code < 300:
                raise FamilyProviderHttpStatusError(response.status_code)
            return _OwnedEventStream(response, stack)
        except BaseException:
            stack.close()
            raise
