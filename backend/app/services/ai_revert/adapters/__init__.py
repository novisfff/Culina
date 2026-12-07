from __future__ import annotations

from app.services.ai_revert.adapters.family_memory import FamilyMemoryRevertAdapter
from app.services.ai_revert.adapters.food_favorite import FoodFavoriteRevertAdapter
from app.services.ai_revert.adapters.inventory_operation_ref import InventoryOperationRefAdapter
from app.services.ai_revert.adapters.meal_rating import MealRatingRevertAdapter
from app.services.ai_revert.adapters.recipe_cook import RecipeCookRevertAdapter
from app.services.ai_revert.adapters.shopping_safe_write import ShoppingSafeWriteRevertAdapter
from app.services.ai_revert.adapters.simple_plan import SimplePlanRevertAdapter
from app.services.ai_revert.adapters.simple_meal import SimpleMealRevertAdapter
from app.services.ai_revert.types import AIRevertAdapter


def low_risk_revert_adapters() -> tuple[AIRevertAdapter, ...]:
    return (
        FamilyMemoryRevertAdapter(),
        FoodFavoriteRevertAdapter(),
        InventoryOperationRefAdapter(),
        MealRatingRevertAdapter(),
        RecipeCookRevertAdapter(),
        ShoppingSafeWriteRevertAdapter(),
        SimplePlanRevertAdapter(),
        SimpleMealRevertAdapter(),
    )


__all__ = [
    "FamilyMemoryRevertAdapter",
    "FoodFavoriteRevertAdapter",
    "InventoryOperationRefAdapter",
    "MealRatingRevertAdapter",
    "RecipeCookRevertAdapter",
    "ShoppingSafeWriteRevertAdapter",
    "SimplePlanRevertAdapter",
    "SimpleMealRevertAdapter",
    "low_risk_revert_adapters",
]
