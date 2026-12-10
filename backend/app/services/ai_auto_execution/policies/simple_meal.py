from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import MembershipStatus
from app.models.domain import Food, FoodPlanItem, Membership
from app.services.ai_auto_execution.catalog import AUTO_EXECUTION_CATALOG
from app.services.ai_auto_execution.policies._common import (
    active_actor,
    allowed,
    decimal_value,
    denied,
    enum_value,
    requirements_verified,
)
from app.services.ai_auto_execution.policy_types import (
    ActionPolicyEvaluation,
    AutoExecutionPolicyContext,
    ConcurrencyStrategy,
    CriticalEvidenceRequirement,
)
from app.services.ai_contracts.drafts.planning import (
    MEAL_LOG_CREATE_ALLOWED_PAYLOAD_FIELDS,
    MEAL_LOG_CREATE_ENVELOPE_FIELDS,
    MEAL_LOG_CREATE_PAYLOAD_FIELDS,
    MEAL_LOG_FOOD_ALLOWED_FIELDS,
    MEAL_LOG_FOOD_REQUIRED_FIELDS,
    MEAL_TYPE_VALUES,
)


_MAX_PARTICIPANTS = 20


def _validated_participant_ids(raw: object) -> list[str] | None:
    if not isinstance(raw, list) or not raw or len(raw) > _MAX_PARTICIPANTS:
        return None
    participant_ids: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            return None
        uid = item.strip()
        if not uid or uid in seen:
            return None
        seen.add(uid)
        participant_ids.append(uid)
    return participant_ids


class SimpleMealPolicy:
    key = "meal_log.simple_create"
    version = "meal_log.simple_create.v1"
    draft_types = frozenset({"meal_log"})
    revert_adapter_key = "meal_log.simple_create.v1"

    def matches(self, *, draft_type: str, payload: dict[str, Any]) -> bool:
        return (
            draft_type == "meal_log"
            and payload.get("schemaVersion") == "meal_log_operation.v1"
            and payload.get("action") == "create"
            and isinstance(payload.get("payload"), dict)
        )

    def concurrency_strategy(
        self,
        *,
        draft_type: str,
        payload: dict[str, Any],
    ) -> ConcurrencyStrategy:
        del draft_type, payload
        return "insert"

    def evidence_requirements(
        self,
        *,
        db: Session,
        family_id: str,
        actor_user_id: str,
        payload: dict[str, Any],
    ) -> tuple[CriticalEvidenceRequirement, ...]:
        del db, family_id
        inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        requirements = [
            CriticalEvidenceRequirement("action", self.key, "explicit_action"),
            CriticalEvidenceRequirement("payload.date", inner.get("date"), "date"),
            CriticalEvidenceRequirement("payload.mealType", inner.get("mealType"), "meal_type"),
        ]
        foods = inner.get("foods")
        for index, item in enumerate(foods if isinstance(foods, list) else []):
            record = item if isinstance(item, dict) else {}
            requirements.extend((
                CriticalEvidenceRequirement(f"payload.foods[{index}].foodId", record.get("foodId"), "entity_id"),
                CriticalEvidenceRequirement(f"payload.foods[{index}].servings", record.get("servings"), "servings"),
            ))
        participant_ids = _validated_participant_ids(inner.get("participantUserIds"))
        if participant_ids is not None and participant_ids != [actor_user_id]:
            for index, uid in enumerate(participant_ids):
                if uid != actor_user_id:
                    requirements.append(
                        CriticalEvidenceRequirement(f"payload.participantUserIds[{index}]", uid, "entity_id")
                    )
        plan_item_id = inner.get("planItemId")
        if isinstance(plan_item_id, str) and plan_item_id.strip():
            requirements.append(
                CriticalEvidenceRequirement("payload.planItemId", plan_item_id.strip(), "entity_id")
            )
        return tuple(requirements)

    def evaluate(self, context: AutoExecutionPolicyContext) -> ActionPolicyEvaluation:
        envelope = context.payload
        inner = envelope.get("payload")
        if (
            set(envelope) != MEAL_LOG_CREATE_ENVELOPE_FIELDS
            or envelope.get("draftType") != "meal_log"
            or envelope.get("schemaVersion") != "meal_log_operation.v1"
            or envelope.get("action") != "create"
            or not isinstance(inner, dict)
            or not MEAL_LOG_CREATE_PAYLOAD_FIELDS.issubset(inner)
            or not set(inner).issubset(MEAL_LOG_CREATE_ALLOWED_PAYLOAD_FIELDS)
            or ("syncToPlan" in inner and not isinstance(inner.get("syncToPlan"), bool))
        ):
            return denied("domain_constraint_failed")
        foods = inner.get("foods")
        limit = AUTO_EXECUTION_CATALOG[self.key].limits["foods"]
        participant_ids = _validated_participant_ids(inner.get("participantUserIds"))
        raw_plan_item_id = inner.get("planItemId")
        raw_plan_version = inner.get("expectedPlanItemRowVersion")
        if raw_plan_item_id is None:
            plan_fields_valid = raw_plan_version is None
            plan_item_id: str | None = None
        else:
            plan_item_id = (
                raw_plan_item_id.strip()
                if isinstance(raw_plan_item_id, str)
                else ""
            )
            plan_fields_valid = (
                bool(plan_item_id)
                and raw_plan_item_id == plan_item_id
                and type(raw_plan_version) is int
                and raw_plan_version >= 1
                and inner.get("syncToPlan") is not True
            )
        if (
            not isinstance(foods, list)
            or not foods
            or len(foods) > limit
            or participant_ids is None
            or inner.get("mediaIds") != []
            or not plan_fields_valid
            or inner.get("mealType") not in MEAL_TYPE_VALUES
            or not active_actor(context.db, family_id=context.family_id, actor_user_id=context.actor_user_id)
        ):
            reason = (
                "batch_limit_exceeded"
                if isinstance(foods, list) and len(foods) > limit
                else "domain_constraint_failed"
            )
            return denied(reason)
        active_member_ids = set(
            context.db.scalars(
                select(Membership.user_id).where(
                    Membership.family_id == context.family_id,
                    Membership.user_id.in_(participant_ids),
                    Membership.status == MembershipStatus.ACTIVE,
                )
            )
        )
        if active_member_ids != set(participant_ids):
            return denied()
        try:
            meal_date = date.fromisoformat(str(inner.get("date")))
        except (TypeError, ValueError):
            return denied()
        food_ids: list[str] = []
        records: list[dict[str, Any]] = []
        for item in foods:
            if (
                not isinstance(item, dict)
                or not MEAL_LOG_FOOD_REQUIRED_FIELDS.issubset(item)
                or set(item) - MEAL_LOG_FOOD_ALLOWED_FIELDS
                or item.get("deductStock") is not False
            ):
                return denied()
            servings = decimal_value(item.get("servings"))
            rating = item.get("rating")
            normalized_rating = decimal_value(rating) if rating is not None else None
            if servings is None or servings <= 0:
                return denied()
            if rating is not None and (
                normalized_rating is None or normalized_rating < Decimal("0.5") or normalized_rating > Decimal("5")
            ):
                return denied()
            food_id = str(item.get("foodId") or "")
            if not food_id or food_id in food_ids:
                return denied()
            food_ids.append(food_id)
            records.append(item)
        foods_by_id = {
            food.id: food
            for food in context.db.scalars(
                select(Food).where(
                    Food.family_id == context.family_id,
                    Food.id.in_(food_ids),
                    Food.archived_at.is_(None),
                )
            )
        }
        if len(foods_by_id) != len(food_ids):
            return denied()
        for record in records:
            food = foods_by_id[str(record["foodId"])]
            if record.get("name") != food.name or record.get("foodType") != enum_value(food.type):
                return denied()
        if plan_item_id is not None:
            plan_item = context.db.scalar(
                select(FoodPlanItem).where(
                    FoodPlanItem.family_id == context.family_id,
                    FoodPlanItem.id == plan_item_id,
                )
            )
            if (
                plan_item is None
                or plan_item.status != "planned"
                or plan_item.meal_log_id is not None
                or plan_item.plan_date != meal_date
                or enum_value(plan_item.meal_type) != inner.get("mealType")
                or plan_item.food_id not in foods_by_id
                or int(plan_item.row_version) != raw_plan_version
            ):
                return denied()
        requirements = self.evidence_requirements(
            db=context.db,
            family_id=context.family_id,
            actor_user_id=context.actor_user_id,
            payload=envelope,
        )
        if not requirements_verified(context, requirements):
            return denied("intent_evidence_missing")
        return allowed()

    def lock_no_change_targets(self, context: AutoExecutionPolicyContext) -> bool:
        del context
        return False
