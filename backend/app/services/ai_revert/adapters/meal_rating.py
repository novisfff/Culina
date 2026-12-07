from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from app.core.enums import ActivityAction, RecipeCookLogStatus
from app.models.domain import RecipeCookLog
from app.services.activity import log_activity
from app.services.ai_revert.errors import AIRevertAdapterVersionUnsupported, AIRevertTargetChanged
from app.services.ai_revert.types import AIRevertContext, AIRevertResult
from app.services.meal_log_versions import (
    MealLogConflictError,
    bump_meal_log_collection,
    lock_meal_log_write_targets,
)
from app.services.meal_log_writes import meal_entries_affect_recipes


def _rating(value: object) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise AIRevertAdapterVersionUnsupported()
    try:
        return Decimal(str(value))
    except Exception as exc:
        raise AIRevertAdapterVersionUnsupported() from exc


class MealRatingRevertAdapter:
    key = "meal_log.rating.v1"
    schema_version = 1

    def revert(self, context: AIRevertContext) -> AIRevertResult:
        payload = context.operation.revert_context_json
        required_keys = {
            "schema_version",
            "meal_log_id",
            "after_meal_log_row_version",
            "entries",
        }
        optional_keys = {"cleared_cook_logs"}
        if (
            not isinstance(payload, dict)
            or not required_keys.issubset(payload)
            or not set(payload).issubset(required_keys | optional_keys)
            or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != self.schema_version
            or not isinstance(payload.get("meal_log_id"), str)
            or type(payload.get("after_meal_log_row_version")) is not int
            or not isinstance(payload.get("entries"), list)
        ):
            raise AIRevertAdapterVersionUnsupported()
        entry_records: list[tuple[str, Decimal | None, Decimal | None]] = []
        for item in payload["entries"]:
            if not isinstance(item, dict) or set(item) != {
                "meal_log_food_id",
                "before_rating",
                "after_rating",
            } or not isinstance(item.get("meal_log_food_id"), str):
                raise AIRevertAdapterVersionUnsupported()
            entry_records.append(
                (
                    item["meal_log_food_id"],
                    _rating(item["before_rating"]),
                    _rating(item["after_rating"]),
                )
            )
        if [item[0] for item in entry_records] != sorted({item[0] for item in entry_records}):
            raise AIRevertAdapterVersionUnsupported()

        cook_log_records: list[tuple[str, int]] = []
        if "cleared_cook_logs" in payload:
            raw_cook_logs = payload["cleared_cook_logs"]
            if not isinstance(raw_cook_logs, list) or not raw_cook_logs:
                raise AIRevertAdapterVersionUnsupported()
            for item in raw_cook_logs:
                if (
                    not isinstance(item, dict)
                    or set(item) != {"cook_log_id", "before_rating"}
                    or not isinstance(item.get("cook_log_id"), str)
                    or not item["cook_log_id"].strip()
                    or type(item.get("before_rating")) is not int
                    or not (1 <= item["before_rating"] <= 5)
                ):
                    raise AIRevertAdapterVersionUnsupported()
                cook_log_records.append((item["cook_log_id"], item["before_rating"]))
            if [item[0] for item in cook_log_records] != sorted({item[0] for item in cook_log_records}):
                raise AIRevertAdapterVersionUnsupported()
        if not entry_records and not cook_log_records:
            raise AIRevertAdapterVersionUnsupported()

        try:
            locked = lock_meal_log_write_targets(
                context.db,
                family_id=context.family_id,
                meal_log_id=payload["meal_log_id"],
            )
        except MealLogConflictError as exc:
            raise AIRevertTargetChanged() from exc
        meal_log = locked.meal_log
        entries = {entry.id: entry for entry in meal_log.food_entries}
        # Field-level concurrency check:
        # - For normal entry-only rating changes (`not cook_log_records`),
        #   unrelated MealLog edits (notes, other dishes' ratings) do not block
        #   reverting target dish ratings as long as every target entry still
        #   exists and matches `after_rating`.
        # - Whenever `cook_log_records` is non-empty (whether entries is empty
        #   or mixed with another dish's entry), keep the strict
        #   `after_meal_log_row_version` guard so deleting or re-rating a dish
        #   whose entry was not in `entry_records` can never resurrect a ghost
        #   RecipeCookLog.rating.
        if cook_log_records and int(meal_log.row_version) != payload["after_meal_log_row_version"]:
            raise AIRevertTargetChanged()
        for entry_id, _before, after in entry_records:
            entry = entries.get(entry_id)
            if entry is None or _rating(entry.rating) != after:
                raise AIRevertTargetChanged()

        locked_cook_logs: dict[str, RecipeCookLog] = {}
        if cook_log_records:
            # Lock order: Food -> MealLog -> RecipeCookLog (sorted by id).
            rows = list(
                context.db.scalars(
                    select(RecipeCookLog)
                    .where(
                        RecipeCookLog.family_id == context.family_id,
                        RecipeCookLog.id.in_([cook_log_id for cook_log_id, _ in cook_log_records]),
                    )
                    .order_by(RecipeCookLog.id.asc())
                    .with_for_update()
                )
            )
            locked_cook_logs = {row.id: row for row in rows}
            for cook_log_id, _before_cook_rating in cook_log_records:
                cook_log = locked_cook_logs.get(cook_log_id)
                if (
                    cook_log is None
                    or cook_log.meal_log_id != meal_log.id
                    or cook_log.status == RecipeCookLogStatus.REVERTED.value
                    or cook_log.rating is not None
                ):
                    raise AIRevertTargetChanged()

        for entry_id, before, _after in entry_records:
            entries[entry_id].rating = before
        for cook_log_id, before_cook_rating in cook_log_records:
            cook_log = locked_cook_logs[cook_log_id]
            cook_log.rating = before_cook_rating
            cook_log.updated_by = context.actor_user_id

        bump_meal_log_collection(meal_log, user_id=context.actor_user_id)
        log_activity(
            context.db,
            family_id=context.family_id,
            actor_id=context.actor_user_id,
            action=ActivityAction.UPDATE,
            entity_type="MealLog",
            entity_id=meal_log.id,
            summary="撤销餐食记录评分变更",
        )
        context.db.flush()
        affects_recipe = bool(cook_log_records) or meal_entries_affect_recipes(
            context.db,
            family_id=context.family_id,
            entries=[entries[entry_id] for entry_id, _, _ in entry_records],
            foods_by_id=locked.foods_by_id,
        )
        return AIRevertResult(
            result_json={"restored": True},
            entities=({"id": meal_log.id, "label": "餐食记录", "operation": "update"},),
            cache_scopes=(
                ("recipe", "meal_log", "ai_conversation")
                if affects_recipe
                else ("meal_log", "ai_conversation")
            ),
        )
