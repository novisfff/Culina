from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.utils import create_id, utcnow
from app.models.domain import AIImageGenerationJob
from app.services.ai_contracts.image_requests import ImageGenerationRequest, request_to_payload
from app.services.family_model_settings.resolver import FamilyModelConfigurationResolver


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
