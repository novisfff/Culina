from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.ai.errors import AIConflictError
from app.models.domain import Recipe
from app.schemas.recipes import CreateRecipeRequest, UpdateRecipeRequest
from app.services.ai_operations.image_jobs import (
    build_recipe_image_request,
    enqueue_ai_entity_image_generation,
)
from app.services.recipe_deletion import RecipeHasHistoryError, delete_recipe_with_guard
from app.services.recipe_ingredient_refs import RecipeIngredientReferenceError
from app.services.recipe_versions import RECIPE_STALE_MESSAGE
from app.services.recipe_writes import (
    RecipeMediaJobNotFoundError,
    RecipeNotFoundError,
    create_recipe,
    update_recipe,
)


class UpdatedAtValidator(Protocol):
    def __call__(self, *, actual: datetime | None, expected: str, label: str) -> None: ...


def execute_recipe_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    assert_updated_at_matches: UpdatedAtValidator,
) -> Recipe:
    action = str(payload.get("action") or "")
    if not action or action == "create":
        effective_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload
        recipe_in = CreateRecipeRequest.model_validate(effective_payload)
        try:
            result = create_recipe(
                db,
                family_id=family_id,
                user_id=user_id,
                payload=recipe_in,
                activity_summary=lambda created: f"AI 创建菜谱 {created.title}",
                synced_food_activity_summary=lambda food, created: (
                    f"AI {'自动创建' if created else '关联'}家常菜 {food.name}"
                ),
            )
        except (RecipeIngredientReferenceError, RecipeMediaJobNotFoundError) as exc:
            raise ValueError(str(exc)) from exc
        except StaleDataError as exc:
            raise AIConflictError(RECIPE_STALE_MESSAGE) from exc
        if not recipe_in.pending_image_job_id:
            enqueue_ai_entity_image_generation(
                db,
                family_id=family_id,
                user_id=user_id,
                request=build_recipe_image_request(
                    {
                        **recipe_in.model_dump(mode="json"),
                        "ingredient_items": list(result.normalized_ingredients),
                    }
                ),
                media_ids=recipe_in.media_ids,
                target_entity_type="recipe",
                target_entity_id=result.recipe.id,
            )
        return result.recipe

    target_id = str(payload.get("targetId") or "")
    if action == "delete":
        recipe = db.scalar(
            select(Recipe)
            .where(Recipe.family_id == family_id, Recipe.id == target_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if recipe is None:
            raise AIConflictError("菜谱不存在或已被删除")
        assert_updated_at_matches(
            actual=recipe.updated_at,
            expected=str(payload.get("baseUpdatedAt")),
            label=f"菜谱 {recipe.title}",
        )
        title = recipe.title
        recipe_id = recipe.id
        difficulty = recipe.difficulty
        row_version = int(recipe.row_version)
        try:
            delete_recipe_with_guard(
                db,
                family_id=family_id,
                actor_id=user_id,
                recipe_id=recipe_id,
                activity_summary=f"AI 删除菜谱 {title}",
            )
            # Flush delete statements inside the try block so StaleDataError from
            # Recipe/Food version checks is mapped to AIConflictError under autoflush=False.
            db.flush()
        except LookupError as exc:
            raise AIConflictError("菜谱不存在或已被删除") from exc
        except RecipeHasHistoryError as exc:
            raise AIConflictError(str(exc)) from exc
        except StaleDataError as exc:
            raise AIConflictError(RECIPE_STALE_MESSAGE) from exc
        return Recipe(
            id=recipe_id,
            family_id=family_id,
            title=title,
            servings=0,
            prep_minutes=0,
            difficulty=difficulty,
            tips="",
            scene_tags=[],
            row_version=row_version,
            created_by=user_id,
            updated_by=user_id,
        )

    recipe_in = UpdateRecipeRequest.model_validate(payload.get("payload") or {})
    expected_updated_at = str(payload.get("baseUpdatedAt"))

    def _verify_recipe_updated_at(current_recipe: Recipe) -> None:
        assert_updated_at_matches(
            actual=current_recipe.updated_at,
            expected=expected_updated_at,
            label=f"菜谱 {current_recipe.title}",
        )

    try:
        return update_recipe(
            db,
            family_id=family_id,
            user_id=user_id,
            recipe_id=target_id,
            payload=recipe_in,
            before_update_check=_verify_recipe_updated_at,
            activity_summary=lambda updated: f"AI 更新菜谱 {updated.title}",
            synced_food_activity_summary=lambda food, created: (
                f"{'AI 补建' if created else 'AI 同步更新'}家常菜 {food.name}"
            ),
        ).recipe
    except RecipeNotFoundError as exc:
        raise AIConflictError("菜谱不存在或已被删除") from exc
    except StaleDataError as exc:
        raise AIConflictError(RECIPE_STALE_MESSAGE) from exc
    except (RecipeIngredientReferenceError, RecipeMediaJobNotFoundError) as exc:
        raise ValueError(str(exc)) from exc
