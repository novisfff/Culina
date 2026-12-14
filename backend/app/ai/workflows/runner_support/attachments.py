from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.runtime.provider import ProviderImageInput
from app.core.utils import create_id
from app.models.domain import MediaAsset
from app.services.ai_contracts.attachments import validate_submitted_attachment_subset
from app.services.media import MEDIA_GC_DELETING_ENTITY_TYPE, active_media_asset_condition
from app.services.serializers import serialize_media_reference


class InvalidCurrentAttachmentError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__("invalid_current_attachment")
        self.code = code


def validate_current_attachment_ids(
    db: Session,
    *,
    family_id: str,
    requested_media_ids: Sequence[str],
    current_attachments: Sequence[Mapping[str, Any]],
    existing_entity_type: str | None = None,
    existing_entity_types: Sequence[str] | None = None,
    existing_entity_id: str | None = None,
) -> list[str]:
    allowed_ids = {
        str(item.get("mediaId") or item.get("media_id") or "").strip()
        for item in current_attachments
        if isinstance(item, Mapping)
    }
    allowed_ids.discard("")
    entity_types = list(
        dict.fromkeys(
            entity_type
            for entity_type in (
                *(existing_entity_types or ()),
                *([existing_entity_type] if existing_entity_type else ()),
            )
            if entity_type
        )
    )
    if entity_types and existing_entity_id:
        allowed_ids.update(
            db.scalars(
                select(MediaAsset.id).where(
                    MediaAsset.family_id == family_id,
                    MediaAsset.entity_type.in_(entity_types),
                    MediaAsset.entity_id == existing_entity_id,
                )
            )
        )
    normalized = list(dict.fromkeys(str(media_id).strip() for media_id in requested_media_ids if str(media_id).strip()))
    for media_id in normalized:
        if media_id in allowed_ids:
            continue
        asset = db.get(MediaAsset, media_id)
        if asset is None or asset.entity_type == MEDIA_GC_DELETING_ENTITY_TYPE:
            raise InvalidCurrentAttachmentError("unknown_media")
        if asset.family_id != family_id:
            raise InvalidCurrentAttachmentError("family_scope_violation")
        raise InvalidCurrentAttachmentError("stale_attachment")
    if not normalized:
        return []
    owned_ids = set(
        db.scalars(
            select(MediaAsset.id).where(
                MediaAsset.family_id == family_id,
                MediaAsset.id.in_(normalized),
                active_media_asset_condition(),
            )
        )
    )
    if owned_ids != set(normalized):
        missing_id = next(media_id for media_id in normalized if media_id not in owned_ids)
        asset = db.get(MediaAsset, missing_id)
        raise InvalidCurrentAttachmentError(
            "family_scope_violation"
            if asset is not None and asset.entity_type != MEDIA_GC_DELETING_ENTITY_TYPE
            else "unknown_media"
        )
    return normalized


_DRAFT_MEDIA_ENTITY_TYPES: dict[str, str] = {
    "recipe": "recipe",
    "food_profile": "food",
    "ingredient_profile": "ingredient",
}


def validate_recipe_step_attachment_ids(
    db: Session,
    *,
    family_id: str,
    steps: Any,
    current_attachments: Sequence[Mapping[str, Any]],
    existing_recipe_id: str | None = None,
) -> None:
    if not isinstance(steps, list):
        return
    requested_ids: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        raw_images = step.get("step_images")
        if not isinstance(raw_images, list):
            continue
        for entry in raw_images:
            if not isinstance(entry, dict):
                continue
            media_id = str(entry.get("media_id") or entry.get("mediaId") or "").strip()
            if media_id:
                requested_ids.append(media_id)
    if not requested_ids:
        return
    validate_current_attachment_ids(
        db,
        family_id=family_id,
        requested_media_ids=requested_ids,
        current_attachments=current_attachments,
        existing_entity_types=("recipe_step", "recipe") if existing_recipe_id else None,
        existing_entity_id=existing_recipe_id,
    )


def validate_draft_media_attachments(
    db: Session,
    *,
    family_id: str,
    draft_type: str,
    payload: dict[str, Any],
    current_attachments: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate and normalize all `media_ids` across top-level, nested `payload`, and batch `operations`.

    Enforces `current_message_only` policy while allowing already-bound media on the target
    entity when `action == "update"` targets a concrete (non-`$ref:`) entity ID.
    """
    entity_type = _DRAFT_MEDIA_ENTITY_TYPES.get(draft_type)
    if entity_type is None or not isinstance(payload, dict):
        return payload

    def _existing_target_id(container: Mapping[str, Any]) -> str | None:
        if str(container.get("action") or "").strip() != "update":
            return None
        raw_target = str(container.get("targetId") or container.get("target_id") or "").strip()
        if not raw_target or raw_target.startswith("$ref:"):
            return None
        return raw_target

    top_target_id = _existing_target_id(payload)
    if payload.get("media_ids"):
        payload["media_ids"] = validate_current_attachment_ids(
            db,
            family_id=family_id,
            requested_media_ids=payload.get("media_ids") or [],
            current_attachments=current_attachments,
            existing_entity_type=entity_type if top_target_id else None,
            existing_entity_id=top_target_id,
        )
    nested_payload = payload.get("payload")
    if isinstance(nested_payload, dict) and nested_payload.get("media_ids"):
        nested_payload["media_ids"] = validate_current_attachment_ids(
            db,
            family_id=family_id,
            requested_media_ids=nested_payload.get("media_ids") or [],
            current_attachments=current_attachments,
            existing_entity_type=entity_type if top_target_id else None,
            existing_entity_id=top_target_id,
        )
    if draft_type == "recipe" and isinstance(nested_payload, dict):
        validate_recipe_step_attachment_ids(
            db,
            family_id=family_id,
            steps=nested_payload.get("steps"),
            current_attachments=current_attachments,
            existing_recipe_id=top_target_id,
        )
    operations = payload.get("operations")
    if isinstance(operations, list):
        for op_entry in operations:
            if not isinstance(op_entry, dict):
                continue
            op_target_id = _existing_target_id(op_entry)
            if op_entry.get("media_ids"):
                op_entry["media_ids"] = validate_current_attachment_ids(
                    db,
                    family_id=family_id,
                    requested_media_ids=op_entry.get("media_ids") or [],
                    current_attachments=current_attachments,
                    existing_entity_type=entity_type if op_target_id else None,
                    existing_entity_id=op_target_id,
                )
            op_payload = op_entry.get("payload")
            if isinstance(op_payload, dict) and op_payload.get("media_ids"):
                op_payload["media_ids"] = validate_current_attachment_ids(
                    db,
                    family_id=family_id,
                    requested_media_ids=op_payload.get("media_ids") or [],
                    current_attachments=current_attachments,
                    existing_entity_type=entity_type if op_target_id else None,
                    existing_entity_id=op_target_id,
                )
            if draft_type == "recipe" and isinstance(op_payload, dict):
                validate_recipe_step_attachment_ids(
                    db,
                    family_id=family_id,
                    steps=op_payload.get("steps"),
                    current_attachments=current_attachments,
                    existing_recipe_id=op_target_id,
                )
    return payload


def normalize_chat_attachments(attachments: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen_media_ids: set[str] = set()
    for attachment in attachments or []:
        if not isinstance(attachment, dict):
            raise ValueError("附件格式不正确")
        attachment_type = str(attachment.get("type") or "image")
        if attachment_type != "image":
            raise ValueError("当前仅支持图片附件")
        media_id = str(attachment.get("media_id") or attachment.get("mediaId") or "").strip()
        if not media_id:
            raise ValueError("图片附件缺少 media_id")
        if media_id in seen_media_ids:
            continue
        seen_media_ids.add(media_id)
        normalized.append(
            {
                "type": "image",
                "media_id": media_id,
                "client_attachment_id": str(
                    attachment.get("client_attachment_id") or attachment.get("clientAttachmentId") or ""
                ).strip()
                or None,
            }
        )
    if len(normalized) > 6:
        raise ValueError("单次最多上传 6 张图片")
    return normalized


def attachment_summaries(assets: list[MediaAsset]) -> list[dict[str, Any]]:
    return [
        {
            "type": "image",
            "mediaId": asset.id,
            "name": asset.name,
            "alt": asset.alt,
            "source": "current_message",
        }
        for asset in assets
    ]


def build_user_message_parts(prompt: str, attachment_assets: list[MediaAsset]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    if prompt.strip():
        parts.append({"id": create_id("ai_part"), "type": "text", "text": prompt.strip()})
    for asset in attachment_assets:
        parts.append(
            {
                "id": create_id("ai_part"),
                "type": "image",
                "image": {
                    "media_id": asset.id,
                    "asset": serialize_media_reference(asset),
                    "alt": asset.alt or asset.name,
                },
            }
        )
    return parts


def provider_images_for_attachments(
    *,
    db: Session,
    family_id: str,
    attachments: list[dict[str, Any]],
    provider_supports_vision: bool,
    read_media_object: Callable[[MediaAsset], tuple[bytes, str]],
) -> list[ProviderImageInput]:
    if not attachments:
        return []
    if not provider_supports_vision:
        raise ValueError("当前 AI 模型暂不支持图片识别，请切换支持视觉输入的模型后再试。")

    media_ids = [str(item.get("mediaId") or item.get("media_id") or "").strip() for item in attachments]
    assets = list(
        db.scalars(
            select(MediaAsset).where(
                MediaAsset.family_id == family_id,
                MediaAsset.id.in_(media_ids),
                active_media_asset_condition(),
            )
        )
    )
    assets_by_id = {asset.id: asset for asset in assets}
    images: list[ProviderImageInput] = []
    for media_id in media_ids:
        asset = assets_by_id.get(media_id)
        if asset is None:
            raise LookupError("图片附件不存在或不属于当前家庭")
        payload, content_type = read_media_object(asset)
        images.append(
            ProviderImageInput(
                media_id=asset.id,
                content_type=content_type,
                payload=payload,
                filename=asset.name,
            )
        )
    return images
