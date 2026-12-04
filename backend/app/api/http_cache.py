from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
import re

from fastapi import Response, status

PRIVATE_NO_CACHE_CONTROL = "private, no-cache"
PRIVATE_VARY_HEADER = "Authorization"

_ETAG_TOKEN_RE = re.compile(r'(?:W/)?"(?:\\.|[^"\\])*"')


def build_weak_etag(payload: object) -> str:
    """Build a deterministic RFC 9110 weak ETag from a canonical JSON snapshot."""
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    return f'W/"{digest}"'


def _strip_weak_prefix(tag: str) -> str:
    stripped = tag.strip()
    if stripped.startswith("W/"):
        return stripped[2:]
    return stripped


def extract_if_none_match(headers: Mapping[str, str]) -> str | None:
    """Combine multiple RFC 9110 §5.3 If-None-Match header lines into one list."""
    getlist = getattr(headers, "getlist", None)
    if callable(getlist):
        values = [str(value).strip() for value in getlist("if-none-match") if str(value).strip()]
        return ", ".join(values) if values else None
    raw = headers.get("if-none-match")
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def if_none_match_matches(if_none_match: str | None, etag: str) -> bool:
    """RFC 9110 §13.1.2 weak comparison for If-None-Match header values."""
    if not if_none_match:
        return False
    raw = if_none_match.strip()
    if not raw:
        return False
    if raw == "*":
        return True
    target = _strip_weak_prefix(etag)
    for token in _ETAG_TOKEN_RE.findall(raw):
        if _strip_weak_prefix(token) == target:
            return True
    return False


def apply_private_etag_headers(response: Response, *, etag: str) -> None:
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = PRIVATE_NO_CACHE_CONTROL
    response.headers["Vary"] = PRIVATE_VARY_HEADER


def build_not_modified_response(
    *,
    etag: str,
    extra_headers: Mapping[str, str] | None = None,
) -> Response:
    headers = {
        **(dict(extra_headers) if extra_headers else {}),
        "ETag": etag,
        "Cache-Control": PRIVATE_NO_CACHE_CONTROL,
        "Vary": PRIVATE_VARY_HEADER,
    }
    return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
