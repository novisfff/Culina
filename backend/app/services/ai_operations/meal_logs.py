from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.exc import StaleDataError

from app.services.ai_contracts.drafts.planning import (
    MEAL_LOG_CREATE_ALLOWED_PAYLOAD_FIELDS,
    MEAL_LOG_CREATE_ENVELOPE_FIELDS,
    MEAL_LOG_CREATE_PAYLOAD_FIELDS,
    MEAL_LOG_FOOD_ALLOWED_FIELDS,
    MEAL_LOG_FOOD_REQUIRED_FIELDS,
)
from app.services.ai_contracts.errors import AIConflictError
from app.core.enums import ActivityAction, MealType, MembershipStatus
from app.core.utils import utcnow
from app.models.domain import Food, FoodPlanItem, MealLog, MealLogFood, Membership
from app.repos.media import build_media_map, get_meal_log_food_media_map, get_media_assets_for_entities
from app.schemas.meal_logs import CreateMealLogRequest, MealLogFoodRatingIn, UpdateMealCompositionRequest
from app.schemas.meal_recording import RecordMealRequest
from app.services.activity import log_activity
from app.services.ai_auto_execution.catalog import AUTO_EXECUTION_CATALOG
from app.services.ai_auto_execution.policy_types import AICacheScope, ConcurrencyStrategy, DraftExecutionReceipt
from app.services.ai_contracts.occ import (
    assert_row_version_matches,
    extract_supplied_row_version,
    parse_expected_row_version,
)
from app.services.clock import today_for_family
from app.services.food_inventory import food_canonical_unit, lock_food_inventory_batches
from app.services.ingredient_units import UnitConversionError, normalize_unit_label, resolve_ratio_to_default
from app.services.food_plan_locking import FoodPlanConflict, lock_plan_item_after_food
from app.services.food_plan_writes import mark_plan_items_cooked, sync_meal_log_to_food_plan
from app.services.inventory_operation_locking import LockedInventoryTargets
from app.services.inventory_operations import apply_inventory_quantity_operations
from app.services.meal_log_references import MealLogReferenceError, lock_and_validate_meal_log_references
from app.services.meal_log_composition import MealCompositionValidationError, update_meal_composition
from app.services.meal_log_versions import (
    MEAL_LOG_STALE_CODE,
    MEAL_LOG_STALE_MESSAGE,
    MEAL_LOG_STALE_RECOVERY_HINT,
    MealLogConflictError,
    bump_meal_log_collection,
    lock_meal_log_write_targets,
)
from app.services.meal_log_writes import (
    MEAL_LOG_ENTRY_NOT_FOUND_CODE,
    MealEntryRatingUpdate,
    MealEntryWrite,
    apply_meal_log_entry_ratings,
    canonicalize_meal_rating,
    create_meal_log_with_entries,
)
from app.services.meal_recording import MealRecordValidationError, record_meal
from app.services.media import bind_media_assets, replace_media_assets
from app.services.serializers import serialize_meal_log
from app.services.ai_operations.registry_types import DraftExecuteContext


_RATING_FIELDS = {
    "draftType",
    "schemaVersion",
    "action",
    "targetId",
    "expectedRowVersion",
    "before",
    "payload",
}


def _rating_revert_eligible(items: object) -> bool:
    if (
        not isinstance(items, list)
        or not items
        or len(items) > AUTO_EXECUTION_CATALOG["meal_log.rate_food"].limits["items"]
    ):
        return False
    entry_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"id", "rating"}:
            return False
        entry_id = str(item.get("id") or "")
        if not entry_id or entry_id in entry_ids:
            return False
        entry_ids.add(entry_id)
        rating = item.get("rating")
        if rating is None:
            continue
        if isinstance(rating, bool):
            return False
        try:
            normalized = Decimal(str(rating))
        except Exception:
            return False
        if not normalized.is_finite() or not Decimal("0.5") <= normalized <= Decimal("5"):
            return False
    return True


def _validated_simple_meal_participants(raw: object) -> list[str] | None:
    if not isinstance(raw, list) or not raw or len(raw) > 20:
        return None
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            return None
        uid = item.strip()
        if not uid or uid in seen:
            return None
        seen.add(uid)
        result.append(uid)
    return result


def _simple_meal_ledger_eligible(context: DraftExecuteContext) -> bool:
    envelope = context.payload
    inner = envelope.get("payload")
    if (
        context.committed_at is None
        or context.revertible_until is None
        or set(envelope) != MEAL_LOG_CREATE_ENVELOPE_FIELDS
        or envelope.get("draftType") != "meal_log"
        or envelope.get("schemaVersion") != "meal_log_operation.v1"
        or envelope.get("action") != "create"
        or not isinstance(inner, dict)
        or not MEAL_LOG_CREATE_PAYLOAD_FIELDS.issubset(inner)
        or not set(inner).issubset(MEAL_LOG_CREATE_ALLOWED_PAYLOAD_FIELDS)
        or ("syncToPlan" in inner and not isinstance(inner.get("syncToPlan"), bool))
    ):
        return False
    foods = inner.get("foods")
    participant_ids = _validated_simple_meal_participants(inner.get("participantUserIds"))
    raw_plan_item_id = inner.get("planItemId")
    raw_plan_version = inner.get("expectedPlanItemRowVersion")
    if raw_plan_item_id is None:
        plan_fields_valid = raw_plan_version is None
        plan_item_id: str | None = None
    else:
        plan_item_id = raw_plan_item_id.strip() if isinstance(raw_plan_item_id, str) else ""
        plan_fields_valid = (
            bool(plan_item_id)
            and raw_plan_item_id == plan_item_id
            and type(raw_plan_version) is int
            and raw_plan_version >= 1
            and inner.get("syncToPlan") is not True
        )
    if (
        participant_ids is None
        or inner.get("mediaIds") != []
        or not plan_fields_valid
        or not isinstance(foods, list)
        or not foods
        or len(foods) > AUTO_EXECUTION_CATALOG["meal_log.simple_create"].limits["foods"]
    ):
        return False
    try:
        meal_date = date.fromisoformat(str(inner.get("date")))
    except (TypeError, ValueError):
        return False
    active_participant_ids = set(
        context.db.scalars(
            select(Membership.user_id).where(
                Membership.family_id == context.family_id,
                Membership.user_id.in_(participant_ids),
                Membership.status == MembershipStatus.ACTIVE,
            )
        )
    )
    if active_participant_ids != set(participant_ids):
        return False
    food_ids: set[str] = set()
    records: list[dict[str, Any]] = []
    for item in foods:
        if (
            not isinstance(item, dict)
            or not MEAL_LOG_FOOD_REQUIRED_FIELDS.issubset(item)
            or set(item) - MEAL_LOG_FOOD_ALLOWED_FIELDS
            or item.get("deductStock") is not False
        ):
            return False
        food_id = str(item.get("foodId") or "").strip()
        if not food_id or food_id in food_ids:
            return False
        food_ids.add(food_id)
        records.append(item)
    foods_by_id = {
        food.id: food
        for food in context.db.scalars(
            select(Food).where(Food.family_id == context.family_id, Food.id.in_(sorted(food_ids)))
        )
    }
    if set(foods_by_id) != food_ids:
        return False
    references_match = all(
        record.get("name") == foods_by_id[str(record["foodId"])].name
        and record.get("foodType")
        == (
            foods_by_id[str(record["foodId"])].type.value
            if hasattr(foods_by_id[str(record["foodId"])].type, "value")
            else str(foods_by_id[str(record["foodId"])].type)
        )
        for record in records
    )
    if not references_match:
        return False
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
            or (
                plan_item.meal_type.value
                if hasattr(plan_item.meal_type, "value")
                else str(plan_item.meal_type)
            )
            != str(inner.get("mealType") or "")
            or plan_item.food_id not in food_ids
        ):
            return False
    try:
        _simple_meal_record_request(context)
    except ValidationError:
        return False
    return True


def _simple_meal_record_request(context: DraftExecuteContext) -> RecordMealRequest:
    inner = context.payload["payload"]
    participant_ids = _validated_simple_meal_participants(inner.get("participantUserIds"))
    request_data: dict[str, Any] = {
        "client_request_id": f"ai:{context.operation_idempotency_key}",
        "date": inner["date"],
        "meal_type": inner["mealType"],
        "target": {"kind": "new"},
        "entries": [
            {
                "food_id": item["foodId"],
                "servings": item["servings"],
                "note": item["note"],
                "rating": item["rating"],
            }
            for item in inner["foods"]
        ],
        "notes": inner["notes"],
        "mood": inner["mood"],
    }
    if participant_ids is not None and participant_ids != [context.user_id]:
        request_data["participant_user_ids"] = participant_ids
    plan_item_id = inner.get("planItemId")
    if isinstance(plan_item_id, str) and plan_item_id.strip():
        request_data["plan_item_completions"] = [
            {
                "food_plan_item_id": plan_item_id.strip(),
                "expected_food_plan_item_row_version": int(inner["expectedPlanItemRowVersion"]),
            }
        ]
    elif inner.get("syncToPlan") is True:
        request_data["sync_to_plan"] = True
    return RecordMealRequest.model_validate(request_data)


def _execute_simple_meal_ledger(context: DraftExecuteContext) -> DraftExecutionReceipt:
    assert context.committed_at is not None
    assert context.revertible_until is not None
    request = _simple_meal_record_request(context)
    try:
        response = record_meal(
            context.db,
            family_id=context.family_id,
            actor_user_id=context.user_id,
            request=request,
            now=context.committed_at,
            revertible_until=context.revertible_until,
            emit_highlight=False,
        )
    except FoodPlanConflict as exc:
        if exc.code == "food_plan_item_not_found":
            raise AIConflictError("关联计划项不存在或已被删除") from exc
        raise AIConflictError(str(exc.message or exc)) from exc
    except MealRecordValidationError as exc:
        if exc.code == "food_archived":
            raise AIConflictError(exc.message) from exc
        raise ValueError(exc.message) from exc
    rated_food_ids = sorted(
        {
            entry.food_id
            for entry in response.meal_log.food_entries
            if entry.rating is not None
        }
    )
    affects_recipe = (
        bool(rated_food_ids)
        and context.db.scalar(
            select(Food.id).where(
                Food.family_id == context.family_id,
                Food.id.in_(rated_food_ids),
                Food.recipe_id.is_not(None),
            )
        )
        is not None
    )
    completed_plan_item_ids = sorted(
        {str(item_id).strip() for item_id in (response.completed_plan_item_ids or []) if str(item_id).strip()}
    )
    created_plan_item_ids = sorted(
        {str(item_id).strip() for item_id in (response.created_plan_item_ids or []) if str(item_id).strip()}
    )
    scopes: list[AICacheScope] = ["meal_log"]
    if affects_recipe:
        scopes.append("recipe")
    if completed_plan_item_ids or created_plan_item_ids:
        scopes.append("meal_plan")
    scopes.append("ai_conversation")
    revert_context: dict[str, Any] = {
        "schema_version": 1,
        "meal_log_record_operation_id": response.operation.id,
    }
    if completed_plan_item_ids:
        revert_context["completed_plan_item_ids"] = completed_plan_item_ids
    if created_plan_item_ids:
        revert_context["created_plan_item_ids"] = created_plan_item_ids
    return DraftExecutionReceipt(
        business_entity=response.meal_log.model_dump(mode="json"),
        entity_ids=(response.meal_log.id,),
        cache_scopes=tuple(scopes),
        revert_adapter_key="meal_log.simple_create.v1",
        revert_context=revert_context,
    )


def _serialize_meal_log(db: Session, *, family_id: str, meal_log_id: str) -> dict[str, Any]:
    refreshed = db.scalar(
        select(MealLog)
        .where(MealLog.id == meal_log_id)
        .options(
            selectinload(MealLog.food_entries).selectinload(MealLogFood.food),
        )
    )
    assert refreshed is not None
    media_map = build_media_map(
        get_media_assets_for_entities(
            db,
            family_id=family_id,
            entity_type="meal_log",
            entity_ids=[refreshed.id],
        )
    )
    food_media_map = get_meal_log_food_media_map(db, family_id=family_id, meal_logs=[refreshed])
    return serialize_meal_log(refreshed, media_map, food_media_map=food_media_map)


def execute_meal_log_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    concurrency_strategy: ConcurrencyStrategy = "entity_version",
    revert_capture: dict[str, Any] | None = None,
    _execution_flags: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    action = str(payload.get("action") or "")
    if action == "update_composition":
        if (payload.get("payload") or {}).get("inventoryAdjustment") != "none":
            raise ValueError("餐食组成纠错不能调整历史库存")
        expected_row_version = parse_expected_row_version(
            extract_supplied_row_version(payload, "expectedRowVersion", "expected_row_version")
        )
        request = UpdateMealCompositionRequest.model_validate(
            {
                "expected_row_version": expected_row_version,
                "food_entries": [
                    {
                        "id": item.get("entryId"),
                        "food_id": item.get("foodId"),
                        "servings": item.get("servings"),
                        "note": item.get("note") or "",
                    }
                    for item in (payload.get("payload") or {}).get("foods") or []
                    if isinstance(item, dict)
                ],
            }
        )
        try:
            meal_log = update_meal_composition(
                db,
                family_id=family_id,
                actor_user_id=user_id,
                meal_log_id=str(payload.get("targetId") or ""),
                expected_row_version=request.expected_row_version,
                food_entries=request.food_entries,
            )
        except MealCompositionValidationError as exc:
            raise ValueError(exc.message) from exc
        except StaleDataError as exc:
            raise MealLogConflictError(
                code=MEAL_LOG_STALE_CODE,
                message=MEAL_LOG_STALE_MESSAGE,
                recovery_hint=MEAL_LOG_STALE_RECOVERY_HINT,
            ) from exc
        return _serialize_meal_log(db, family_id=family_id, meal_log_id=meal_log.id), [meal_log.id]
    if action in {"update_details", "rate_food"}:
        meal_log_id = str(payload.get("targetId") or "")
        if not meal_log_id:
            raise AIConflictError("餐食记录不存在或已被删除")
        relaxed_concurrency = action == "rate_food" and concurrency_strategy == "field_patch"
        expected_row_version = (
            None
            if relaxed_concurrency
            else parse_expected_row_version(
                extract_supplied_row_version(payload, "expectedRowVersion", "expected_row_version")
            )
        )
        try:
            # Task 2 order: discover entry Foods unlocked → sorted Food locks → MealLog lock → revalidate.
            locked = lock_meal_log_write_targets(
                db,
                family_id=family_id,
                meal_log_id=meal_log_id,
            )
        except MealLogConflictError as exc:
            if exc.code == "meal_log_not_found":
                raise AIConflictError("餐食记录不存在或已被删除") from exc
            raise AIConflictError(exc.message) from exc

        meal_log = locked.meal_log
        # Full-detail updates retain the entity OCC contract.  Rating-only
        # writes are explicit field patches: the lock/re-read above supplies
        # the latest row and unrelated meal-log edits must not block them.
        if expected_row_version is not None:
            assert_row_version_matches(
                actual=meal_log.row_version,
                expected=expected_row_version,
                label="餐食记录",
            )
        if action == "update_details":
            draft = payload.get("payload") or {}
            raw_participants = draft.get("participantUserIds")
            explicit_participants: list[str] = []
            if isinstance(raw_participants, list):
                for value in raw_participants:
                    cleaned = str(value or "").strip()
                    if not cleaned:
                        raise ValueError("参与成员 ID 不能为空")
                    explicit_participants.append(cleaned)
            notes = draft.get("notes")
            mood = draft.get("mood")
            media_ids = draft.get("mediaIds")
            try:
                if explicit_participants:
                    references = lock_and_validate_meal_log_references(
                        db,
                        family_id=family_id,
                        actor_user_id=user_id,
                        food_ids=[entry.food_id for entry in meal_log.food_entries],
                        participant_user_ids=explicit_participants,
                        prelocked_foods=locked.foods_by_id,
                        allow_archived=True,
                        preserved_participant_user_ids=meal_log.participant_user_ids,
                    )
                    meal_log.participant_user_ids = list(references.participant_user_ids)
                else:
                    # Non-participant updates preserve historical participants (including departed
                    # members) while still validating foods against the current family.
                    lock_and_validate_meal_log_references(
                        db,
                        family_id=family_id,
                        actor_user_id=user_id,
                        food_ids=[entry.food_id for entry in meal_log.food_entries],
                        participant_user_ids=[user_id],
                        prelocked_foods=locked.foods_by_id,
                        allow_archived=True,
                    )
            except MealLogReferenceError as exc:
                raise ValueError(exc.message) from exc
            meal_log.notes = notes or ""
            meal_log.mood = mood or ""
            replace_media_assets(
                db,
                family_id=family_id,
                media_ids=list(media_ids or []),
                entity_type="meal_log",
                entity_id=meal_log.id,
            )
            log_activity(
                db,
                family_id=family_id,
                actor_id=user_id,
                action=ActivityAction.UPDATE,
                entity_type="MealLog",
                entity_id=meal_log.id,
                summary="AI 补充餐食记录详情",
            )
        else:
            raw_ratings = (payload.get("payload") or {}).get("foodEntryRatings") or []
            ratings = [MealLogFoodRatingIn.model_validate(item) for item in raw_ratings]
            try:
                # Rating-only: lock foods with actor-only participants so historical
                # members who left the family do not block the rating update.
                lock_and_validate_meal_log_references(
                    db,
                    family_id=family_id,
                    actor_user_id=user_id,
                    food_ids=[entry.food_id for entry in meal_log.food_entries],
                    participant_user_ids=[user_id],
                    prelocked_foods=locked.foods_by_id,
                    allow_archived=True,
                )
            except MealLogReferenceError as exc:
                raise ValueError(exc.message) from exc
            try:
                rating_result = apply_meal_log_entry_ratings(
                    db,
                    meal_log=meal_log,
                    ratings=[
                        MealEntryRatingUpdate(entry_id=item.id, rating=item.rating)
                        for item in ratings
                    ],
                    actor_user_id=user_id,
                )
            except MealLogReferenceError as exc:
                if exc.code == MEAL_LOG_ENTRY_NOT_FOUND_CODE:
                    raise ValueError("评分草稿引用了不属于该餐食记录的食物项") from exc
                raise ValueError(exc.message) from exc
            changed_entries = rating_result.changed_entries
            cleared_cook_logs = rating_result.cleared_cook_logs
            if _execution_flags is not None:
                _execution_flags["affects_recipe"] = bool(rating_result.affected_recipe_ids)
                _execution_flags["affected_entry_count"] = len(rating_result.affected_entry_ids)
            log_activity(
                db,
                family_id=family_id,
                actor_id=user_id,
                action=ActivityAction.UPDATE,
                entity_type="MealLog",
                entity_id=meal_log.id,
                summary="AI 更新餐食记录评分",
            )
        bump_meal_log_collection(meal_log, user_id=user_id)
        try:
            db.flush()
        except StaleDataError as exc:
            raise AIConflictError("餐食记录已被其他修改更新，请刷新后重试") from exc
        if action == "rate_food" and revert_capture is not None and (changed_entries or cleared_cook_logs):
            capture_payload: dict[str, Any] = {
                "schema_version": 1,
                "meal_log_id": meal_log.id,
                "after_meal_log_row_version": int(meal_log.row_version),
                "entries": [
                    {
                        "meal_log_food_id": entry.id,
                        "before_rating": float(before_rating) if before_rating is not None else None,
                        "after_rating": float(entry.rating) if entry.rating is not None else None,
                    }
                    for entry, before_rating in sorted(changed_entries, key=lambda pair: pair[0].id)
                ],
            }
            if cleared_cook_logs:
                capture_payload["cleared_cook_logs"] = [
                    {
                        "cook_log_id": cook_log.id,
                        "before_rating": before_rating,
                    }
                    for cook_log, before_rating in sorted(cleared_cook_logs, key=lambda pair: pair[0].id)
                ]
            revert_capture.update(capture_payload)
        return _serialize_meal_log(db, family_id=family_id, meal_log_id=meal_log.id), [meal_log.id]

    if action != "create" or not isinstance(payload.get("payload"), dict):
        raise ValueError("餐食记录草稿仅支持 meal_log_operation.v1，请提供有效的 action 与 payload")
    effective_payload = payload["payload"]
    effective_foods = [item for item in effective_payload.get("foods") or [] if isinstance(item, dict)]
    food_ids = [str(item.get("foodId") or "").strip() for item in effective_foods]
    participant_user_ids = effective_payload.get("participantUserIds") or [user_id]
    try:
        references = lock_and_validate_meal_log_references(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            food_ids=food_ids,
            participant_user_ids=participant_user_ids,
        )
    except MealLogReferenceError as exc:
        if exc.code == "food_archived":
            raise AIConflictError(exc.message) from exc
        raise ValueError(exc.message) from exc

    deducting_ids = {
        str(item.get("foodId") or "")
        for item in effective_foods
        if item.get("deductStock") is True and str(item.get("foodId") or "")
    }
    if deducting_ids - set(references.foods_by_id):
        raise ValueError("餐食记录扣减项包含不存在或不属于当前家庭的食物")

    # Pre-lock InventoryItem batches under already-locked Foods strictly BEFORE MealLog / FoodPlanItem.
    prelocked_food_batches: dict[str, Any] = {}
    if deducting_ids:
        for batch in lock_food_inventory_batches(
            db,
            family_id=family_id,
            food_ids=sorted(deducting_ids),
        ):
            prelocked_food_batches[batch.id] = batch

    food_entries = []
    for item in effective_foods:
        food_id = str(item.get("foodId") or "").strip()
        food = references.foods_by_id.get(food_id)
        if food is None:
            raise ValueError("草稿包含不属于当前家庭的食物")
        food_entries.append((food, item))
    request = CreateMealLogRequest.model_validate(
        {
            "date": effective_payload["date"],
            "meal_type": effective_payload["mealType"],
            "food_entries": [
                {
                    "food_id": food.id,
                    "servings": item.get("servings") or 1,
                    "note": item.get("note") or "",
                    "rating": item.get("rating"),
                }
                for food, item in food_entries
            ],
            "participant_user_ids": list(references.participant_user_ids),
            "notes": effective_payload.get("notes") or "",
            "mood": effective_payload.get("mood") or "",
            "media_ids": effective_payload.get("mediaIds") or [],
        }
    )
    meal_type = request.meal_type if isinstance(request.meal_type, MealType) else MealType(request.meal_type)
    meal_log, created_entries = create_meal_log_with_entries(
        db,
        family_id=family_id,
        user_id=user_id,
        date=request.date,
        meal_type=meal_type,
        entries=[
            MealEntryWrite(
                food_id=entry_payload.food_id,
                servings=Decimal(str(entry_payload.servings)),
                note=entry_payload.note,
                rating=canonicalize_meal_rating(entry_payload.rating),
            )
            for entry_payload in request.food_entries
        ],
        participant_user_ids=list(references.participant_user_ids),
        notes=request.notes,
        mood=request.mood,
    )
    if _execution_flags is not None and any(
        entry.rating is not None
        and references.foods_by_id.get(entry.food_id) is not None
        and references.foods_by_id[entry.food_id].recipe_id is not None
        for entry in created_entries
    ):
        _execution_flags["affects_recipe"] = True
    deduction_ops: list[dict[str, Any]] = []
    family_today = today_for_family(family_id)
    for food, item in food_entries:
        if item.get("deductStock") is not True:
            continue
        live_default_unit = food_canonical_unit(food)
        requested_unit = normalize_unit_label(str(item.get("stockUnit") or ""))
        expected_default_unit = normalize_unit_label(str(item.get("stockDefaultUnit") or ""))
        raw_expected_ratio = item.get("stockConversionRatio")
        if expected_default_unit and expected_default_unit != live_default_unit:
            raise AIConflictError(
                f"{food.name}的库存主单位已变更（{expected_default_unit} → {live_default_unit}），请重新生成并确认扣减数量"
            )
        if raw_expected_ratio is not None and str(raw_expected_ratio).strip():
            try:
                live_ratio = (
                    Decimal("1")
                    if requested_unit == live_default_unit
                    else resolve_ratio_to_default(
                        live_default_unit,
                        food.unit_conversions or [],
                        requested_unit,
                    )
                )
            except UnitConversionError as exc:
                raise AIConflictError(
                    f"{food.name}的单位换算关系已变更，请重新生成并确认扣减数量"
                ) from exc
            if live_ratio != Decimal(str(raw_expected_ratio)):
                raise AIConflictError(
                    f"{food.name}的单位换算比例已变更，请重新生成并确认扣减数量"
                )
        deduction_ops.append(
            {
                "operation_type": "consume",
                "target_type": "food",
                "food_id": food.id,
                "quantity": Decimal(str(item["stockQuantity"])),
                "unit": str(item["stockUnit"]),
                "today": family_today,
                "note": f"AI 餐食记录 {meal_log.id}",
                "enforce_one_decimal": True,
            }
        )
    if deduction_ops:
        prelocked_targets = LockedInventoryTargets(
            ingredients={},
            foods=dict(references.foods_by_id),
            states_by_ingredient_id={},
            inventory_items=dict(prelocked_food_batches),
            shopping_items={},
        )
        apply_inventory_quantity_operations(
            db,
            family_id=family_id,
            actor_user_id=user_id,
            operations=deduction_ops,
            client_request_id=f"ai-meal-log:{meal_log.id}",
            now=utcnow(),
            lock_and_validate=lambda: prelocked_targets,
        )
    if request.media_ids:
        bind_media_assets(
            db,
            family_id=family_id,
            media_ids=list(request.media_ids),
            entity_type="meal_log",
            entity_id=meal_log.id,
        )
    plan_item_id = effective_payload.get("planItemId")
    raw_plan_version = extract_supplied_row_version(
        effective_payload,
        "expectedPlanItemRowVersion",
        "expected_plan_item_row_version",
    )
    if plan_item_id:
        # Match plan_item against any food included in this meal; create path
        # already validated all foods and locked them via meal-log references.
        if not food_entries:
            raise AIConflictError("关联计划项需要至少一个食物")
        expected_food_ids = [food.id for food, _ in food_entries]
        expected_plan_version = parse_expected_row_version(
            raw_plan_version,
            field_name="expectedPlanItemRowVersion",
        )
        try:
            plan_item = lock_plan_item_after_food(
                db,
                family_id=family_id,
                user_id=user_id,
                item_id=str(plan_item_id),
                expected_food_ids=expected_food_ids,
                expected_row_version=expected_plan_version,
                require_planned=True,
            )
        except FoodPlanConflict as exc:
            if exc.code == "food_plan_item_not_found":
                raise AIConflictError("关联计划项不存在或已被删除") from exc
            raise AIConflictError(str(exc.message or exc)) from exc
        mark_plan_items_cooked(
            db,
            family_id=family_id,
            user_id=user_id,
            plan_items=[plan_item],
            meal_log_id=meal_log.id,
            completed_at=utcnow(),
            log_plan_activity=True,
            activity_summary=lambda row: f"AI 完成菜单计划 {row.food.name if row.food else '食物'}",
            highlight_summary=None,
        )
    elif raw_plan_version is not None:
        raise ValueError("expectedPlanItemRowVersion 不能脱离 planItemId 使用")
    elif effective_payload.get("syncToPlan") is True:
        auto_completed_ids, created_plan_items = sync_meal_log_to_food_plan(
            db,
            family_id=family_id,
            user_id=user_id,
            meal_log_id=meal_log.id,
            plan_date=meal_log.date,
            meal_type=meal_log.meal_type,
            food_ids=[food.id for food, _ in food_entries],
            locked_foods=references.foods_by_id,
            completed_at=utcnow(),
            activity_summary_complete=lambda row: f"AI 完成菜单计划 {row.food.name if row.food else '食物'}",
            activity_summary_create=lambda row: f"AI 随餐食记录同步加入菜单计划 {row.food.name if row.food else '食物'}",
        )
        if _execution_flags is not None and (auto_completed_ids or created_plan_items):
            _execution_flags["synced_meal_plan"] = True
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.CREATE,
        entity_type="MealLog",
        entity_id=meal_log.id,
        summary="AI 创建餐食记录",
    )
    return _serialize_meal_log(db, family_id=family_id, meal_log_id=meal_log.id), [meal_log.id]


def execute_meal_log_draft_receipt(context: DraftExecuteContext) -> DraftExecutionReceipt:
    if _simple_meal_ledger_eligible(context):
        return _execute_simple_meal_ledger(context)
    revert_context: dict[str, Any] = {}
    execution_flags: dict[str, Any] = {}
    business_entity, entity_ids = execute_meal_log_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=context.payload,
        concurrency_strategy=context.concurrency_strategy,
        revert_capture=revert_context,
        _execution_flags=execution_flags,
    )
    payload = context.payload
    effective_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    scopes: list[AICacheScope] = ["meal_log"]
    if execution_flags.get("affects_recipe") or revert_context.get("cleared_cook_logs"):
        scopes.append("recipe")
    if any(
        isinstance(item, dict) and item.get("deductStock") is True
        for item in effective_payload.get("foods") or []
    ):
        scopes.append("food")
        scopes.append("inventory")
    if effective_payload.get("planItemId") or execution_flags.get("synced_meal_plan"):
        scopes.append("meal_plan")
    scopes.append("ai_conversation")
    rating_payload = payload.get("payload")
    rating_items = (
        rating_payload.get("foodEntryRatings")
        if isinstance(rating_payload, dict)
        else None
    )
    eligible = (
        set(payload) == _RATING_FIELDS
        and payload.get("draftType") == "meal_log"
        and payload.get("schemaVersion") == "meal_log_operation.v1"
        and payload.get("action") == "rate_food"
        and isinstance(payload.get("before"), dict)
        and isinstance(rating_payload, dict)
        and set(rating_payload) == {"foodEntryRatings"}
        and _rating_revert_eligible(rating_items)
        and bool(revert_context)
        and execution_flags.get("affected_entry_count") == len(rating_items)
    )
    return DraftExecutionReceipt(
        business_entity=business_entity,
        entity_ids=tuple(sorted(entity_ids)),
        cache_scopes=tuple(scopes),
        revert_adapter_key="meal_log.rating.v1" if eligible else None,
        revert_context=revert_context if eligible else None,
    )
