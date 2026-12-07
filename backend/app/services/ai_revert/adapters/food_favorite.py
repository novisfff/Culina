from __future__ import annotations

from app.models.domain import Food
from app.services.ai_revert.errors import AIRevertAdapterVersionUnsupported, AIRevertTargetChanged
from app.services.ai_revert.types import AIRevertContext, AIRevertResult
from app.services.food_writes import FoodNotFoundError, set_food_favorite
from app.services.inventory_versions import InventoryConflictError


class FoodFavoriteRevertAdapter:
    key = "food.favorite.v1"
    schema_version = 1

    def revert(self, context: AIRevertContext) -> AIRevertResult:
        payload = context.operation.revert_context_json
        expected_keys = {
            "schema_version",
            "food_id",
            "before_favorite",
            "after_favorite",
            "after_row_version",
        }
        if (
            not isinstance(payload, dict)
            or set(payload) != expected_keys
            or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != self.schema_version
            or not isinstance(payload.get("food_id"), str)
            or type(payload.get("before_favorite")) is not bool
            or type(payload.get("after_favorite")) is not bool
            or type(payload.get("after_row_version")) is not int
        ):
            raise AIRevertAdapterVersionUnsupported()

        def _check_revert_target(food: Food) -> None:
            # Field-level concurrency check: set_food_favorite already locks the
            # row and verifies existence & non-archived status. Unrelated edits
            # (e.g. cover photo or tag updates bumping row_version) must not
            # block reverting the favorite toggle as long as favorite still
            # equals `after_favorite`.
            if bool(food.favorite) is not payload["after_favorite"]:
                raise AIRevertTargetChanged()

        try:
            food, _ = set_food_favorite(
                context.db,
                family_id=context.family_id,
                user_id=context.actor_user_id,
                food_id=payload["food_id"],
                favorite=payload["before_favorite"],
                before_update_check=_check_revert_target,
                activity_summary=lambda food: f"撤销收藏状态变更 {food.name}",
            )
        except (FoodNotFoundError, InventoryConflictError) as exc:
            raise AIRevertTargetChanged() from exc
        return AIRevertResult(
            result_json={"restored": True},
            entities=({"id": food.id, "label": food.name, "operation": "update"},),
            cache_scopes=("food", "ai_conversation"),
        )
