from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
from typing import Literal, cast

import jwt
from jwt import InvalidTokenError

from app.core.config import get_settings
from app.core.utils import utcnow

ALGORITHM = "HS256"
MEDIA_ACCESS_AUDIENCE = "culina-media-access"
MediaVariantName = Literal["original", "thumb", "card", "large"]
MEDIA_VARIANTS = frozenset({"original", "thumb", "card", "large"})


class AccessTicketInvalid(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class EncodedTicket:
    token: str
    expires_at: datetime
    ticket_id: str


@dataclass(frozen=True, slots=True)
class MediaAccessClaims:
    media_id: str
    family_id: str
    variant: MediaVariantName
    ticket_id: str
    expires_at: datetime


def _required_string(payload: dict, key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AccessTicketInvalid("Access ticket claim is invalid")
    return value


def _expires_at(payload: dict) -> datetime:
    value = payload.get("exp")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AccessTicketInvalid("Access ticket expiry is invalid")
    return datetime.fromtimestamp(value, tz=UTC)


def _decode(token: str, *, audience: str, ticket_type: str) -> dict:
    if not token:
        raise AccessTicketInvalid("Access ticket is missing")
    try:
        payload = jwt.decode(
            token,
            get_settings().jwt_secret,
            algorithms=[ALGORITHM],
            audience=audience,
            options={"require": ["aud", "exp", "iat"]},
        )
    except InvalidTokenError as exc:
        raise AccessTicketInvalid("Access ticket is invalid or expired") from exc
    if payload.get("typ") != ticket_type:
        raise AccessTicketInvalid("Access ticket type is invalid")
    return payload


def create_media_access_ticket(
    *,
    media_id: str,
    family_id: str,
    variant: MediaVariantName,
) -> EncodedTicket:
    if not media_id or not family_id or variant not in MEDIA_VARIANTS:
        raise ValueError("Media access ticket scope is invalid")
    settings = get_settings()
    ttl_seconds = int(settings.media_access_url_ttl_seconds)
    # Use overlapping half-TTL time buckets so repeated serializations within
    # a bucket yield byte-identical cacheable URLs while remaining validity
    # always stays in (ttl // 2, ttl] and never expires right after issuance.
    bucket_seconds = max(1, ttl_seconds // 2)
    now_ts = int(utcnow().timestamp())
    bucket_start_ts = (now_ts // bucket_seconds) * bucket_seconds
    issued_at = datetime.fromtimestamp(bucket_start_ts, tz=UTC)
    expires_at = datetime.fromtimestamp(bucket_start_ts + 2 * bucket_seconds, tz=UTC)
    ticket_digest = hashlib.sha256(
        f"culina-media-ticket-v1:{family_id}:{media_id}:{variant}:{bucket_start_ts}".encode("utf-8")
    ).hexdigest()[:24]
    ticket_id = f"media_ticket-{ticket_digest}"
    token = jwt.encode(
        {
            "aud": MEDIA_ACCESS_AUDIENCE,
            "typ": "media_access",
            "media_id": media_id,
            "family_id": family_id,
            "variant": variant,
            "jti": ticket_id,
            "iat": issued_at,
            "exp": expires_at,
        },
        settings.jwt_secret,
        algorithm=ALGORITHM,
    )
    return EncodedTicket(token=token, expires_at=expires_at, ticket_id=ticket_id)


def decode_media_access_ticket(token: str) -> MediaAccessClaims:
    payload = _decode(
        token,
        audience=MEDIA_ACCESS_AUDIENCE,
        ticket_type="media_access",
    )
    variant = _required_string(payload, "variant")
    if variant not in MEDIA_VARIANTS:
        raise AccessTicketInvalid("Media access ticket variant is invalid")
    return MediaAccessClaims(
        media_id=_required_string(payload, "media_id"),
        family_id=_required_string(payload, "family_id"),
        variant=cast(MediaVariantName, variant),
        ticket_id=_required_string(payload, "jti"),
        expires_at=_expires_at(payload),
    )
