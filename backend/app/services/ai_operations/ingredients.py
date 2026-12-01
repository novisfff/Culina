from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.ai.errors import AIConflictError
from app.models.domain import Ingredient
from app.schemas.ingredients import (
    CreateIngredientRequest,
    IngredientPayloadRequest,
    IngredientTrackingModeTransitionRequest,
)
from app.services.ai_operations.image_jobs import (
    build_ingredient_image_request,
    enqueue_ai_entity_image_generation,
)
from app.services.ingredient_units import UnitConversionError
from app.services.ingredient_writes import (
    IngredientMediaJobNotFoundError,
    IngredientNotFoundError,
    IngredientTrackingModeMismatchError,
    UpdatedAtValidator,
    create_ingredient,
    transition_ingredient_tracking_mode_and_reindex,
    update_ingredient,
)
from app.services.inventory_versions import InventoryConflictError


def _create_ai_ingredient(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient_in: CreateIngredientRequest,
) -> Ingredient:
    try:
        ingredient = create_ingredient(
            db,
            family_id=family_id,
            user_id=user_id,
            payload=ingredient_in,
            source="ai",
        )
    except (UnitConversionError, IngredientMediaJobNotFoundError) as exc:
        raise ValueError(str(exc)) from exc
    if not ingredient_in.pending_image_job_id:
        enqueue_ai_entity_image_generation(
            db,
            family_id=family_id,
            user_id=user_id,
            request=build_ingredient_image_request(ingredient_in.model_dump(mode="json")),
            media_ids=ingredient_in.media_ids,
            target_entity_type="ingredient",
            target_entity_id=ingredient.id,
        )
    return ingredient


def execute_ingredient_profile_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    assert_updated_at_matches: UpdatedAtValidator,
) -> Ingredient | list[Ingredient]:
    operations = payload.get("operations")
    if isinstance(operations, list):
        created: list[Ingredient] = []
        for operation in operations:
            if not isinstance(operation, dict) or str(operation.get("action") or "") != "create":
                raise ValueError("食材档案批量草稿只支持新增食材")
            ingredient_in = CreateIngredientRequest.model_validate(operation.get("payload") or {})
            created.append(
                _create_ai_ingredient(
                    db,
                    family_id=family_id,
                    user_id=user_id,
                    ingredient_in=ingredient_in,
                )
            )
        return created

    action = str(payload.get("action") or "create")
    if action == "create":
        ingredient_in = CreateIngredientRequest.model_validate(payload.get("payload") or {})
        return _create_ai_ingredient(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_in=ingredient_in,
        )

    if action == "transition_tracking_mode":
        request = IngredientTrackingModeTransitionRequest.model_validate(payload.get("payload") or {})
        return transition_ingredient_tracking_mode_and_reindex(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_id=str(payload.get("targetId") or ""),
            request=request,
        )

    ingredient_in = IngredientPayloadRequest.model_validate(payload.get("payload") or {})
    try:
        return update_ingredient(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_id=str(payload.get("targetId") or ""),
            payload=ingredient_in,
            source="ai",
            base_updated_at=str(payload.get("baseUpdatedAt")),
            assert_updated_at_matches=assert_updated_at_matches,
        )
    except IngredientNotFoundError as exc:
        raise AIConflictError("食材不存在或已被删除") from exc
    except InventoryConflictError as exc:
        raise AIConflictError(str(exc)) from exc
    except (
        UnitConversionError,
        IngredientTrackingModeMismatchError,
        IngredientMediaJobNotFoundError,
    ) as exc:
        raise ValueError(str(exc)) from exc
