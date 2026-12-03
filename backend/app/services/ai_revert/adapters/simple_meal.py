from __future__ import annotations

from sqlalchemy import select

from app.models.domain import Food, MealLogRecordOperation
from app.services.ai_revert.errors import (
    AIRevertAdapterVersionUnsupported,
    AIRevertDependencyExists,
    AIRevertTargetChanged,
    ai_revert_error,
)
from app.services.ai_revert.types import AIRevertContext, AIRevertResult
from app.services.meal_log_record_history import (
    RECORD_OPERATION_DEPENDENCY_EXISTS_CODE,
    RECORD_OPERATION_EXPIRED_CODE,
    RECORD_OPERATION_TARGET_CHANGED_CODE,
    MealRecordHistoryError,
    MealRecordHistoryNotFoundError,
    MealRecordHistoryPermissionError,
    revert_record_operation,
)


class SimpleMealRevertAdapter:
    key = "meal_log.simple_create.v1"
    schema_version = 1

    def revert(self, context: AIRevertContext) -> AIRevertResult:
        payload = context.operation.revert_context_json
        if (
            not isinstance(payload, dict)
            or set(payload) != {"schema_version", "meal_log_record_operation_id"}
            or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != self.schema_version
            or not isinstance(payload.get("meal_log_record_operation_id"), str)
            or not payload["meal_log_record_operation_id"].strip()
            or not isinstance(context.operation.business_entity_ids, list)
            or len(context.operation.business_entity_ids) != 1
            or not isinstance(context.operation.business_entity_ids[0], str)
            or not context.operation.business_entity_ids[0].strip()
        ):
            raise AIRevertAdapterVersionUnsupported()
        try:
            response = revert_record_operation(
                context.db,
                family_id=context.family_id,
                actor_user_id=context.actor_user_id,
                user_role=context.actor_role,
                operation_id=payload["meal_log_record_operation_id"],
                now=context.now,
                require_pristine_target=True,
            )
        except MealRecordHistoryPermissionError as exc:
            raise ai_revert_error("revert_forbidden") from exc
        except MealRecordHistoryNotFoundError as exc:
            raise AIRevertTargetChanged() from exc
        except MealRecordHistoryError as exc:
            if exc.code in {RECORD_OPERATION_EXPIRED_CODE, "operation_expired"}:
                raise ai_revert_error("revert_expired") from exc
            if exc.code == RECORD_OPERATION_DEPENDENCY_EXISTS_CODE:
                raise AIRevertDependencyExists() from exc
            if exc.code == RECORD_OPERATION_TARGET_CHANGED_CODE:
                raise AIRevertTargetChanged() from exc
            raise AIRevertTargetChanged() from exc

        # Read metadata from the MealLogRecordOperation already locked and refreshed
        # by revert_record_operation (FOR UPDATE + populate_existing=True) so we
        # never pre-populate a stale identity-map entry before locking.
        op_locked = context.db.get(MealLogRecordOperation, payload["meal_log_record_operation_id"])
        rated_food_ids: set[str] = set()
        if op_locked is not None and op_locked.family_id == context.family_id:
            created_entry_ids = set(op_locked.created_entry_ids_json or [])
            result_meal = (op_locked.result_json or {}).get("meal_log")
            if isinstance(result_meal, dict):
                for entry in result_meal.get("food_entries") or []:
                    if not isinstance(entry, dict) or entry.get("rating") is None:
                        continue
                    if created_entry_ids and entry.get("id") not in created_entry_ids:
                        continue
                    food_id = str(entry.get("food_id") or "").strip()
                    if food_id:
                        rated_food_ids.add(food_id)
        affects_recipe = (
            bool(rated_food_ids)
            and context.db.scalar(
                select(Food.id).where(
                    Food.family_id == context.family_id,
                    Food.id.in_(sorted(rated_food_ids)),
                    Food.recipe_id.is_not(None),
                )
            )
            is not None
        )

        meal_log = response.meal_log.model_dump(mode="json") if response.meal_log is not None else None
        operation_kind = "update" if meal_log is not None else "delete"
        meal_log_id = (
            response.meal_log.id
            if response.meal_log is not None
            else str(context.operation.business_entity_ids[0])
        )
        return AIRevertResult(
            result_json=response.model_dump(mode="json"),
            entities=({"id": meal_log_id, "label": "餐食记录", "operation": operation_kind},),
            cache_scopes=(
                ("recipe", "meal_log", "ai_conversation")
                if affects_recipe
                else ("meal_log", "ai_conversation")
            ),
        )
