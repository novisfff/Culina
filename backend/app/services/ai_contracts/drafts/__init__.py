"""Single Source of Truth (SSOT) registry for all 9 Culina AI draft Pydantic v2 models.

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ValidationError

from app.services.ai_contracts.drafts.base import (
    MAX_STRICT_SCHEMA_DEPTH,
    OPENAI_STRICT_UNSUPPORTED_KEYWORDS,
    DraftContractModel,
    export_draft_json_schema,
    schema_object_nesting_depth,
    strip_strict_mode_nulls,
    to_strict_json_schema,
    try_compile_strict_json_schema,
)
from app.services.ai_contracts.drafts.family_memories import FamilyMemoryDraftModel
from app.services.ai_contracts.drafts.inventory import (
    InventoryIntakeDraftModel,
    InventoryIntakeIgnoredItemDraftModel,
    InventoryIntakeInputDraftModel,
    InventoryIntakeItemDraftModel,
    InventoryIntakeItemInputDraftModel,
    InventoryIntakePackageConversionInputDraftModel,
    InventoryIntakeSourceReferenceDraftModel,
    InventoryOperationDraftModel,
    InventoryOperationInputDraftModel,
)
from app.services.ai_contracts.drafts.planning import (
    MealLogDraftModel,
    MealLogInputDraftModel,
    MealPlanDraftModel,
    MealPlanInputDraftModel,
    ShoppingListDraftModel,
    ShoppingListInputDraftModel,
)
from app.services.ai_contracts.drafts.profiles import (
    ExactTransitionResolutionDraftModel,
    FoodProfileDraftModel,
    FoodProfileInputDraftModel,
    IngredientProfileDraftModel,
    IngredientProfileInputDraftModel,
    PresenceTransitionResolutionDraftModel,
)
from app.services.ai_contracts.drafts.recipes import (
    RecipeBaseDraftModel,
    RecipeCookDraftModel,
    RecipeCookInputDraftModel,
    RecipeCreateDraftModel,
    RecipeInputDraftModel,
    RecipeToolDraftModel,
)

DRAFT_CONTRACT_REGISTRY: dict[str, type[BaseModel]] = {
    "shopping_list": ShoppingListDraftModel,
    "meal_plan": MealPlanDraftModel,
    "meal_log": MealLogDraftModel,
    "ingredient_profile": IngredientProfileDraftModel,
    "food_profile": FoodProfileDraftModel,
    "inventory_intake": InventoryIntakeDraftModel,
    "inventory_operation": InventoryOperationDraftModel,
    "recipe": RecipeToolDraftModel,
    "recipe_cook": RecipeCookDraftModel,
    "family_memory": FamilyMemoryDraftModel,
}

DRAFT_INPUT_CONTRACT_REGISTRY: dict[str, type[BaseModel]] = {
    "shopping_list": ShoppingListInputDraftModel,
    "meal_plan": MealPlanInputDraftModel,
    "meal_log": MealLogInputDraftModel,
    "ingredient_profile": IngredientProfileInputDraftModel,
    "food_profile": FoodProfileInputDraftModel,
    "inventory_intake": InventoryIntakeInputDraftModel,
    "inventory_operation": InventoryOperationInputDraftModel,
    "recipe": RecipeInputDraftModel,
    "recipe_cook": RecipeCookInputDraftModel,
    "family_memory": FamilyMemoryDraftModel,
}

# Explicit field allowlists shared between schema definitions and auto-execution policy checks.
AUTO_EXECUTE_ALLOWLIST_FIELDS: dict[str, frozenset[str]] = {
    "food_profile.set_favorite": frozenset(
        {"draftType", "schemaVersion", "action", "targetId", "expectedRowVersion", "before", "payload"}
    ),
    "shopping_list.create": frozenset({"draftType", "schemaVersion", "items", "operations", "sourceDraftId"}),
    "meal_plan.create": frozenset({"draftType", "schemaVersion", "items", "operations", "source"}),
    "meal_log.create": frozenset(
        {
            "draftType",
            "schemaVersion",
            "action",
            "date",
            "mealType",
            "participantUserIds",
            "mood",
            "mediaIds",
            "planItemId",
            "expectedPlanItemRowVersion",
            "foods",
            "notes",
            "payload",
        }
    ),
}


def _validate_with_registry(
    registry: dict[str, type[BaseModel]],
    draft_type: str,
    payload: Any,
) -> dict[str, Any]:
    model_cls = registry.get(draft_type)
    if model_cls is None:
        raise ValueError(f"未知的草稿类型：{draft_type}")
    if not isinstance(payload, dict):
        raise ValueError(f"{draft_type} 草稿必须是对象")
    # For recipe.v1 / recipe_operation.v1, allow partial defaults only via model validation
    # while still forbidding unknown top-level keys (`extra="forbid"`).
    try:
        validated = model_cls.model_validate(payload)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(part) for part in first.get("loc", ()))
        msg = str(first.get("msg") or "草稿结构校验失败")
        detail = f"{loc}: {msg}" if loc else msg
        raise ValueError(f"{draft_type} 草稿结构校验失败（{detail}）") from exc
    return validated.model_dump(mode="json", by_alias=True, exclude_unset=True)


def validate_draft_envelope(draft_type: str, payload: Any) -> dict[str, Any]:
    """Validate structural conformance of a persisted/normalized draft payload against its SSOT model."""
    return _validate_with_registry(DRAFT_CONTRACT_REGISTRY, draft_type, payload)


def validate_draft_input_envelope(draft_type: str, payload: Any) -> dict[str, Any]:
    """Validate structural conformance of a model-facing draft input (including deferred `$ref:` payloads)."""
    return _validate_with_registry(DRAFT_INPUT_CONTRACT_REGISTRY, draft_type, payload)


__all__ = [
    "AUTO_EXECUTE_ALLOWLIST_FIELDS",
    "DRAFT_CONTRACT_REGISTRY",
    "DRAFT_INPUT_CONTRACT_REGISTRY",
    "MAX_STRICT_SCHEMA_DEPTH",
    "OPENAI_STRICT_UNSUPPORTED_KEYWORDS",
    "DraftContractModel",
    "ExactTransitionResolutionDraftModel",
    "FamilyMemoryDraftModel",
    "FoodProfileDraftModel",
    "FoodProfileInputDraftModel",
    "IngredientProfileDraftModel",
    "IngredientProfileInputDraftModel",
    "InventoryIntakeDraftModel",
    "InventoryIntakeIgnoredItemDraftModel",
    "InventoryIntakeInputDraftModel",
    "InventoryIntakeItemDraftModel",
    "InventoryIntakeItemInputDraftModel",
    "InventoryIntakePackageConversionInputDraftModel",
    "InventoryIntakeSourceReferenceDraftModel",
    "InventoryOperationDraftModel",
    "InventoryOperationInputDraftModel",
    "MealLogDraftModel",
    "MealLogInputDraftModel",
    "MealPlanDraftModel",
    "MealPlanInputDraftModel",
    "PresenceTransitionResolutionDraftModel",
    "RecipeBaseDraftModel",
    "RecipeCookDraftModel",
    "RecipeCookInputDraftModel",
    "RecipeCreateDraftModel",
    "RecipeInputDraftModel",
    "RecipeToolDraftModel",
    "ShoppingListDraftModel",
    "ShoppingListInputDraftModel",
    "export_draft_json_schema",
    "schema_object_nesting_depth",
    "strip_strict_mode_nulls",
    "to_strict_json_schema",
    "try_compile_strict_json_schema",
    "validate_draft_envelope",
    "validate_draft_input_envelope",
]
