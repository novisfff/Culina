from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.domain import MealLog, MealLogFood, RecipeCookLog
from app.services.ai_auto_execution.catalog import AUTO_EXECUTION_CATALOG
from app.services.ai_auto_execution.policies._common import (
    active_actor,
    allowed,
    decimal_value,
    denied,
    requirements_verified,
    resolution_source_matches_live_version,
)
from app.services.ai_auto_execution.policy_types import (
    ActionPolicyEvaluation,
    AutoExecutionPolicyContext,
    ConcurrencyStrategy,
    CriticalEvidenceRequirement,
)
from app.services.inventory_operation_locking import probe_committed_mysql_ids
from app.services.meal_log_references import MealLogReferenceError
from app.services.meal_log_versions import lock_meal_log_write_targets
from app.services.meal_log_writes import (
    canonicalize_meal_rating,
    probe_linked_rated_cook_log_recipe_ids,
    resolve_meal_entry_recipe_id,
)


class MealRatingPolicy:
    key = "meal_log.rate_food"
    version = "meal_log.rate_food.v1"
    draft_types = frozenset({"meal_log"})
    revert_adapter_key = "meal_log.rating.v1"

    def matches(self, *, draft_type: str, payload: dict[str, Any]) -> bool:
        return draft_type == "meal_log" and payload.get("action") == "rate_food"

    def concurrency_strategy(
        self,
        *,
        draft_type: str,
        payload: dict[str, Any],
    ) -> ConcurrencyStrategy:
        del draft_type, payload
        return "field_patch"

    def evidence_requirements(
        self,
        *,
        db: Session,
        family_id: str,
        actor_user_id: str,
        payload: dict[str, Any],
    ) -> tuple[CriticalEvidenceRequirement, ...]:
        del db, family_id, actor_user_id
        requirements = [
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement("targetId", payload.get("targetId"), "entity_id"),
        ]
        rating_payload = payload.get("payload")
        ratings = rating_payload.get("foodEntryRatings") if isinstance(rating_payload, dict) else None
        for index, item in enumerate(ratings if isinstance(ratings, list) else []):
            record = item if isinstance(item, dict) else {}
            requirements.extend((
                CriticalEvidenceRequirement(
                    f"payload.foodEntryRatings[{index}].id", record.get("id"), "entity_id"
                ),
                CriticalEvidenceRequirement(
                    f"payload.foodEntryRatings[{index}].rating", record.get("rating"), "rating"
                ),
            ))
        return tuple(requirements)

    def evaluate(self, context: AutoExecutionPolicyContext) -> ActionPolicyEvaluation:
        payload = context.payload
        if set(payload) != {
            "draftType", "schemaVersion", "action", "targetId", "expectedRowVersion", "before", "payload",
        }:
            return denied()
        rating_payload = payload.get("payload")
        ratings = rating_payload.get("foodEntryRatings") if isinstance(rating_payload, dict) else None
        limit = AUTO_EXECUTION_CATALOG[self.key].limits["items"]
        if (
            payload.get("draftType") != "meal_log"
            or payload.get("schemaVersion") != "meal_log_operation.v1"
            or payload.get("action") != "rate_food"
            or not isinstance(payload.get("before"), dict)
            or not isinstance(rating_payload, dict)
            or set(rating_payload) != {"foodEntryRatings"}
            or not isinstance(ratings, list)
            or not ratings
            or len(ratings) > limit
            or not active_actor(context.db, family_id=context.family_id, actor_user_id=context.actor_user_id)
        ):
            reason = (
                "batch_limit_exceeded"
                if isinstance(ratings, list) and len(ratings) > limit
                else "domain_constraint_failed"
            )
            return denied(reason)
        requested: dict[str, Decimal | None] = {}
        for item in ratings:
            if not isinstance(item, dict) or set(item) != {"id", "rating"}:
                return denied()
            entry_id = str(item.get("id") or "")
            if not entry_id or entry_id in requested:
                return denied()
            rating = item.get("rating")
            if rating is not None:
                normalized_rating = decimal_value(rating)
                if normalized_rating is None or normalized_rating < Decimal("0.5") or normalized_rating > Decimal("5"):
                    return denied()
                try:
                    rating = canonicalize_meal_rating(normalized_rating)
                except MealLogReferenceError:
                    return denied()
            requested[entry_id] = rating

        meal_log = context.db.scalar(
            select(MealLog)
            .where(MealLog.family_id == context.family_id, MealLog.id == str(payload.get("targetId") or ""))
            .options(selectinload(MealLog.food_entries).selectinload(MealLogFood.food))
        )
        if meal_log is None:
            return denied()
        if (
            meal_log.created_by != context.actor_user_id
            and context.actor_user_id not in set(meal_log.participant_user_ids or [])
        ):
            return denied()
        entries = {entry.id: entry for entry in meal_log.food_entries}
        if set(requested) - set(entries):
            return denied()
        requirements = self.evidence_requirements(
            db=context.db,
            family_id=context.family_id,
            actor_user_id=context.actor_user_id,
            payload=payload,
        )
        if not requirements_verified(context, requirements):
            return denied("intent_evidence_missing")
        if not resolution_source_matches_live_version(
            context,
            field="targetId",
            entity_id=meal_log.id,
            live_row_version=meal_log.row_version,
        ):
            return denied("resolution_source_untrusted")
        for index, item in enumerate(ratings):
            entry_id = str(item.get("id") or "")
            if not resolution_source_matches_live_version(
                context,
                field=f"payload.foodEntryRatings[{index}].id",
                entity_id=entry_id,
                live_row_version=meal_log.row_version,
            ):
                return denied("resolution_source_untrusted")
        clear_check_recipe_ids: dict[str, str] = {}
        for entry_id, rating in requested.items():
            if rating is None and canonicalize_meal_rating(entries[entry_id].rating) is None:
                recipe_id = resolve_meal_entry_recipe_id(
                    context.db,
                    family_id=context.family_id,
                    entry=entries[entry_id],
                )
                if recipe_id:
                    clear_check_recipe_ids[entry_id] = recipe_id
        rated_cook_log_recipe_ids: set[str] = set()
        if clear_check_recipe_ids:
            probed, rated_cook_log_recipe_ids = probe_linked_rated_cook_log_recipe_ids(
                context.db,
                family_id=context.family_id,
                meal_log_id=meal_log.id,
                recipe_ids=list(clear_check_recipe_ids.values()),
            )
            if not probed:
                return denied("no_change_target_lock_unavailable")
        satisfied = [
            canonicalize_meal_rating(entries[entry_id].rating) == rating
            and clear_check_recipe_ids.get(entry_id) not in rated_cook_log_recipe_ids
            for entry_id, rating in requested.items()
        ]
        if any(satisfied) and not all(satisfied):
            return denied()
        return allowed(all_targets_satisfied=all(satisfied))

    def lock_no_change_targets(self, context: AutoExecutionPolicyContext) -> bool:
        meal_log_id = str(context.payload.get("targetId") or "").strip()
        if not meal_log_id:
            return False
        locked = lock_meal_log_write_targets(
            context.db,
            family_id=context.family_id,
            meal_log_id=meal_log_id,
        )
        if locked.meal_log.id != meal_log_id:
            return False
        rating_payload = context.payload.get("payload")
        ratings = rating_payload.get("foodEntryRatings") if isinstance(rating_payload, dict) else None
        has_clear_target = isinstance(ratings, list) and any(
            isinstance(item, dict) and item.get("rating") is None
            for item in ratings
        )
        if not has_clear_target:
            return True
        # Preserve Food -> MealLog -> RecipeCookLog lock order without taking
        # empty-range gap locks when no cook logs exist for this meal.
        cook_id_stmt = select(RecipeCookLog.id).where(
            RecipeCookLog.family_id == context.family_id,
            RecipeCookLog.meal_log_id == meal_log_id,
            RecipeCookLog.status != "reverted",
        )
        probed, probed_cook_ids = probe_committed_mysql_ids(context.db, cook_id_stmt)
        if not probed:
            return False
        bind = context.db.get_bind()
        engine = getattr(bind, "engine", bind)
        dialect = getattr(engine, "dialect", None)
        if getattr(dialect, "name", None) == "mysql":
            candidate_cook_ids = sorted(set(probed_cook_ids))
        else:
            candidate_cook_ids = sorted(
                {str(cook_id) for cook_id in context.db.scalars(cook_id_stmt) if cook_id}
            )
        if candidate_cook_ids:
            list(
                context.db.scalars(
                    select(RecipeCookLog)
                    .where(
                        RecipeCookLog.family_id == context.family_id,
                        RecipeCookLog.id.in_(candidate_cook_ids),
                    )
                    .order_by(RecipeCookLog.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
        return True
