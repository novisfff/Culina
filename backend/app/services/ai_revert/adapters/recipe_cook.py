from __future__ import annotations

from sqlalchemy.orm.exc import StaleDataError

from app.models.domain import RecipeCookLog
from app.services.ai_auto_execution.policy_types import AICacheScope
from app.services.ai_revert.errors import (
    AIRevertAdapterVersionUnsupported,
    AIRevertDependencyExists,
    AIRevertError,
    AIRevertTargetChanged,
    ai_revert_error,
)
from app.services.ai_revert.types import AIRevertContext, AIRevertResult
from app.services.meal_log_versions import MealLogConflictError
from app.services.recipe_cook_revert import (
    RECIPE_COOK_EXPIRED_CODE,
    RECIPE_COOK_INVENTORY_CHANGED_CODE,
    RECIPE_COOK_NOT_REVERTIBLE_CODE,
    RECIPE_COOK_PLAN_CHANGED_CODE,
    RECIPE_COOK_RETRYABLE_CONFLICT_CODE,
    RECIPE_COOK_TARGET_CHANGED_CODE,
    RecipeCookRevertError,
    RecipeCookRevertNotFoundError,
    RecipeCookRevertPermissionError,
    revert_recipe_cook_log,
)


class RecipeCookRevertAdapter:
    key = "recipe_cook.v1"
    schema_version = 1

    def revert(self, context: AIRevertContext) -> AIRevertResult:
        payload = context.operation.revert_context_json
        if (
            not isinstance(payload, dict)
            or set(payload) != {"schema_version", "recipe_cook_log_id"}
            or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != self.schema_version
            or not isinstance(payload.get("recipe_cook_log_id"), str)
            or not payload["recipe_cook_log_id"].strip()
        ):
            raise AIRevertAdapterVersionUnsupported()

        cook_log_id = payload["recipe_cook_log_id"].strip()
        try:
            response = revert_recipe_cook_log(
                context.db,
                family_id=context.family_id,
                actor_user_id=context.actor_user_id,
                user_role=context.actor_role,
                cook_log_id=cook_log_id,
                now=context.now,
            )
        except RecipeCookRevertPermissionError as exc:
            raise ai_revert_error("revert_forbidden") from exc
        except RecipeCookRevertNotFoundError as exc:
            raise AIRevertTargetChanged(
                exc.message,
                domain_code=RECIPE_COOK_TARGET_CHANGED_CODE,
            ) from exc
        except RecipeCookRevertError as exc:
            if exc.code == RECIPE_COOK_EXPIRED_CODE:
                raise ai_revert_error("revert_expired") from exc
            if exc.code == RECIPE_COOK_NOT_REVERTIBLE_CODE:
                # Missing metadata/snapshots indicate an unsupported legacy shape,
                # whereas deleted inventory targets from revert_inventory_operation
                # map to revert_target_changed (matching InventoryOperationRefAdapter).
                if "元数据" in exc.message or "快照" in exc.message:
                    raise AIRevertAdapterVersionUnsupported(
                        exc.message,
                        domain_code=RECIPE_COOK_NOT_REVERTIBLE_CODE,
                    ) from exc
                raise AIRevertTargetChanged(
                    exc.message,
                    domain_code=RECIPE_COOK_NOT_REVERTIBLE_CODE,
                ) from exc
            if exc.code == RECIPE_COOK_RETRYABLE_CONFLICT_CODE:
                raise AIRevertError(
                    "revert_lock_conflict",
                    exc.message,
                    status_code=409,
                    permanent_block=False,
                ) from exc
            if exc.code in {RECIPE_COOK_INVENTORY_CHANGED_CODE, RECIPE_COOK_PLAN_CHANGED_CODE}:
                raise AIRevertDependencyExists(
                    exc.message,
                    domain_code=exc.code,
                ) from exc
            if exc.code == RECIPE_COOK_TARGET_CHANGED_CODE:
                raise AIRevertTargetChanged(
                    exc.message,
                    domain_code=RECIPE_COOK_TARGET_CHANGED_CODE,
                ) from exc
            raise AIRevertTargetChanged(
                exc.message,
                domain_code=RECIPE_COOK_TARGET_CHANGED_CODE,
            ) from exc
        except MealLogConflictError as exc:
            raise AIRevertTargetChanged(
                exc.message,
                domain_code=RECIPE_COOK_TARGET_CHANGED_CODE,
            ) from exc
        except StaleDataError as exc:
            raise AIRevertError(
                "revert_lock_conflict",
                "数据刚发生变化，请刷新后重试",
                status_code=409,
                permanent_block=False,
            ) from exc

        scopes: list[AICacheScope] = ["recipe", "meal_log"]
        if response.restored_food_plan_item_id:
            scopes.append("meal_plan")
        if response.reverted_inventory_operation_id:
            scopes.append("inventory")
        # Read metadata from the RecipeCookLog already locked and refreshed by
        # revert_recipe_cook_log so we never warm a stale identity-map row early.
        cook_log = context.db.get(RecipeCookLog, cook_log_id)
        if (
            cook_log is not None
            and cook_log.family_id == context.family_id
            and (cook_log.created_food_id or cook_log.rating is not None)
        ):
            scopes.append("food")
        scopes.append("ai_conversation")

        return AIRevertResult(
            result_json=response.model_dump(mode="json"),
            entities=(
                {
                    "id": cook_log_id,
                    "label": "做菜记录",
                    "entityType": "recipe_cook",
                    "operation": "cook",
                },
            ),
            cache_scopes=tuple(scopes),
        )
