from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.enums import (
    ActivityAction,
    ActivityHighlightKind,
    FoodType,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryOperationType,
    MealType,
    RecipeCookLogStatus,
)
from app.core.utils import create_id, utcnow
from app.models.domain import (
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    InventoryOperation,
    MealLog,
    MealLogFood,
    MediaAsset,
    Recipe,
    RecipeCookLog,
)
from app.schemas.inventory_operations import InventoryOperationDisplaySummary
from app.schemas.recipes import CookRecipeResponse
from app.services.activity import ActivityHighlight, log_activity
from app.services.clock import today_for_family
from app.services.food_plan_locking import FoodPlanConflict, lock_plan_item_after_food
from app.services.food_plan_writes import mark_plan_items_cooked
from app.services.inventory_operation_history import (
    record_ingredient_collection_guard,
    record_operation_line,
    snapshot_inventory_item,
)
from app.services.search.jobs import enqueue_search_index_job
from app.services.revert_window import DOMAIN_REVERT_WINDOW
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    LockedInventoryTargets,
    lock_inventory_targets,
    probe_committed_mysql_ids,
)
from app.services.inventory_usage import (
    CookInventoryPlanItem,
    build_cook_inventory_plan,
    expiry_sort_key,
    remaining_quantity,
    serialize_cook_preview_item,
    tracks_quantity,
)
from app.services.inventory_versions import (
    InventoryConflictError,
    bump_ingredient_collection,
    require_expected_version,
)
from app.services.meal_log_references import (
    MealLogReferenceError,
    ValidatedMealLogReferences,
    lock_and_validate_meal_log_references,
    normalize_and_validate_participant_user_ids,
)
from app.services.meal_log_versions import (
    MEAL_LOG_DATE_MISMATCH_CODE,
    MEAL_LOG_DATE_MISMATCH_MESSAGE,
    MealLogConflictError,
    bump_meal_log_collection,
    discover_meal_log_entry_food_ids,
    lock_meal_log_write_targets,
    require_meal_log_version,
)
from app.services.meal_log_writes import (
    DUPLICATE_MEAL_LOG_FOOD_CODE,
    DUPLICATE_MEAL_LOG_FOOD_MESSAGE,
    MealEntryWrite,
    append_meal_log_entries,
    canonicalize_meal_rating,
    create_meal_log_with_entries,
)
from app.services.recipe_food_sync import ensure_food_for_recipe

COMPLETION_RESULT_VERSION = 1
IDEMPOTENCY_KEY_REUSED_CODE = "idempotency_key_reused"
IDEMPOTENCY_KEY_REUSED_MESSAGE = "相同请求标识已用于不同内容，请使用新的请求标识"
RECIPE_COOK_REVERTED_CODE = "recipe_cook_reverted"
RECIPE_COOK_REVERTED_MESSAGE = "该做菜记录已被撤销，请使用新的请求重新完成"
COMPLETION_RESULT_VERSION_UNSUPPORTED_CODE = "completion_result_version_unsupported"
COMPLETION_RESULT_VERSION_UNSUPPORTED_MESSAGE = "完成结果版本不受支持，无法安全重放"
INVENTORY_TARGETS_CHANGED_CODE = "inventory_targets_changed"
INVENTORY_TARGETS_CHANGED_MESSAGE = "库存目标已变化，请刷新后重试"


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _cook_log_is_within_revert_window(cook_log: RecipeCookLog, *, now: datetime) -> bool:
    if getattr(cook_log, "status", RecipeCookLogStatus.APPLIED.value) != RecipeCookLogStatus.APPLIED.value:
        return False
    deadline = _as_utc(getattr(cook_log, "revertible_until", None))
    current = _as_utc(now)
    if deadline is None or current is None:
        return False
    return current <= deadline


@dataclass(frozen=True, slots=True)
class RecipeCookInventoryExpectation:
    ingredient_boundaries: tuple[dict[str, Any], ...]
    preview_items: tuple[dict[str, Any], ...]
    shortages: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class RecipeCookCompletionCommand:
    completion_request_id: str
    family_id: str
    actor_user_id: str
    recipe_id: str
    cook_date: date
    meal_type: MealType
    servings: Decimal
    participant_user_ids: tuple[str, ...]
    notes: str
    food_plan_item_id: str | None
    expected_food_plan_item_row_version: int | None = None
    result_note: str = ""
    adjustments: str = ""
    rating: int | None = None
    allow_partial_inventory_deduction: bool = False
    inventory_expectation: RecipeCookInventoryExpectation | None = None
    expected_recipe_row_version: int | None = None
    target_meal_log_id: str | None = None
    expected_meal_log_row_version: int | None = None
    emit_highlight: bool = True
    committed_at: datetime | None = None
    revertible_until: datetime | None = None


@dataclass(frozen=True, slots=True)
class CompletionInventoryCandidates:
    ingredient_ids: tuple[str, ...]
    food_ids: tuple[str, ...]
    required_state_ingredient_ids: tuple[str, ...]
    optional_state_ingredient_ids: tuple[str, ...]
    inventory_item_ids: tuple[str, ...]
    shopping_item_ids: tuple[str, ...]
    candidate_plan_food_id: str | None


class CompletionConflict(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _decimal_string(value: Decimal) -> str:
    normalized = value.normalize()
    return "0" if normalized == 0 else format(normalized, "f")


def canonicalize_completion_command(command: RecipeCookCompletionCommand) -> dict[str, Any]:
    """Build the stable business payload used for completion request hashing.

    Intentionally excludes completion_request_id, replayed, and other
    transport-only fields so retries with the same business intent hash equal.
    Keeps the legacy ``food_plan_item_base_updated_at: None`` key and omits
    ``expected_food_plan_item_row_version`` when None so pre-deploy direct cooks
    replay with byte-for-byte identical SHA-256 hashes.
    """
    payload: dict[str, Any] = {
        "family_id": command.family_id,
        "actor_user_id": command.actor_user_id,
        "recipe_id": command.recipe_id,
        "cook_date": command.cook_date.isoformat(),
        "meal_type": command.meal_type.value,
        "servings": _decimal_string(command.servings),
        "participant_user_ids": sorted(set(command.participant_user_ids)),
        "notes": command.notes,
        "food_plan_item_id": command.food_plan_item_id,
        "food_plan_item_base_updated_at": None,
        "result_note": command.result_note,
        "adjustments": command.adjustments,
        "rating": command.rating,
        "allow_partial_inventory_deduction": command.allow_partial_inventory_deduction,
        "inventory_expectation": jsonable_encoder(command.inventory_expectation),
        "target_meal_log_id": command.target_meal_log_id,
        "expected_meal_log_row_version": command.expected_meal_log_row_version,
    }
    if command.expected_food_plan_item_row_version is not None:
        payload["expected_food_plan_item_row_version"] = command.expected_food_plan_item_row_version
    return payload


def hash_completion_command(command: RecipeCookCompletionCommand) -> str:
    encoded = json.dumps(
        canonicalize_completion_command(command),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_participant_ids_for_hash(
    *,
    actor_user_id: str,
    participant_user_ids: Sequence[str],
) -> tuple[str, ...]:
    """Sort/dedupe participant IDs for hashing without active-membership checks.

    Replay must still match the stored claim hash after a member leaves. Active
    membership is enforced only on the first-write path.
    """
    normalized = tuple(sorted({str(value).strip() for value in participant_user_ids if str(value).strip()}))
    if not normalized:
        return (actor_user_id,)
    return normalized


def encode_completion_result(
    response: CookRecipeResponse,
    *,
    post_state_refs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = response.model_dump(mode="json")
    payload.pop("replayed", None)
    envelope: dict[str, Any] = {"version": COMPLETION_RESULT_VERSION, "response": payload}
    if post_state_refs is not None:
        envelope["post_state_refs"] = jsonable_encoder(post_state_refs)
    return envelope


def _is_mysql_session(db: Session) -> bool:
    bind = db.get_bind()
    dialect = getattr(getattr(bind, "engine", bind), "dialect", None)
    return getattr(dialect, "name", None) == "mysql"


def load_completion_replay_if_present(
    db: Session,
    *,
    family_id: str,
    completion_request_id: str,
    request_hash: str,
    for_share: bool = False,
) -> CookRecipeResponse | None:
    """Return a replayed response when a claim already exists.

    Returns None only when no claim row is present. An existing claim with a
    mismatched hash, reverted status, missing result, or unsupported envelope
    raises CompletionConflict and never re-executes the cook path.
    """
    stmt = select(RecipeCookLog).where(
        RecipeCookLog.family_id == family_id,
        RecipeCookLog.completion_request_id == completion_request_id,
    )
    if for_share:
        stmt = stmt.with_for_update(read=True).execution_options(populate_existing=True)
    claim = db.scalar(stmt)
    already_refreshed = for_share
    if claim is None and not for_share and _is_mysql_session(db):
        # Under MySQL REPEATABLE READ, a stale transaction read view can miss a
        # claim committed after the snapshot opened; probe committed PK without
        # taking any unique-index gap locks and then verify by PK FOR SHARE.
        probed_ok, probed_ids = probe_committed_mysql_ids(
            db,
            select(RecipeCookLog.id).where(
                RecipeCookLog.family_id == family_id,
                RecipeCookLog.completion_request_id == completion_request_id,
            ),
        )
        if probed_ok and probed_ids:
            claim = db.scalar(
                select(RecipeCookLog)
                .with_hint(RecipeCookLog, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    RecipeCookLog.family_id == family_id,
                    RecipeCookLog.id == probed_ids[0],
                )
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
            if claim is None:
                return None
            already_refreshed = True
    if claim is None:
        return None
    if not already_refreshed:
        # Refresh existing PK via FOR SHARE current read (no gap lock) so MySQL
        # REPEATABLE READ observes any concurrent revert or deletion of this claim.
        refreshed = db.scalar(
            select(RecipeCookLog)
            .with_hint(RecipeCookLog, "FORCE INDEX (PRIMARY)", "mysql")
            .where(RecipeCookLog.family_id == family_id, RecipeCookLog.id == claim.id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        if refreshed is None:
            return None
        claim = refreshed
    if claim.completion_request_hash != request_hash:
        raise CompletionConflict(IDEMPOTENCY_KEY_REUSED_CODE, IDEMPOTENCY_KEY_REUSED_MESSAGE)
    if claim.status == RecipeCookLogStatus.REVERTED.value:
        raise CompletionConflict(RECIPE_COOK_REVERTED_CODE, RECIPE_COOK_REVERTED_MESSAGE)

    envelope = claim.completion_result_json
    if not isinstance(envelope, dict):
        raise CompletionConflict(
            COMPLETION_RESULT_VERSION_UNSUPPORTED_CODE,
            COMPLETION_RESULT_VERSION_UNSUPPORTED_MESSAGE,
        )
    if envelope.get("version") != COMPLETION_RESULT_VERSION:
        raise CompletionConflict(
            COMPLETION_RESULT_VERSION_UNSUPPORTED_CODE,
            COMPLETION_RESULT_VERSION_UNSUPPORTED_MESSAGE,
        )
    response_payload = envelope.get("response")
    if not isinstance(response_payload, dict):
        raise CompletionConflict(
            COMPLETION_RESULT_VERSION_UNSUPPORTED_CODE,
            COMPLETION_RESULT_VERSION_UNSUPPORTED_MESSAGE,
        )

    try:
        response = CookRecipeResponse.model_validate(response_payload)
    except Exception as exc:  # pydantic ValidationError and similar
        raise CompletionConflict(
            COMPLETION_RESULT_VERSION_UNSUPPORTED_CODE,
            COMPLETION_RESULT_VERSION_UNSUPPORTED_MESSAGE,
        ) from exc
    now = utcnow()
    return response.model_copy(
        update={
            "replayed": True,
            "inventory_operation_id": claim.inventory_operation_id,
            "revertible_until": _as_utc(claim.revertible_until),
            "can_revert": _cook_log_is_within_revert_window(claim, now=now),
        }
    )


def claim_completion(
    db: Session,
    *,
    command: RecipeCookCompletionCommand,
    request_hash: str,
) -> RecipeCookLog:
    """Insert the first-write completion claim row and flush.

    Called after read locks and before inventory/MealLog/plan/activity writes.
    On unique conflict the IntegrityError propagates; complete_recipe_cook wraps
    this call in begin_nested so only the claim savepoint rolls back, then loads
    the winner through load_completion_replay_if_present.
    """
    cook_log = RecipeCookLog(
        id=create_id("recipe-cook"),
        family_id=command.family_id,
        recipe_id=command.recipe_id,
        meal_log_id=None,
        cook_date=command.cook_date,
        meal_type=command.meal_type,
        servings=command.servings,
        result_note=command.result_note,
        adjustments=command.adjustments,
        rating=command.rating,
        completion_request_id=command.completion_request_id,
        completion_request_hash=request_hash,
        completion_result_json=None,
        created_by=command.actor_user_id,
        updated_by=command.actor_user_id,
    )
    db.add(cook_log)
    db.flush()
    return cook_log


def lock_recipe_for_completion(db: Session, command: RecipeCookCompletionCommand) -> Recipe:
    recipe = db.scalar(
        select(Recipe)
        .where(Recipe.family_id == command.family_id, Recipe.id == command.recipe_id)
        .options(
            selectinload(Recipe.ingredient_items),
            selectinload(Recipe.steps),
            selectinload(Recipe.foods),
            selectinload(Recipe.cook_logs),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if recipe is None:
        raise CompletionConflict("recipe_not_found", "菜谱不存在或不属于当前家庭")
    if recipe.archived_at is not None:
        raise CompletionConflict("recipe_archived", f"菜谱“{recipe.title}”已归档，请先恢复后再开始做菜")
    if command.expected_recipe_row_version is not None:
        if int(recipe.row_version) != int(command.expected_recipe_row_version):
            raise CompletionConflict("recipe_stale", "菜谱已被其他成员更新，请刷新后重试")
    return recipe


def _unique_sorted_ids(ids: Sequence[str | None]) -> tuple[str, ...]:
    return tuple(sorted({item_id for item_id in ids if item_id}))


def discover_completion_inventory_candidates(
    db: Session,
    *,
    recipe: Recipe,
    command: RecipeCookCompletionCommand,
) -> CompletionInventoryCandidates:
    """Discover lock targets without writing or locking inventory parents."""
    # Usability filters use family "today"; cook_date remains the meal log date.
    today = today_for_family(command.family_id)
    ingredient_ids = _unique_sorted_ids(
        [item.ingredient_id for item in recipe.ingredient_items if item.ingredient_id]
    )
    ingredients_by_id: dict[str, Ingredient] = {}
    if ingredient_ids:
        ingredients_by_id = {
            ingredient.id: ingredient
            for ingredient in db.scalars(
                select(Ingredient).where(
                    Ingredient.family_id == command.family_id,
                    Ingredient.id.in_(ingredient_ids),
                )
            )
        }

    presence_ingredient_ids = [
        ingredient_id
        for ingredient_id, ingredient in ingredients_by_id.items()
        if not tracks_quantity(ingredient)
    ]
    tracked_ingredient_ids = [
        ingredient_id
        for ingredient_id, ingredient in ingredients_by_id.items()
        if tracks_quantity(ingredient)
    ]

    inventory_item_ids: list[str] = []
    if tracked_ingredient_ids:
        items = list(
            db.scalars(
                select(InventoryItem).where(
                    InventoryItem.family_id == command.family_id,
                    InventoryItem.ingredient_id.in_(tracked_ingredient_ids),
                )
            )
        )
        for item in items:
            if item.expiry_date is not None and item.expiry_date < today:
                continue
            if remaining_quantity(item) <= 0:
                continue
            inventory_item_ids.append(item.id)

    optional_state_ingredient_ids = list(presence_ingredient_ids)
    required_state_ingredient_ids: list[str] = []
    if command.inventory_expectation is not None:
        for boundary in command.inventory_expectation.ingredient_boundaries:
            if not isinstance(boundary, Mapping):
                continue
            ingredient_id = str(boundary.get("ingredientId") or boundary.get("ingredient_id") or "").strip()
            if not ingredient_id:
                continue
            state_id = boundary.get("stateId") if "stateId" in boundary else boundary.get("state_id")
            if state_id is not None and str(state_id).strip():
                required_state_ingredient_ids.append(ingredient_id)

    food_ids: list[str] = []
    for food in recipe.foods:
        if food.family_id == command.family_id and food.type == FoodType.SELF_MADE.value:
            food_ids.append(food.id)

    existing_food = db.scalar(
        select(Food).where(
            Food.family_id == command.family_id,
            Food.recipe_id == recipe.id,
            Food.type == FoodType.SELF_MADE.value,
        )
    )
    if existing_food is not None:
        food_ids.append(existing_food.id)

    candidate_plan_food_id: str | None = None
    if command.food_plan_item_id is not None:
        plan_item = db.scalar(
            select(FoodPlanItem)
            .where(
                FoodPlanItem.family_id == command.family_id,
                FoodPlanItem.id == command.food_plan_item_id,
            )
            .options(selectinload(FoodPlanItem.food))
        )
        if plan_item is None:
            raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
        plan_food = plan_item.food
        if plan_food is None or plan_food.family_id != command.family_id or plan_food.recipe_id != recipe.id:
            raise FoodPlanConflict("food_plan_item_not_found", "餐食计划不存在或已被删除")
        candidate_plan_food_id = plan_item.food_id
        food_ids.append(plan_item.food_id)

    return CompletionInventoryCandidates(
        ingredient_ids=ingredient_ids,
        food_ids=_unique_sorted_ids(food_ids),
        required_state_ingredient_ids=_unique_sorted_ids(required_state_ingredient_ids),
        optional_state_ingredient_ids=_unique_sorted_ids(optional_state_ingredient_ids),
        inventory_item_ids=_unique_sorted_ids(inventory_item_ids),
        shopping_item_ids=(),
        candidate_plan_food_id=candidate_plan_food_id,
    )


def _inventory_by_ingredient_from_locked(
    locked: LockedInventoryTargets,
    *,
    today: date,
) -> dict[str, list[InventoryItem]]:
    inventory_by_ingredient: dict[str, list[InventoryItem]] = {}
    for item in locked.inventory_items.values():
        if item.expiry_date is not None and item.expiry_date < today:
            continue
        if remaining_quantity(item) <= 0:
            continue
        inventory_by_ingredient.setdefault(item.ingredient_id, []).append(item)
    for available_items in inventory_by_ingredient.values():
        available_items.sort(
            key=lambda entry: (*expiry_sort_key(entry.expiry_date), entry.purchase_date, entry.created_at)
        )
    return inventory_by_ingredient


def _validate_inventory_expectation(
    *,
    locked: LockedInventoryTargets,
    expectation: RecipeCookInventoryExpectation,
    plan: list[CookInventoryPlanItem],
    shortages: list[dict],
) -> None:
    for boundary in expectation.ingredient_boundaries:
        if not isinstance(boundary, Mapping):
            raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
        ingredient_id = str(boundary.get("ingredientId") or boundary.get("ingredient_id") or "").strip()
        if not ingredient_id:
            raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
        ingredient = locked.ingredients.get(ingredient_id)
        if ingredient is None:
            raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)

        expected_ingredient_version = boundary.get("expectedIngredientRowVersion")
        if expected_ingredient_version is None:
            expected_ingredient_version = boundary.get("expected_ingredient_row_version")
        if expected_ingredient_version is None:
            raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
        require_expected_version(
            ingredient,
            int(expected_ingredient_version),
            entity_type="ingredient",
            entity_id=ingredient.id,
        )

        expected_tracking = str(
            boundary.get("quantityTrackingMode") or boundary.get("quantity_tracking_mode") or ""
        )
        actual_tracking = "track_quantity" if tracks_quantity(ingredient) else "not_track_quantity"
        if expected_tracking and expected_tracking != actual_tracking:
            raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)

        state_id = boundary.get("stateId") if "stateId" in boundary else boundary.get("state_id")
        expected_state_version = boundary.get("expectedStateRowVersion")
        if expected_state_version is None:
            expected_state_version = boundary.get("expected_state_row_version")
        state = locked.states_by_ingredient_id.get(ingredient.id)
        if state_id is not None:
            if state is None or state.id != str(state_id):
                raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
            if expected_state_version is not None:
                require_expected_version(
                    state,
                    int(expected_state_version),
                    entity_type="ingredient_inventory_state",
                    entity_id=state.id,
                )

        batches = boundary.get("batches") or []
        if not isinstance(batches, list):
            raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
        for batch in batches:
            if not isinstance(batch, Mapping):
                raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
            item_id = str(batch.get("inventoryItemId") or batch.get("inventory_item_id") or "").strip()
            item = locked.inventory_items.get(item_id)
            if item is None or item.ingredient_id != ingredient.id:
                raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
            expected_item_version = batch.get("expectedRowVersion")
            if expected_item_version is None:
                expected_item_version = batch.get("expected_row_version")
            if expected_item_version is None:
                raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
            require_expected_version(
                item,
                int(expected_item_version),
                entity_type="inventory_item",
                entity_id=item.id,
            )

    current_preview = jsonable_encoder([serialize_cook_preview_item(item) for item in plan])
    expected_preview = jsonable_encoder(list(expectation.preview_items))
    expected_shortages = jsonable_encoder(list(expectation.shortages))
    if expected_preview != current_preview or expected_shortages != shortages:
        raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)


def rebuild_and_validate_completion_plan(
    db: Session,
    *,
    recipe: Recipe,
    command: RecipeCookCompletionCommand,
    candidates: CompletionInventoryCandidates,
    locked: LockedInventoryTargets,
) -> tuple[list[CookInventoryPlanItem], list[dict]]:
    today = today_for_family(command.family_id)
    inventory_by_ingredient = _inventory_by_ingredient_from_locked(locked, today=today)
    plan, shortages = build_cook_inventory_plan(
        db,
        family_id=command.family_id,
        recipe=recipe,
        servings=float(command.servings),
        today=today,
        inventory_by_ingredient=inventory_by_ingredient,
        allow_partial_deduction=command.allow_partial_inventory_deduction,
        presence_states_by_ingredient=locked.states_by_ingredient_id,
    )

    planned_ingredient_ids = {item.ingredient.id for item in plan if item.ingredient is not None}
    planned_item_ids = {
        deduction.item.id for item in plan for deduction in item.deductions if deduction.item is not None
    }
    # Plan may only touch parents/items that were discovered and locked. Using the
    # locked set alone is tautological (plan was built from locked items).
    locked_ingredient_ids = set(locked.ingredients)
    locked_item_ids = set(locked.inventory_items)
    candidate_ingredient_ids = set(candidates.ingredient_ids)
    candidate_item_ids = set(candidates.inventory_item_ids)
    if not planned_ingredient_ids.issubset(candidate_ingredient_ids):
        raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
    if not planned_item_ids.issubset(candidate_item_ids):
        raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
    if not planned_ingredient_ids.issubset(locked_ingredient_ids):
        raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
    if not planned_item_ids.issubset(locked_item_ids):
        raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)

    # Required presence states from AI expectation must also be in the locked set.
    for state_ingredient_id in candidates.required_state_ingredient_ids:
        if state_ingredient_id not in locked.states_by_ingredient_id:
            raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)

    if command.inventory_expectation is not None:
        try:
            _validate_inventory_expectation(
                locked=locked,
                expectation=command.inventory_expectation,
                plan=plan,
                shortages=shortages,
            )
        except InventoryConflictError as exc:
            raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE) from exc

    return plan, shortages


def blocked_shortage_response(recipe_id: str, shortages: list[dict]) -> CookRecipeResponse:
    return CookRecipeResponse(
        recipe_id=recipe_id,
        consumed_items=[],
        shortages=shortages,
        meal_log_id=None,
        cook_log_id=None,
        replayed=False,
    )


def lock_optional_completion_plan_item(
    db: Session,
    *,
    command: RecipeCookCompletionCommand,
    candidate_plan_food_id: str | None,
    locked_foods: Mapping[str, Food],
) -> FoodPlanItem | None:
    if command.food_plan_item_id is None:
        if command.expected_food_plan_item_row_version is not None:
            raise CompletionConflict("food_plan_source_invalid", "菜单版本不能脱离菜单项使用")
        return None
    if candidate_plan_food_id is None or candidate_plan_food_id not in locked_foods:
        raise CompletionConflict("food_plan_targets_changed", "菜单关联已变化，请刷新后重试")
    return lock_plan_item_after_food(
        db,
        family_id=command.family_id,
        user_id=command.actor_user_id,
        item_id=command.food_plan_item_id,
        expected_food_id=candidate_plan_food_id,
        expected_row_version=command.expected_food_plan_item_row_version,
        require_planned=True,
    )


def apply_locked_inventory_plan(
    db: Session,
    *,
    plan: list[CookInventoryPlanItem],
    locked: LockedInventoryTargets,
    actor_user_id: str,
    family_id: str | None = None,
    recipe: Recipe | None = None,
    cook_log: RecipeCookLog | None = None,
    request_hash: str | None = None,
    applied_at: datetime | None = None,
    revertible_until: datetime | None = None,
) -> list[dict[str, Any]]:
    consumed_items: list[dict[str, Any]] = []
    bumped_ingredient_ids: set[str] = set()
    item_before_snapshots: dict[str, dict[str, Any]] = {}
    mutated_items_order: list[InventoryItem] = []
    ingredient_before_versions: dict[str, int] = {}
    mutated_ingredients_order: list[Ingredient] = []

    for plan_item in plan:
        affected_item_ids: list[str] = []
        for deduction in plan_item.deductions:
            item = locked.inventory_items.get(deduction.item.id)
            if item is None:
                raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
            if item.id not in item_before_snapshots:
                item_before_snapshots[item.id] = snapshot_inventory_item(item)
                mutated_items_order.append(item)
            item.consumed_quantity = item.consumed_quantity + deduction.quantity
            item.updated_by = actor_user_id
            affected_item_ids.append(item.id)

        if affected_item_ids and plan_item.ingredient is not None and plan_item.ingredient.id not in bumped_ingredient_ids:
            ingredient = locked.ingredients.get(plan_item.ingredient.id)
            if ingredient is None:
                raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE)
            ingredient_before_versions[ingredient.id] = int(ingredient.row_version)
            bump_ingredient_collection(ingredient, user_id=actor_user_id)
            bumped_ingredient_ids.add(plan_item.ingredient.id)
            mutated_ingredients_order.append(ingredient)

        if plan_item.ingredient is None:
            continue
        consumed_items.append(
            {
                "ingredient_id": plan_item.ingredient.id,
                "ingredient_name": plan_item.ingredient_item.ingredient_name,
                "requested_quantity": float(plan_item.requested_quantity),
                "unit": plan_item.ingredient_item.unit,
                "quantity_tracking_mode": plan_item.quantity_tracking_mode,
                "deduction_note": plan_item.deduction_note,
                "affected_item_ids": affected_item_ids,
            }
        )

    if mutated_items_order and cook_log is not None and family_id is not None:
        effective_applied_at = _as_utc(applied_at) or utcnow()
        effective_deadline = _as_utc(revertible_until) or (effective_applied_at + DOMAIN_REVERT_WINDOW)
        # Flush mutated InventoryItem + Ingredient rows so version_id_col and
        # row_version increments are persisted before recording after_snapshots.
        db.flush()
        recipe_title = recipe.title if recipe is not None else "菜谱"
        summary = InventoryOperationDisplaySummary(
            title="做菜扣减库存",
            description=f"完成 {recipe_title}，扣减 {len(mutated_items_order)} 项批次",
            adjusted_count=len(mutated_items_order),
        )
        ledger = InventoryOperation(
            id=create_id("inventory-operation"),
            family_id=family_id,
            operation_type=InventoryOperationType.RECIPE_COOK,
            status=InventoryOperationStatus.APPLIED,
            client_request_id=f"recipe-cook:{cook_log.id}",
            request_hash=request_hash or cook_log.completion_request_hash or cook_log.id,
            actor_id=actor_user_id,
            applied_at=effective_applied_at,
            revertible_until=effective_deadline,
            summary_json={
                **summary.model_dump(mode="json"),
                "result_payload": {
                    "cook_log_id": cook_log.id,
                    "recipe_id": cook_log.recipe_id,
                },
            },
        )
        db.add(ledger)
        db.flush()

        sequence = 0
        for item in mutated_items_order:
            sequence += 1
            before_snap = item_before_snapshots[item.id]
            after_snap = snapshot_inventory_item(item)
            record_operation_line(
                db,
                operation=ledger,
                sequence=sequence,
                entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
                entity_id=item.id,
                change_type=InventoryOperationChangeType.UPDATE,
                before_snapshot=before_snap,
                after_snapshot=after_snap,
                before_row_version=int(before_snap["row_version"]),
                after_row_version=int(after_snap["row_version"]),
                change_metadata={
                    "action": "recipe_cook",
                    "cook_log_id": cook_log.id,
                    "recipe_id": cook_log.recipe_id,
                },
            )
        for ingredient in mutated_ingredients_order:
            sequence += 1
            record_ingredient_collection_guard(
                db,
                operation=ledger,
                sequence=sequence,
                ingredient=ingredient,
                before_row_version=ingredient_before_versions[ingredient.id],
                after_row_version=int(ingredient.row_version),
            )
        cook_log.inventory_operation_id = ledger.id
        db.flush()

    return consumed_items


def ensure_completion_food_after_claim(
    db: Session,
    *,
    recipe: Recipe,
    command: RecipeCookCompletionCommand,
    locked_foods: Mapping[str, Food],
) -> Food:
    for food in locked_foods.values():
        if (
            food.family_id == command.family_id
            and food.recipe_id == recipe.id
            and food.type == FoodType.SELF_MADE.value
        ):
            return food
    # Create-only under the held recipe lock. Never rebind an unlocked orphan by name.
    food, created = ensure_food_for_recipe(
        db,
        family_id=command.family_id,
        user_id=command.actor_user_id,
        recipe=recipe,
        sync_media=False,
        allow_orphan_rebind=False,
    )
    if created:
        enqueue_search_index_job(
            db,
            family_id=command.family_id,
            user_id=command.actor_user_id,
            entity_type="food",
            entity_id=food.id,
            target_name=food.name,
        )
    return food


def validate_target_meal_log_for_completion(
    meal_log: MealLog,
    *,
    command: RecipeCookCompletionCommand,
    recipe: Recipe | None = None,
    locked_foods: Mapping[str, Food] | None = None,
) -> None:
    """First business checks after target MealLog is locked (before inventory mutation)."""
    if meal_log.date != command.cook_date or meal_log.meal_type != command.meal_type:
        raise MealLogConflictError(
            MEAL_LOG_DATE_MISMATCH_CODE,
            MEAL_LOG_DATE_MISMATCH_MESSAGE,
            recovery_hint="refresh_and_review",
        )
    if command.expected_meal_log_row_version is None:
        raise CompletionConflict("meal_log_target_invalid", "加入已有餐时必须提供 expected_meal_log_row_version")
    require_meal_log_version(meal_log, command.expected_meal_log_row_version)
    if recipe is not None and locked_foods is not None:
        for existing_food in locked_foods.values():
            if (
                existing_food.family_id == command.family_id
                and existing_food.recipe_id == recipe.id
                and existing_food.type == FoodType.SELF_MADE.value
            ):
                if any(entry.food_id == existing_food.id for entry in meal_log.food_entries):
                    raise MealLogReferenceError(
                        DUPLICATE_MEAL_LOG_FOOD_CODE,
                        DUPLICATE_MEAL_LOG_FOOD_MESSAGE,
                    )
                break


def create_completion_meal_log(
    db: Session,
    *,
    command: RecipeCookCompletionCommand,
    food: Food,
    references: ValidatedMealLogReferences,
    target_meal_log: MealLog | None = None,
) -> tuple[MealLog, MealLogFood]:
    if food.id not in references.foods_by_id:
        raise CompletionConflict("meal_log_food_not_found", "食物不存在或不属于当前家庭")
    entry = MealEntryWrite(
        food_id=food.id,
        servings=command.servings,
        note="",
        rating=canonicalize_meal_rating(command.rating),
    )
    if target_meal_log is not None:
        # Version/date already validated immediately after locks; only append here.
        created_entries = append_meal_log_entries(db, meal_log=target_meal_log, entries=[entry])
        bump_meal_log_collection(target_meal_log, user_id=command.actor_user_id)
        return target_meal_log, created_entries[0]

    meal_log, created_entries = create_meal_log_with_entries(
        db,
        family_id=command.family_id,
        user_id=command.actor_user_id,
        date=command.cook_date,
        meal_type=command.meal_type,
        entries=[entry],
        participant_user_ids=list(references.participant_user_ids),
        notes=command.notes,
        mood="",
    )
    return meal_log, created_entries[0]


def finish_claimed_cook_log(
    cook_log: RecipeCookLog,
    *,
    command: RecipeCookCompletionCommand,
    meal_log: MealLog,
    created_entry_id: str | None = None,
    target_kind: str | None = None,
    food_plan_item_id: str | None = None,
    created_food_id: str | None = None,
    revertible_until: datetime | None = None,
) -> None:
    del command
    cook_log.meal_log_id = meal_log.id
    cook_log.status = RecipeCookLogStatus.APPLIED.value
    cook_log.food_plan_item_id = food_plan_item_id
    cook_log.meal_log_target_kind = target_kind
    cook_log.created_meal_entry_id = created_entry_id
    cook_log.created_food_id = created_food_id
    cook_log.revertible_until = _as_utc(revertible_until)
    cook_log.updated_by = cook_log.updated_by or meal_log.updated_by


def finish_optional_plan_item(
    db: Session,
    plan_item: FoodPlanItem | None,
    *,
    family_id: str,
    meal_log: MealLog,
    actor_user_id: str,
) -> None:
    if plan_item is None:
        return
    mark_plan_items_cooked(
        db,
        family_id=family_id,
        user_id=actor_user_id,
        plan_items=[plan_item],
        meal_log_id=meal_log.id,
        completed_at=utcnow(),
        log_plan_activity=True,
        highlight_summary=None,
    )


def record_completion_activity(
    db: Session,
    *,
    recipe: Recipe,
    command: RecipeCookCompletionCommand,
    consumed_items: list[dict[str, Any]],
) -> None:
    log_activity(
        db,
        family_id=command.family_id,
        actor_id=command.actor_user_id,
        action=ActivityAction.UPDATE,
        entity_type="Recipe",
        entity_id=recipe.id,
        summary=f"完成菜谱 {recipe.title}，扣减 {len(consumed_items)} 项食材",
        highlight=(
            ActivityHighlight(
                kind=ActivityHighlightKind.MEAL,
                summary=f"完成 {recipe.title} 并记录用餐",
            )
            if command.emit_highlight
            else None
        ),
    )


def successful_completion_response(
    recipe_id: str,
    consumed_items: list[dict[str, Any]],
    shortages: list[dict],
    meal_log_id: str,
    cook_log_id: str,
    *,
    inventory_operation_id: str | None = None,
    revertible_until: datetime | None = None,
    can_revert: bool = False,
) -> CookRecipeResponse:
    return CookRecipeResponse(
        recipe_id=recipe_id,
        consumed_items=consumed_items,
        shortages=shortages,
        meal_log_id=meal_log_id,
        cook_log_id=cook_log_id,
        inventory_operation_id=inventory_operation_id,
        revertible_until=_as_utc(revertible_until),
        can_revert=can_revert,
        replayed=False,
    )


def complete_recipe_cook(db: Session, command: RecipeCookCompletionCommand) -> CookRecipeResponse:
    # Hash without active-membership checks so an existing claim can replay even if
    # a participant later leaves the family. Membership is revalidated for writes.
    hashed_participants = normalize_participant_ids_for_hash(
        actor_user_id=command.actor_user_id,
        participant_user_ids=command.participant_user_ids,
    )
    hashed_command = replace(command, participant_user_ids=hashed_participants)
    request_hash = hash_completion_command(hashed_command)
    replay = load_completion_replay_if_present(
        db,
        family_id=command.family_id,
        completion_request_id=command.completion_request_id,
        request_hash=request_hash,
    )
    if replay is not None:
        return replay

    # Clear read-only snapshot on root transactions before locking Recipe so even
    # single-connection MySQL pools observe committed claims after Recipe lock.
    if not db.in_nested_transaction() and db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()

    recipe = lock_recipe_for_completion(db, hashed_command)
    replay = load_completion_replay_if_present(
        db,
        family_id=command.family_id,
        completion_request_id=command.completion_request_id,
        request_hash=request_hash,
    )
    if replay is not None:
        return replay

    # First-write path requires currently active participants.
    normalized_participants = normalize_and_validate_participant_user_ids(
        db,
        family_id=command.family_id,
        actor_user_id=command.actor_user_id,
        participant_user_ids=command.participant_user_ids,
    )
    normalized_command = replace(command, participant_user_ids=normalized_participants)
    # Defensive: validated set must match the hashed identity used for the claim.
    if normalized_participants != hashed_participants:
        raise CompletionConflict(IDEMPOTENCY_KEY_REUSED_CODE, IDEMPOTENCY_KEY_REUSED_MESSAGE)

    candidates = discover_completion_inventory_candidates(db, recipe=recipe, command=normalized_command)
    # Discover target MealLog entry Foods before any inventory lock so we can union
    # them into the first Food lock set and never re-lock Foods after InventoryItems.
    target_entry_food_ids: tuple[str, ...] = ()
    if normalized_command.target_meal_log_id is not None:
        target_entry_food_ids = discover_meal_log_entry_food_ids(
            db,
            family_id=command.family_id,
            meal_log_id=normalized_command.target_meal_log_id,
        )
    inventory_food_ids = _unique_sorted_ids([*candidates.food_ids, *target_entry_food_ids])
    try:
        locked = lock_inventory_targets(
            db,
            family_id=command.family_id,
            ingredient_ids=candidates.ingredient_ids,
            food_ids=inventory_food_ids,
            state_ingredient_ids=candidates.required_state_ingredient_ids,
            optional_state_ingredient_ids=candidates.optional_state_ingredient_ids,
            inventory_item_ids=candidates.inventory_item_ids,
            shopping_item_ids=candidates.shopping_item_ids,
        )
    except InventoryTargetNotFoundError as exc:
        raise CompletionConflict(INVENTORY_TARGETS_CHANGED_CODE, INVENTORY_TARGETS_CHANGED_MESSAGE) from exc

    plan, shortages = rebuild_and_validate_completion_plan(
        db,
        recipe=recipe,
        command=normalized_command,
        candidates=candidates,
        locked=locked,
    )
    if shortages and not command.allow_partial_inventory_deduction:
        # Under MySQL REPEATABLE READ with a saturated connection pool (where the
        # spare-connection probe could not run), verify via FOR SHARE current read
        # before returning shortage so an already-committed duplicate request ID
        # always replays the winner instead of falsely reporting insufficient stock.
        if _is_mysql_session(db):
            late_replay = load_completion_replay_if_present(
                db,
                family_id=command.family_id,
                completion_request_id=command.completion_request_id,
                request_hash=request_hash,
                for_share=True,
            )
            if late_replay is not None:
                return late_replay
        return blocked_shortage_response(recipe.id, shortages)

    try:
        # When already inside a SAVEPOINT (AI approval begin_nested), wrap the claim
        # so IntegrityError only rolls back the claim savepoint and keeps the outer
        # AI transaction open. On the REST path claim is the first write: avoid
        # begin_nested so successful claims remain fully rollback-able under SQLite
        # StaticPool (released savepoints can otherwise leave durable rows).
        if db.in_nested_transaction():
            with db.begin_nested():
                cook_log = claim_completion(db, command=normalized_command, request_hash=request_hash)
        else:
            cook_log = claim_completion(db, command=normalized_command, request_hash=request_hash)
    except IntegrityError as exc:
        if db.in_nested_transaction():
            # Claim savepoint already rolled back by begin_nested; outer txn intact.
            pass
        else:
            # Full rollback clears the failed INSERT so we can load the winner cleanly.
            db.rollback()
        replay = load_completion_replay_if_present(
            db,
            family_id=command.family_id,
            completion_request_id=command.completion_request_id,
            request_hash=request_hash,
            for_share=db.in_nested_transaction(),
        )
        if replay is not None:
            return replay
        raise CompletionConflict(IDEMPOTENCY_KEY_REUSED_CODE, IDEMPOTENCY_KEY_REUSED_MESSAGE) from exc

    # After claim: optional MealLog (Foods already held) → plan → version/date checks → inventory mutation.
    # First business checks on locked targets run only after all write locks are held.
    target_meal_log: MealLog | None = None
    locked_foods = dict(locked.foods)
    if normalized_command.target_meal_log_id is not None:
        locked_target = lock_meal_log_write_targets(
            db,
            family_id=command.family_id,
            meal_log_id=normalized_command.target_meal_log_id,
            additional_food_ids=list(candidates.food_ids),
            prelocked_foods=locked_foods,
        )
        target_meal_log = locked_target.meal_log
        locked_foods.update(locked_target.foods_by_id)

    # Probe existing FoodPlanItems linked to target_meal_log BEFORE locking plan_item
    # so all FoodPlanItem locks are acquired in strictly ascending PK order without
    # secondary-index empty-range gap locks.
    prelocked_other_plans: dict[str, FoodPlanItem] = {}
    other_plan_ids_after: list[str] = []
    other_plan_probe_ok = True
    if target_meal_log is not None:
        other_plan_stmt = select(FoodPlanItem.id).where(
            FoodPlanItem.family_id == command.family_id,
            FoodPlanItem.meal_log_id == target_meal_log.id,
        )
        if _is_mysql_session(db):
            other_plan_probe_ok, probed_plan_ids = probe_committed_mysql_ids(db, other_plan_stmt)
            if other_plan_probe_ok:
                session_plan_ids = [str(pid) for pid in db.scalars(other_plan_stmt)]
                candidate_other_plan_ids = sorted(
                    {
                        *(str(pid) for pid in probed_plan_ids),
                        *session_plan_ids,
                    }
                    - ({normalized_command.food_plan_item_id} if normalized_command.food_plan_item_id else set())
                )
            else:
                candidate_other_plan_ids = []
        else:
            candidate_other_plan_ids = sorted(
                {str(pid) for pid in db.scalars(other_plan_stmt)}
                - ({normalized_command.food_plan_item_id} if normalized_command.food_plan_item_id else set())
            )
        if other_plan_probe_ok and candidate_other_plan_ids:
            if normalized_command.food_plan_item_id:
                other_plan_ids_before = [
                    pid for pid in candidate_other_plan_ids if pid < normalized_command.food_plan_item_id
                ]
                other_plan_ids_after = [
                    pid for pid in candidate_other_plan_ids if pid > normalized_command.food_plan_item_id
                ]
            else:
                other_plan_ids_before = candidate_other_plan_ids
                other_plan_ids_after = []
            if other_plan_ids_before:
                for other_plan in db.scalars(
                    select(FoodPlanItem)
                    .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
                    .where(
                        FoodPlanItem.family_id == command.family_id,
                        FoodPlanItem.id.in_(other_plan_ids_before),
                    )
                    .order_by(FoodPlanItem.id.asc())
                    .with_for_update(read=True)
                    .execution_options(populate_existing=True)
                ):
                    if other_plan.meal_log_id == target_meal_log.id:
                        prelocked_other_plans[other_plan.id] = other_plan

    plan_item = lock_optional_completion_plan_item(
        db,
        command=normalized_command,
        candidate_plan_food_id=candidates.candidate_plan_food_id,
        locked_foods=locked_foods,
    )
    if target_meal_log is not None and other_plan_probe_ok and other_plan_ids_after:
        for other_plan in db.scalars(
            select(FoodPlanItem)
            .with_hint(FoodPlanItem, "FORCE INDEX (PRIMARY)", "mysql")
            .where(
                FoodPlanItem.family_id == command.family_id,
                FoodPlanItem.id.in_(other_plan_ids_after),
            )
            .order_by(FoodPlanItem.id.asc())
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        ):
            if other_plan.meal_log_id == target_meal_log.id:
                prelocked_other_plans[other_plan.id] = other_plan

    if target_meal_log is not None:
        validate_target_meal_log_for_completion(
            target_meal_log,
            command=normalized_command,
            recipe=recipe,
            locked_foods=locked_foods,
        )
    effective_now = (
        _as_utc(command.committed_at)
        if command.committed_at is not None
        else utcnow().replace(microsecond=0)
    )
    assert effective_now is not None
    revertible_until = (
        _as_utc(command.revertible_until)
        if command.revertible_until is not None
        else (effective_now + DOMAIN_REVERT_WINDOW).replace(microsecond=0)
    )
    assert revertible_until is not None
    consumed_items = apply_locked_inventory_plan(
        db,
        plan=plan,
        locked=locked,
        actor_user_id=command.actor_user_id,
        family_id=command.family_id,
        recipe=recipe,
        cook_log=cook_log,
        request_hash=request_hash,
        applied_at=effective_now,
        revertible_until=revertible_until,
    )
    had_existing_food = any(
        existing_food.family_id == command.family_id
        and existing_food.recipe_id == recipe.id
        and existing_food.type == FoodType.SELF_MADE.value
        for existing_food in locked_foods.values()
    )
    food = ensure_completion_food_after_claim(
        db,
        recipe=recipe,
        command=normalized_command,
        locked_foods=locked_foods,
    )
    references = lock_and_validate_meal_log_references(
        db,
        family_id=command.family_id,
        actor_user_id=command.actor_user_id,
        food_ids=[food.id],
        participant_user_ids=normalized_participants,
        prelocked_foods={**locked_foods, food.id: food},
    )
    meal_log, created_entry = create_completion_meal_log(
        db,
        command=normalized_command,
        food=food,
        references=references,
        target_meal_log=target_meal_log,
    )
    finish_claimed_cook_log(
        cook_log,
        command=normalized_command,
        meal_log=meal_log,
        created_entry_id=created_entry.id,
        target_kind="existing" if target_meal_log is not None else "new",
        food_plan_item_id=plan_item.id if plan_item is not None else None,
        created_food_id=None if had_existing_food else food.id,
        revertible_until=revertible_until,
    )
    finish_optional_plan_item(
        db,
        plan_item,
        family_id=command.family_id,
        meal_log=meal_log,
        actor_user_id=command.actor_user_id,
    )
    record_completion_activity(
        db,
        recipe=recipe,
        command=normalized_command,
        consumed_items=consumed_items,
    )
    db.flush()
    # For newly created meals no other plan/cook_log/media can reference the
    # uncommitted meal_log.id yet. For existing meals, capture post_state_refs
    # via PK-pinned FOR SHARE reads (probe_committed_mysql_ids + FORCE INDEX (PRIMARY))
    # so MySQL REPEATABLE READ sees latest rows without secondary-index gap locks.
    if target_meal_log is not None:
        if other_plan_probe_ok:
            other_plan_versions = {
                str(other_plan.id): int(other_plan.row_version)
                for other_plan in sorted(prelocked_other_plans.values(), key=lambda p: p.id)
                if plan_item is None or other_plan.id != plan_item.id
            }
        else:
            other_plan_versions = {
                str(other_plan.id): int(other_plan.row_version)
                for other_plan in db.scalars(
                    select(FoodPlanItem)
                    .where(
                        FoodPlanItem.family_id == command.family_id,
                        FoodPlanItem.meal_log_id == meal_log.id,
                    )
                    .order_by(FoodPlanItem.id.asc())
                    .with_for_update(read=True)
                    .execution_options(populate_existing=True)
                )
                if plan_item is None or other_plan.id != plan_item.id
            }

        other_cook_stmt = select(RecipeCookLog.id).where(
            RecipeCookLog.family_id == command.family_id,
            RecipeCookLog.meal_log_id == meal_log.id,
            RecipeCookLog.status != RecipeCookLogStatus.REVERTED.value,
        )
        media_stmt = select(MediaAsset.id).where(
            MediaAsset.family_id == command.family_id,
            MediaAsset.entity_type == "meal_log",
            MediaAsset.entity_id == meal_log.id,
        )
        if _is_mysql_session(db):
            cook_probe_ok, probed_cook_ids = probe_committed_mysql_ids(db, other_cook_stmt)
            media_probe_ok, probed_media_ids = probe_committed_mysql_ids(db, media_stmt)
        else:
            cook_probe_ok, probed_cook_ids = True, [str(cid) for cid in db.scalars(other_cook_stmt)]
            media_probe_ok, probed_media_ids = True, [str(mid) for mid in db.scalars(media_stmt)]

        if cook_probe_ok:
            candidate_cook_ids = sorted(
                {str(cid) for cid in probed_cook_ids if str(cid) != cook_log.id}
            )
            if candidate_cook_ids:
                other_cook_log_ids = sorted(
                    str(other_id)
                    for other_id in db.scalars(
                        select(RecipeCookLog.id)
                        .with_hint(RecipeCookLog, "FORCE INDEX (PRIMARY)", "mysql")
                        .where(
                            RecipeCookLog.family_id == command.family_id,
                            RecipeCookLog.id.in_(candidate_cook_ids),
                            RecipeCookLog.meal_log_id == meal_log.id,
                            RecipeCookLog.status != RecipeCookLogStatus.REVERTED.value,
                        )
                        .order_by(RecipeCookLog.id.asc())
                        .with_for_update(read=True)
                        .execution_options(populate_existing=True)
                    )
                )
            else:
                other_cook_log_ids = []
        else:
            other_cook_log_ids = sorted(
                str(other_id)
                for other_id in db.scalars(
                    other_cook_stmt
                    .order_by(RecipeCookLog.id.asc())
                    .with_for_update(read=True)
                    .execution_options(populate_existing=True)
                )
                if str(other_id) != cook_log.id
            )

        if media_probe_ok:
            candidate_media_ids = sorted({str(mid) for mid in probed_media_ids if mid})
            if candidate_media_ids:
                media_ids = sorted(
                    str(mid)
                    for mid in db.scalars(
                        select(MediaAsset.id)
                        .with_hint(MediaAsset, "FORCE INDEX (PRIMARY)", "mysql")
                        .where(
                            MediaAsset.family_id == command.family_id,
                            MediaAsset.id.in_(candidate_media_ids),
                            MediaAsset.entity_type == "meal_log",
                            MediaAsset.entity_id == meal_log.id,
                        )
                        .order_by(MediaAsset.id.asc())
                        .with_for_update(read=True)
                        .execution_options(populate_existing=True)
                    )
                )
            else:
                media_ids = []
        else:
            media_ids = sorted(
                str(mid)
                for mid in db.scalars(
                    media_stmt
                    .order_by(MediaAsset.id.asc())
                    .with_for_update(read=True)
                    .execution_options(populate_existing=True)
                )
            )
    else:
        other_plan_versions = {}
        other_cook_log_ids = []
        media_ids = []
    post_state_refs = {
        "meal_log_row_version": int(meal_log.row_version),
        "created_meal_entry_id": created_entry.id,
        "other_plan_versions": other_plan_versions,
        "other_cook_log_ids": other_cook_log_ids,
        "media_ids": media_ids,
    }
    response = successful_completion_response(
        recipe.id,
        consumed_items,
        shortages,
        meal_log.id,
        cook_log.id,
        inventory_operation_id=cook_log.inventory_operation_id,
        revertible_until=revertible_until,
        can_revert=True,
    )
    cook_log.completion_result_json = encode_completion_result(
        response,
        post_state_refs=post_state_refs,
    )
    db.flush()
    return response
