from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.utils import create_id, utcnow
from app.models.domain import AIImageGenerationJob, Food, Ingredient, Recipe
from app.services.ai_contracts.image_requests import ImageGenerationRequest, request_to_payload
from app.services.family_model_settings.resolver import FamilyModelConfigurationResolver


class ArchivedImageTargetError(ValueError):
    """Raised when an AI image render targets an archived entity."""

    def __init__(self, *, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _ensure_target_not_archived(
    db: Session,
    *,
    family_id: str,
    target_entity_type: str | None,
    target_entity_id: str | None,
) -> None:
    if not target_entity_type or not target_entity_id:
        return
    model_by_type = {
        "recipe": (Recipe, "菜谱"),
        "food": (Food, "食物"),
        "ingredient": (Ingredient, "食材"),
    }
    entry = model_by_type.get(target_entity_type)
    if entry is None:
        return
    model, label = entry
    archived_at = db.scalar(
        select(model.archived_at).where(
            model.family_id == family_id,
            model.id == target_entity_id,
        )
    )
    if archived_at is not None:
        raise ArchivedImageTargetError(
            code=f"{target_entity_type}_archived",
            message=f"目标{label}已归档，请先恢复后再生成配图",
        )


def enqueue_image_generation(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    request: ImageGenerationRequest,
    reference_media_id: str | None = None,
    target_entity_type: str | None = None,
    target_entity_id: str | None = None,
    replace_anchor_media_id: str | None = None,
    resolver: FamilyModelConfigurationResolver | None = None,
) -> AIImageGenerationJob:
    _ensure_target_not_archived(
        db,
        family_id=family_id,
        target_entity_type=target_entity_type,
        target_entity_id=target_entity_id,
    )
    binding = (resolver or FamilyModelConfigurationResolver(db)).resolve_active(
        family_id,
        "image_generation",
        request.mode.value,
    )
    now = utcnow()
    job = AIImageGenerationJob(
        id=create_id("image-job"),
        family_id=family_id,
        config_revision_id=binding.config_revision_id,
        user_id=user_id,
        status="queued",
        request_payload=request_to_payload(request),
        reference_media_id=reference_media_id,
        target_entity_type=target_entity_type,
        target_entity_id=target_entity_id,
        replace_anchor_media_id=replace_anchor_media_id,
        bind_status="pending" if target_entity_type and target_entity_id else "unbound",
        created_at=now,
        updated_at=now,
    )
    db.add(job)
    db.flush()
    return job
