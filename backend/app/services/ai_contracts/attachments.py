from __future__ import annotations

from collections.abc import Sequence


def validate_submitted_attachment_subset(
    *,
    original_media_ids: Sequence[str],
    submitted_media_ids: Sequence[str],
) -> None:
    allowed_ids = {str(media_id).strip() for media_id in original_media_ids if str(media_id).strip()}
    submitted_ids = {str(media_id).strip() for media_id in submitted_media_ids if str(media_id).strip()}
    if not submitted_ids.issubset(allowed_ids):
        raise ValueError("invalid_current_attachment")
