from __future__ import annotations

from typing import Any

from app.models.domain import Recipe

RECIPE_STALE_CODE = "recipe_stale"
RECIPE_STALE_MESSAGE = "这道菜谱刚被其他成员更新，请刷新后重试"
RECIPE_STALE_RECOVERY_HINT = "refresh_and_review"


class RecipeConflictError(ValueError):
    """Structured optimistic-concurrency conflict for Recipe writes."""

    def __init__(
        self,
        message: str = RECIPE_STALE_MESSAGE,
        *,
        code: str = RECIPE_STALE_CODE,
        recovery_hint: str = RECIPE_STALE_RECOVERY_HINT,
        recipe_id: str | None = None,
        expected_row_version: int | None = None,
        current_row_version: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.recovery_hint = recovery_hint
        self.recipe_id = recipe_id
        self.expected_row_version = expected_row_version
        self.current_row_version = current_row_version


def require_expected_recipe_version(recipe: Recipe, expected_row_version: int) -> None:
    """Compare integer Recipe.row_version and raise a structured conflict on mismatch."""
    current = getattr(recipe, "row_version", None)
    if current is None:
        raise ValueError("recipe missing row_version")
    current_version = int(current)
    expected_version = int(expected_row_version)
    if current_version != expected_version:
        raise RecipeConflictError(
            RECIPE_STALE_MESSAGE,
            code=RECIPE_STALE_CODE,
            recovery_hint=RECIPE_STALE_RECOVERY_HINT,
            recipe_id=recipe.id,
            expected_row_version=expected_version,
            current_row_version=current_version,
        )


def bump_recipe_collection(recipe: Recipe, *, user_id: str | None = None) -> None:
    """Advance the parent Recipe collection token for child/media mutations."""
    if getattr(recipe, "row_version", None) is None:
        raise ValueError("recipe missing row_version")
    recipe.row_version += 1
    if user_id is not None:
        recipe.updated_by = user_id


def recipe_conflict_detail(error: RecipeConflictError) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "code": error.code,
        "message": error.message,
        "recovery_hint": error.recovery_hint,
    }
    if error.recipe_id is not None:
        detail["recipe_id"] = error.recipe_id
    if error.expected_row_version is not None:
        detail["expected_row_version"] = error.expected_row_version
    if error.current_row_version is not None:
        detail["current_row_version"] = error.current_row_version
    return detail
