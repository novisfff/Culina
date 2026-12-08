from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.services.ai_contracts.errors import AIConflictError
from app.models.domain import Recipe
from app.schemas.recipes import CreateRecipeRequest
from app.services.ai_contracts.occ import (
    extract_supplied_row_version,
    parse_expected_row_version,
)
from app.services.ai_operations.image_jobs import (
    build_recipe_image_request,
    enqueue_ai_entity_image_generation,
)
from app.services.recipe_deletion import RecipeHasHistoryError, delete_recipe_with_guard
from app.services.recipe_ingredient_refs import RecipeIngredientReferenceError
from app.services.recipe_versions import RECIPE_STALE_MESSAGE, RecipeConflictError
from app.services.recipe_writes import (
    RecipeMediaJobNotFoundError,
    RecipeNotFoundError,
    create_recipe,
    update_recipe,
)


def execute_recipe_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
) -> Recipe:
    if (
        not isinstance(payload, dict)
        or payload.get("schemaVersion") != "recipe_operation.v1"
        or payload.get("action") not in {"create", "update", "delete"}
        or not isinstance(payload.get("payload"), dict)
    ):
        raise ValueError("菜谱草稿仅支持 recipe_operation.v1，请提供有效的 action 与 payload")
    action = str(payload["action"])
    if action == "create":
        recipe_in = CreateRecipeRequest.model_validate(payload["payload"])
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
        except RecipeConflictError as exc:
            raise AIConflictError(str(exc)) from exc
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
    expected_row_version = parse_expected_row_version(
        extract_supplied_row_version(payload, "expectedRowVersion", "expected_row_version")
    )
    if action == "delete":
        recipe = db.scalar(
            select(Recipe)
            .where(Recipe.family_id == family_id, Recipe.id == target_id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        if recipe is None:
            raise AIConflictError("菜谱不存在或已被删除")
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
                expected_row_version=expected_row_version,
                activity_summary=f"AI 删除菜谱 {title}",
            )
            # Flush delete statements inside the try block so StaleDataError from
            # Recipe/Food version checks is mapped to AIConflictError under autoflush=False.
            db.flush()
        except LookupError as exc:
            raise AIConflictError("菜谱不存在或已被删除") from exc
        except (RecipeConflictError, RecipeHasHistoryError) as exc:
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

    recipe_in = CreateRecipeRequest.model_validate(payload.get("payload") or {})
    try:
        return update_recipe(
            db,
            family_id=family_id,
            user_id=user_id,
            recipe_id=target_id,
            payload=recipe_in,
            expected_row_version=expected_row_version,
            activity_summary=lambda updated: f"AI 更新菜谱 {updated.title}",
            synced_food_activity_summary=lambda food, created: (
                f"{'AI 补建' if created else 'AI 同步更新'}家常菜 {food.name}"
            ),
        ).recipe
    except RecipeNotFoundError as exc:
        raise AIConflictError("菜谱不存在或已被删除") from exc
    except RecipeConflictError as exc:
        raise AIConflictError(exc.message) from exc
    except StaleDataError as exc:
        raise AIConflictError(RECIPE_STALE_MESSAGE) from exc
    except (RecipeIngredientReferenceError, RecipeMediaJobNotFoundError) as exc:
        raise ValueError(str(exc)) from exc
