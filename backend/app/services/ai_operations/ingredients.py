from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.services.ai_contracts.errors import AIConflictError
from app.models.domain import Ingredient
from app.schemas.ingredients import (
    CreateIngredientRequest,
    IngredientPayloadRequest,
    IngredientTrackingModeTransitionRequest,
)
from app.services.ai_operations.common import (
    assert_row_version_matches,
    extract_supplied_row_version,
    parse_expected_row_version,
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
    create_ingredient,
    transition_ingredient_tracking_mode_and_reindex,
    update_ingredient,
)
from app.services.inventory_versions import STALE_INVENTORY_DETAIL, InventoryConflictError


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
            activity_summary=lambda created: f"AI 创建食材 {created.name}",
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

    expected_row_version = parse_expected_row_version(
        extract_supplied_row_version(payload, "expectedRowVersion", "expected_row_version")
    )

    if action == "transition_tracking_mode":
        request = IngredientTrackingModeTransitionRequest.model_validate(payload.get("payload") or {})
        if request.expected_ingredient_row_version != expected_row_version:
            raise ValueError("食材版本基线与切换请求不一致")
        try:
            return transition_ingredient_tracking_mode_and_reindex(
                db,
                family_id=family_id,
                user_id=user_id,
                ingredient_id=str(payload.get("targetId") or ""),
                request=request,
            )
        except StaleDataError as exc:
            raise AIConflictError(STALE_INVENTORY_DETAIL) from exc

    ingredient_in = IngredientPayloadRequest.model_validate(payload.get("payload") or {})

    def _verify_ingredient_row_version(current_ingredient: Ingredient) -> None:
        assert_row_version_matches(
            actual=current_ingredient.row_version,
            expected=expected_row_version,
            label=f"食材 {current_ingredient.name}",
        )

    try:
        return update_ingredient(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_id=str(payload.get("targetId") or ""),
            payload=ingredient_in,
            before_update_check=_verify_ingredient_row_version,
            activity_summary=lambda updated: f"AI 更新食材 {updated.name}",
        )
    except IngredientNotFoundError as exc:
        raise AIConflictError("食材不存在或已被删除") from exc
    except (InventoryConflictError, StaleDataError) as exc:
        raise AIConflictError(str(exc) if isinstance(exc, InventoryConflictError) else STALE_INVENTORY_DETAIL) from exc
    except (
        UnitConversionError,
        IngredientTrackingModeMismatchError,
        IngredientMediaJobNotFoundError,
    ) as exc:
        raise ValueError(str(exc)) from exc
