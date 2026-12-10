from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.enums import (
    ActivityAction,
    ActivityHighlightKind,
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryConfirmationSource,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryOperationType,
    UserRole,
)
from app.core.utils import utcnow
from app.models.domain import (
    Food,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    InventoryOperation,
    ShoppingListItem,
)
from app.repos.inventory_operations import (
    claim_inventory_operation,
    get_family_operation_with_lines,
)
from app.schemas.inventory_intake import (
    InventoryIntakeItemRequest,
    InventoryIntakeItemResult,
    InventoryIntakeRequest,
    InventoryIntakeResult,
)
from app.schemas.inventory_operations import InventoryOperationDisplaySummary
from app.services.activity import ActivityHighlight, log_activity
from app.services.food_inventory import (
    food_batch_status_for_storage,
    food_canonical_unit,
    is_food_stock_managed,
    lock_food_inventory_batches,
    summarize_food_from_batches,
)
from app.services.food_stock_quantity import validate_food_stock_quantity_precision
from app.services.ingredient_inventory_state import upsert_inventory_state
from app.services.ingredient_units import (
    UnitConversionError,
    convert_quantity_from_default_unit,
    convert_quantity_to_default_unit,
    get_supported_units,
    normalize_unit_label,
)
from app.services.inventory_operation_history import (
    canonical_request_hash,
    compute_can_revert,
    operation_has_retired_legacy_food_stock_line,
    record_food_collection_guard,
    record_ingredient_collection_guard,
    record_operation_line,
    snapshot_inventory_item,
    snapshot_inventory_state,
    snapshot_shopping_item,
)
from app.services.inventory_operation_locking import InventoryTargetNotFoundError, lock_inventory_targets
from app.services.inventory_operations import create_food_inventory_batch, create_inventory_batch
from app.services.inventory_usage import tracks_quantity
from app.services.inventory_versions import InventoryConflictError, require_expected_version
from app.services.revert_window import DOMAIN_REVERT_WINDOW


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


READY_LIKE_FOOD_TYPES = {
    FoodType.READY_MADE.value,
    FoodType.INSTANT.value,
    FoodType.PACKAGED.value,
}


class InventoryIntakeValidationError(ValueError):
    """Structured 422 validation error for generalized inventory intake."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        field_errors: list[dict[str, Any]] | None = None,
        conflicts: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field_errors = list(field_errors or [])
        self.conflicts = list(conflicts or [])


def validation_detail(error: InventoryIntakeValidationError) -> dict[str, Any]:
    return {
        "code": error.code,
        "message": error.message,
        "conflicts": error.conflicts,
        "field_errors": error.field_errors,
    }


def _field_error(
    *,
    line_id: str | None,
    shopping_item_id: str | None,
    field: str,
    code: str,
    message: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "field": field,
        "code": code,
        "message": message,
    }
    if line_id is not None:
        payload["line_id"] = line_id
    if shopping_item_id is not None:
        payload["shopping_item_id"] = shopping_item_id
    return payload


FREE_TEXT_PLACEHOLDER_UNIT = "份"


def _is_free_text_placeholder_unit(unit: str | None) -> bool:
    normalized = normalize_unit_label(unit)
    return not normalized or normalized == FREE_TEXT_PLACEHOLDER_UNIT


def _resolve_exact_ingredient_planned_unit(
    *,
    ingredient: Ingredient,
    shopping: ShoppingListItem | None,
    is_free_text_shopping: bool,
) -> str:
    if shopping is None:
        return ingredient.default_unit
    shopping_unit = normalize_unit_label(shopping.unit)
    supported_units = set(
        get_supported_units(ingredient.default_unit, ingredient.unit_conversions)
    )
    if (
        is_free_text_shopping
        and _is_free_text_placeholder_unit(shopping_unit)
        and shopping_unit not in supported_units
    ):
        # Free-text shopping items default to generic placeholder "份"; when binding
        # to a tracked ingredient whose supported units do not include it, adopt the
        # ingredient's canonical default_unit (matching frontend buildExactIngredientDraft)
        # instead of reinterpreting the plan quantity in actual_unit.
        return ingredient.default_unit
    return shopping_unit or ingredient.default_unit


def _is_unmatched_free_text_placeholder_for_food(
    *,
    food: Food,
    shopping: ShoppingListItem | None,
    is_free_text_shopping: bool,
) -> bool:
    if not is_free_text_shopping or shopping is None:
        return False
    shopping_unit = normalize_unit_label(shopping.unit)
    if not _is_free_text_placeholder_unit(shopping_unit):
        return False
    canonical_unit = food_canonical_unit(food)
    supported_units = (
        set(get_supported_units(canonical_unit, food.unit_conversions or []))
        if canonical_unit
        else set()
    )
    return not supported_units or shopping_unit not in supported_units


def _resolve_food_planned_unit(
    *,
    food: Food,
    shopping: ShoppingListItem | None,
    is_free_text_shopping: bool,
) -> str:
    canonical_unit = food_canonical_unit(food)
    if shopping is None:
        return canonical_unit or FREE_TEXT_PLACEHOLDER_UNIT
    shopping_unit = normalize_unit_label(shopping.unit)
    if _is_unmatched_free_text_placeholder_for_food(
        food=food,
        shopping=shopping,
        is_free_text_shopping=is_free_text_shopping,
    ):
        return canonical_unit or shopping_unit or FREE_TEXT_PLACEHOLDER_UNIT
    return shopping_unit or canonical_unit or FREE_TEXT_PLACEHOLDER_UNIT


def _resolve_food_shopping_remainder(
    *,
    food: Food,
    planned_quantity: Decimal,
    planned_unit: str,
    actual_quantity: Decimal,
    actual_unit: str,
    is_free_text_placeholder: bool,
) -> tuple[Decimal | None, str]:
    """Compute remaining shopping quantity & unit without cumulative cross-unit rounding drift.

    Returns ``(remaining_quantity, resulting_unit)``. ``remaining_quantity is None`` means the
    shopping item is fully satisfied. When ``planned_unit`` cannot represent the exact remaining
    amount at 1-decimal precision (e.g. ``1 组 = 3 盒``, buying ``1 盒`` leaves ``2 盒``), switches
    the shopping remainder to ``canonical_unit`` so repeated partial intakes and 1-decimal shopping
    merges both stay exact.
    """
    normalized_planned = normalize_unit_label(planned_unit)
    normalized_actual = normalize_unit_label(actual_unit)
    canonical_unit = food_canonical_unit(food)

    # When food has a canonical unit, a free-text placeholder unit ("份") adopts canonical_unit
    # (matching exact_ingredient and frontend buildFoodDraft), so cross-unit actual intake
    # (e.g. planned 2 份 -> 2 盒, actual 1 箱 = 12 盒) converts via food.unit_conversions.
    if (is_free_text_placeholder and not canonical_unit) or normalized_actual == normalized_planned or not canonical_unit:
        if actual_quantity >= planned_quantity:
            return None, normalized_planned or normalized_actual
        remaining = (planned_quantity - actual_quantity).quantize(
            Decimal("0.1"),
            rounding=ROUND_HALF_UP,
        )
        if remaining <= Decimal("0.0"):
            return None, normalized_planned or normalized_actual
        return min(remaining, planned_quantity), normalized_planned or normalized_actual

    planned_in_default = convert_quantity_to_default_unit(
        planned_quantity,
        canonical_unit,
        food.unit_conversions or [],
        normalized_planned,
    )
    actual_in_default = convert_quantity_to_default_unit(
        actual_quantity,
        canonical_unit,
        food.unit_conversions or [],
        normalized_actual,
    )
    remaining_in_default = planned_in_default - actual_in_default
    if remaining_in_default <= Decimal("0.00"):
        return None, normalized_planned

    candidate_in_planned = convert_quantity_from_default_unit(
        remaining_in_default,
        canonical_unit,
        food.unit_conversions or [],
        normalized_planned,
    )
    rounded_planned = candidate_in_planned.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if rounded_planned > Decimal("0.0"):
        reconverted = convert_quantity_to_default_unit(
            rounded_planned,
            canonical_unit,
            food.unit_conversions or [],
            normalized_planned,
        )
        if reconverted == remaining_in_default:
            return min(rounded_planned, planned_quantity), normalized_planned

    rounded_default = remaining_in_default.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if rounded_default <= Decimal("0.0"):
        return None, canonical_unit
    return rounded_default, canonical_unit


def convert_food_actual_to_planned_unit(
    *,
    food: Food,
    actual_quantity: Decimal,
    actual_unit: str,
    planned_unit: str,
    has_active_stock: bool,
) -> Decimal:
    canonical_unit = food_canonical_unit(food)
    normalized_actual = normalize_unit_label(actual_unit)
    normalized_planned = normalize_unit_label(planned_unit)
    if normalized_actual == normalized_planned:
        if canonical_unit and (has_active_stock or bool(food.unit_conversions)):
            try:
                convert_quantity_to_default_unit(
                    actual_quantity,
                    canonical_unit,
                    food.unit_conversions or [],
                    normalized_actual,
                )
            except UnitConversionError as exc:
                message = (
                    f"当前食物库存单位是 {canonical_unit}，不能按 {normalized_actual} 入库"
                    if not food.unit_conversions
                    else (str(exc) or "单位无法换算")
                )
                raise InventoryIntakeValidationError(
                    message,
                    code="incompatible_unit",
                    field_errors=[
                        _field_error(
                            line_id=None,
                            shopping_item_id=None,
                            field="unit",
                            code="incompatible_unit",
                            message=message,
                        )
                    ],
                ) from exc
        return actual_quantity

    if not canonical_unit:
        raise InventoryIntakeValidationError(
            "采购计划单位与实际入库单位不一致",
            code="incompatible_unit",
            field_errors=[
                _field_error(
                    line_id=None,
                    shopping_item_id=None,
                    field="unit",
                    code="incompatible_unit",
                    message="采购计划单位与实际入库单位不一致",
                )
            ],
        )

    try:
        actual_in_default = convert_quantity_to_default_unit(
            actual_quantity,
            canonical_unit,
            food.unit_conversions or [],
            normalized_actual,
        )
        return convert_quantity_from_default_unit(
            actual_in_default,
            canonical_unit,
            food.unit_conversions or [],
            normalized_planned,
        )
    except UnitConversionError as exc:
        message = (
            "采购计划单位与实际入库单位不一致"
            if not food.unit_conversions
            else (str(exc) or "单位无法换算")
        )
        raise InventoryIntakeValidationError(
            message,
            code="incompatible_unit",
            field_errors=[
                _field_error(
                    line_id=None,
                    shopping_item_id=None,
                    field="unit",
                    code="incompatible_unit",
                    message=message,
                )
            ],
        ) from exc


def _raise_validation(
    message: str,
    *,
    code: str,
    line_id: str | None = None,
    shopping_item_id: str | None = None,
    field: str = "items",
) -> None:
    raise InventoryIntakeValidationError(
        message,
        code=code,
        field_errors=[
            _field_error(
                line_id=line_id,
                shopping_item_id=shopping_item_id,
                field=field,
                code=code,
                message=message,
            )
        ],
    )


def convert_actual_to_planned_unit(
    *,
    ingredient: Ingredient,
    actual_quantity: Decimal,
    actual_unit: str,
    planned_unit: str,
) -> Decimal:
    try:
        actual_in_default = convert_quantity_to_default_unit(
            actual_quantity,
            ingredient.default_unit,
            ingredient.unit_conversions,
            actual_unit,
        )
        return convert_quantity_from_default_unit(
            actual_in_default,
            ingredient.default_unit,
            ingredient.unit_conversions,
            planned_unit,
        )
    except UnitConversionError as exc:
        raise InventoryIntakeValidationError(
            str(exc) or "单位无法换算",
            code="incompatible_unit",
            field_errors=[
                _field_error(
                    line_id=None,
                    shopping_item_id=None,
                    field="unit",
                    code="incompatible_unit",
                    message=str(exc) or "单位无法换算",
                )
            ],
        ) from exc


def _serialize_item_result(metadata: dict[str, Any]) -> InventoryIntakeItemResult:
    remaining = metadata.get("remaining_planned_quantity")
    remaining_decimal: Decimal | None
    if remaining is None:
        remaining_decimal = None
    elif isinstance(remaining, Decimal):
        remaining_decimal = remaining
    else:
        remaining_decimal = Decimal(str(remaining))
    return InventoryIntakeItemResult(
        line_id=str(metadata["line_id"]),
        source_kind=metadata["source_kind"],
        shopping_item_id=metadata.get("shopping_item_id"),
        result=metadata["result"],
        remaining_planned_quantity=remaining_decimal,
        inventory_item_id=metadata.get("inventory_item_id"),
        state_id=metadata.get("state_id"),
        food_id=metadata.get("food_id"),
    )


def _load_operation_with_lines(
    db: Session,
    *,
    family_id: str,
    operation_id: str,
) -> InventoryOperation:
    operation = get_family_operation_with_lines(
        db,
        family_id=family_id,
        operation_id=operation_id,
        for_share=True,
    )
    if operation is None:
        raise ValueError("库存操作不存在")
    return operation


def _result_from_operation(
    operation: InventoryOperation,
    *,
    user_id: str,
    user_role: UserRole,
) -> InventoryIntakeResult:
    item_results: list[InventoryIntakeItemResult] = []
    for line in sorted(operation.lines, key=lambda item: item.sequence):
        metadata = line.change_metadata or {}
        if "result" not in metadata or "line_id" not in metadata or "source_kind" not in metadata:
            continue
        item_results.append(_serialize_item_result(metadata))

    summary_data = operation.summary_json or {}
    summary = InventoryOperationDisplaySummary(
        title=str(summary_data.get("title") or "登记本次购买"),
        description=str(summary_data.get("description") or ""),
        confirmed_count=int(summary_data.get("confirmed_count") or 0),
        adjusted_count=int(summary_data.get("adjusted_count") or 0),
        completed_count=int(summary_data.get("completed_count") or 0),
        partial_count=int(summary_data.get("partial_count") or 0),
    )
    return InventoryIntakeResult(
        operation_id=operation.id,
        operation_type=operation.operation_type,
        status=operation.status,
        applied_at=operation.applied_at,
        revertible_until=operation.revertible_until,
        can_revert=compute_can_revert(
            operation,
            user_id=user_id,
            user_role=user_role,
            now=utcnow(),
            has_retired_legacy_food_stock=operation_has_retired_legacy_food_stock_line(
                getattr(operation, "lines", ()) or ()
            ),
        ),
        summary=summary,
        items=item_results,
    )


@dataclass(slots=True)
class _PreparedIntakeItem:
    request_item: InventoryIntakeItemRequest
    shopping: ShoppingListItem | None = None
    ingredient: Ingredient | None = None
    food: Food | None = None
    state: IngredientInventoryState | None = None
    shopping_before_snapshot: dict[str, object] | None = None
    ingredient_before_version: int | None = None
    food_before_version: int | None = None
    food_has_active_stock: bool = False
    state_before_snapshot: dict[str, object] | None = None
    is_free_text_shopping: bool = False


def _resolve_target_ids(
    request: InventoryIntakeRequest,
) -> tuple[list[str], list[str], list[str], list[str], list[str]]:
    shopping_ids: list[str] = []
    ingredient_ids: list[str] = []
    food_ids: list[str] = []
    state_ingredient_ids: list[str] = []
    optional_state_ingredient_ids: list[str] = []
    for item in request.items:
        if item.shopping_item_id is not None:
            shopping_ids.append(item.shopping_item_id)
        if item.target_kind == "exact_ingredient" and item.target_id is not None:
            ingredient_ids.append(item.target_id)
        elif item.target_kind == "presence_ingredient" and item.target_id is not None:
            ingredient_ids.append(item.target_id)
            if item.state_id is not None:
                state_ingredient_ids.append(item.target_id)
            else:
                optional_state_ingredient_ids.append(item.target_id)
        elif item.target_kind == "food" and item.target_id is not None:
            food_ids.append(item.target_id)
    return (
        shopping_ids,
        ingredient_ids,
        food_ids,
        state_ingredient_ids,
        optional_state_ingredient_ids,
    )


def _ensure_manual_expiry(
    *,
    ingredient: Ingredient,
    expiry_date: date | None,
    line_id: str,
    shopping_item_id: str | None,
) -> None:
    if ingredient.default_expiry_mode is IngredientExpiryMode.MANUAL_DATE and expiry_date is None:
        _raise_validation(
            "该食材需要手动填写到期日",
            code="manual_expiry_required",
            line_id=line_id,
            shopping_item_id=shopping_item_id,
            field="expiry_date",
        )


def _bind_free_text_to_ingredient(shopping: ShoppingListItem, ingredient: Ingredient) -> None:
    shopping.ingredient_id = ingredient.id
    shopping.food_id = None
    shopping.title = ingredient.name
    shopping.quantity_mode = ingredient.quantity_tracking_mode
    if shopping.quantity_mode == IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY:
        shopping.display_label = shopping.display_label or "需要补充"
        shopping.quantity = shopping.quantity or Decimal("1")
        shopping.unit = shopping.unit or ingredient.default_unit or "份"
    else:
        shopping.display_label = None
        shopping.unit = shopping.unit or ingredient.default_unit


def _bind_free_text_to_food(shopping: ShoppingListItem, food: Food) -> None:
    shopping.food_id = food.id
    shopping.ingredient_id = None
    shopping.title = food.name
    shopping.quantity_mode = IngredientQuantityTrackingMode.TRACK_QUANTITY
    shopping.display_label = None
    shopping.unit = shopping.unit or food_canonical_unit(food) or "份"


def _result_metadata(
    *,
    line_id: str,
    source_kind: str,
    shopping_item_id: str | None,
    result: str,
    remaining_planned_quantity: Decimal | None = None,
    inventory_item_id: str | None = None,
    state_id: str | None = None,
    food_id: str | None = None,
) -> dict[str, Any]:
    return {
        "line_id": line_id,
        "source_kind": source_kind,
        "shopping_item_id": shopping_item_id,
        "result": result,
        "remaining_planned_quantity": (
            str(remaining_planned_quantity) if isinstance(remaining_planned_quantity, Decimal) else None
        ),
        "inventory_item_id": inventory_item_id,
        "state_id": state_id,
        "food_id": food_id,
    }


def _line_identity_metadata(*, line_id: str, source_kind: str) -> dict[str, Any]:
    return {
        "line_id": line_id,
        "source_kind": source_kind,
    }


def _validate_and_prepare_intake_items(
    *,
    request: InventoryIntakeRequest,
    shopping_items: dict[str, ShoppingListItem],
    ingredients: dict[str, Ingredient],
    foods: dict[str, Food],
    states_by_ingredient_id: dict[str, IngredientInventoryState],
    food_batches_by_food_id: dict[str, list[InventoryItem]],
    check_versions: bool = True,
) -> list[_PreparedIntakeItem]:
    shopping_ids = [item.shopping_item_id for item in request.items if item.shopping_item_id is not None]
    if len(shopping_ids) != len(set(shopping_ids)):
        _raise_validation("请求中包含重复的采购项", code="duplicate_request_item", field="items")

    prepared: list[_PreparedIntakeItem] = []
    seen_food_targets: dict[str, str] = {}
    seen_presence_targets: dict[str, str] = {}

    for item in request.items:
        shopping: ShoppingListItem | None = None
        is_free_text = False
        shopping_before_snapshot: dict[str, object] | None = None

        if item.source_kind == "shopping_item":
            assert item.shopping_item_id is not None
            assert item.expected_shopping_item_row_version is not None
            shopping = shopping_items.get(item.shopping_item_id)
            if shopping is None:
                _raise_validation(
                    "采购项不存在或不属于当前家庭",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="shopping_item_id",
                )
            assert shopping is not None
            if check_versions:
                require_expected_version(
                    shopping,
                    item.expected_shopping_item_row_version,
                    entity_type="shopping_list_item",
                    entity_id=shopping.id,
                )
                if shopping.done:
                    raise InventoryConflictError(
                        "采购项已被其他成员完成，请刷新后重试",
                        code="stale_version",
                        conflicts=[
                            {
                                "entity_type": "shopping_list_item",
                                "entity_id": shopping.id,
                                "expected_row_version": item.expected_shopping_item_row_version,
                                "current_row_version": shopping.row_version,
                                "reason": "already_completed",
                            }
                        ],
                    )
            is_free_text = shopping.ingredient_id is None and shopping.food_id is None
            shopping_before_snapshot = snapshot_shopping_item(shopping)

        prepared_item = _PreparedIntakeItem(
            request_item=item,
            shopping=shopping,
            is_free_text_shopping=is_free_text,
            shopping_before_snapshot=shopping_before_snapshot,
        )

        if item.action == "fulfill_without_stock":
            prepared.append(prepared_item)
            continue

        if item.target_kind == "exact_ingredient":
            assert item.target_id is not None
            assert item.actual_quantity is not None
            assert item.unit is not None
            assert item.inventory_status is not None
            assert item.expected_ingredient_row_version is not None
            ingredient = ingredients.get(item.target_id)
            if ingredient is None:
                _raise_validation(
                    "食材不存在或不属于当前家庭",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_id",
                )
            assert ingredient is not None
            if not tracks_quantity(ingredient):
                _raise_validation(
                    "精确采购目标必须是计量食材",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_kind",
                )
            if (
                item.source_kind == "shopping_item"
                and shopping is not None
                and not is_free_text
                and shopping.ingredient_id != ingredient.id
            ):
                _raise_validation(
                    "采购项目标与提交目标不一致",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_id",
                )
            if check_versions:
                require_expected_version(
                    ingredient,
                    item.expected_ingredient_row_version,
                    entity_type="ingredient",
                    entity_id=ingredient.id,
                )
            if not (item.storage_location or "").strip():
                _raise_validation(
                    "存放位置不能为空",
                    code="invalid_storage_location",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="storage_location",
                )
            _ensure_manual_expiry(
                ingredient=ingredient,
                expiry_date=item.expiry_date,
                line_id=item.line_id,
                shopping_item_id=item.shopping_item_id,
            )
            if item.expiry_date is not None and item.expiry_date < request.intake_date:
                _raise_validation(
                    "到期日不能早于采购日",
                    code="invalid_date_range",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="expiry_date",
                )
            planned_unit = _resolve_exact_ingredient_planned_unit(
                ingredient=ingredient,
                shopping=shopping,
                is_free_text_shopping=prepared_item.is_free_text_shopping,
            )
            try:
                convert_actual_to_planned_unit(
                    ingredient=ingredient,
                    actual_quantity=item.actual_quantity,
                    actual_unit=item.unit,
                    planned_unit=planned_unit,
                )
            except InventoryIntakeValidationError as exc:
                if not exc.field_errors:
                    raise
                for field_error in exc.field_errors:
                    field_error["line_id"] = item.line_id
                    if item.shopping_item_id is not None:
                        field_error["shopping_item_id"] = item.shopping_item_id
                raise
            prepared_item.ingredient = ingredient
            prepared_item.ingredient_before_version = ingredient.row_version

        elif item.target_kind == "presence_ingredient":
            assert item.target_id is not None
            assert item.expected_ingredient_row_version is not None
            assert item.resulting_availability_level is not None
            assert item.inventory_status is not None
            ingredient = ingredients.get(item.target_id)
            if ingredient is None:
                _raise_validation(
                    "食材不存在或不属于当前家庭",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_id",
                )
            assert ingredient is not None
            if tracks_quantity(ingredient):
                _raise_validation(
                    "非精确采购目标必须是不计量食材",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_kind",
                )
            if (
                item.source_kind == "shopping_item"
                and shopping is not None
                and not is_free_text
                and shopping.ingredient_id != ingredient.id
            ):
                _raise_validation(
                    "采购项目标与提交目标不一致",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_id",
                )
            prior_presence = seen_presence_targets.get(ingredient.id)
            if prior_presence is not None:
                _raise_validation(
                    "请求中包含重复的非精确食材目标",
                    code="duplicate_request_item",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_id",
                )
            seen_presence_targets[ingredient.id] = item.line_id
            if check_versions:
                require_expected_version(
                    ingredient,
                    item.expected_ingredient_row_version,
                    entity_type="ingredient",
                    entity_id=ingredient.id,
                )
            if not (item.storage_location or "").strip():
                _raise_validation(
                    "存放位置不能为空",
                    code="invalid_storage_location",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="storage_location",
                )
            if item.resulting_availability_level is InventoryAvailabilityLevel.ABSENT:
                _raise_validation(
                    "采购入库不能将食材标记为没有",
                    code="invalid_availability_level",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="resulting_availability_level",
                )
            _ensure_manual_expiry(
                ingredient=ingredient,
                expiry_date=item.expiry_date,
                line_id=item.line_id,
                shopping_item_id=item.shopping_item_id,
            )
            if item.expiry_date is not None and item.expiry_date < request.intake_date:
                _raise_validation(
                    "到期日不能早于采购日",
                    code="invalid_date_range",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="expiry_date",
                )
            state = states_by_ingredient_id.get(ingredient.id)
            if item.state_id is not None:
                if state is None or state.id != item.state_id:
                    _raise_validation(
                        "库存状态不存在或不属于当前食材",
                        code="invalid_target",
                        line_id=item.line_id,
                        shopping_item_id=item.shopping_item_id,
                        field="state_id",
                    )
                assert state is not None
                if item.expected_state_row_version is None:
                    _raise_validation(
                        "更新库存状态时必须提供 expected_state_row_version",
                        code="invalid_target",
                        line_id=item.line_id,
                        shopping_item_id=item.shopping_item_id,
                        field="expected_state_row_version",
                    )
                if check_versions:
                    require_expected_version(
                        state,
                        item.expected_state_row_version,
                        entity_type="ingredient_inventory_state",
                        entity_id=state.id,
                    )
            prepared_item.ingredient = ingredient
            prepared_item.state = state
            prepared_item.ingredient_before_version = ingredient.row_version
            if state is not None:
                prepared_item.state_before_snapshot = snapshot_inventory_state(state)

        elif item.target_kind == "food":
            assert item.target_id is not None
            assert item.actual_quantity is not None
            assert item.unit is not None
            assert item.expected_food_row_version is not None
            food = foods.get(item.target_id)
            if food is None:
                _raise_validation(
                    "食物不存在或不属于当前家庭",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_id",
                )
            assert food is not None
            if not is_food_stock_managed(food) or food.type not in READY_LIKE_FOOD_TYPES:
                _raise_validation(
                    "只有成品、速食或包装食品可以采购入库",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_id",
                )
            if (
                item.source_kind == "shopping_item"
                and shopping is not None
                and not is_free_text
                and shopping.food_id != food.id
            ):
                _raise_validation(
                    "采购项目标与提交目标不一致",
                    code="invalid_target",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_id",
                )
            prior_food = seen_food_targets.get(food.id)
            if prior_food is not None:
                _raise_validation(
                    "请求中包含重复的食物目标",
                    code="duplicate_request_item",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="target_id",
                )
            seen_food_targets[food.id] = item.line_id
            if check_versions:
                require_expected_version(
                    food,
                    item.expected_food_row_version,
                    entity_type="food",
                    entity_id=food.id,
                )
            if not (item.storage_location or "").strip():
                _raise_validation(
                    "存放位置不能为空",
                    code="invalid_storage_location",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="storage_location",
                )
            if item.expiry_date is not None and item.expiry_date < request.intake_date:
                _raise_validation(
                    "到期日不能早于采购日",
                    code="invalid_date_range",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="expiry_date",
                )
            try:
                validate_food_stock_quantity_precision(item.actual_quantity)
            except ValueError as exc:
                _raise_validation(
                    str(exc),
                    code="invalid_quantity",
                    line_id=item.line_id,
                    shopping_item_id=item.shopping_item_id,
                    field="actual_quantity",
                )
            food_summary = summarize_food_from_batches(
                food,
                food_batches_by_food_id.get(food.id, []),
                today=request.intake_date,
            )
            has_active_stock = food_summary.active_batch_count > 0
            canonical_unit = food_canonical_unit(food)
            actual_unit = normalize_unit_label(item.unit) or canonical_unit or FREE_TEXT_PLACEHOLDER_UNIT
            is_free_text_placeholder = _is_unmatched_free_text_placeholder_for_food(
                food=food,
                shopping=shopping,
                is_free_text_shopping=prepared_item.is_free_text_shopping,
            )
            planned_unit = (
                actual_unit
                if item.source_kind != "shopping_item" or (is_free_text_placeholder and not canonical_unit)
                else _resolve_food_planned_unit(
                    food=food,
                    shopping=shopping,
                    is_free_text_shopping=prepared_item.is_free_text_shopping,
                )
            )
            try:
                convert_food_actual_to_planned_unit(
                    food=food,
                    actual_quantity=item.actual_quantity,
                    actual_unit=actual_unit,
                    planned_unit=planned_unit,
                    has_active_stock=has_active_stock,
                )
            except InventoryIntakeValidationError as exc:
                if not exc.field_errors:
                    raise
                for field_error in exc.field_errors:
                    field_error["line_id"] = item.line_id
                    if item.shopping_item_id is not None:
                        field_error["shopping_item_id"] = item.shopping_item_id
                raise
            prepared_item.food = food
            prepared_item.food_before_version = int(food.row_version)
            prepared_item.food_has_active_stock = has_active_stock
        else:
            _raise_validation(
                "不支持的入库动作",
                code="invalid_target",
                line_id=item.line_id,
                shopping_item_id=item.shopping_item_id,
            )

        prepared.append(prepared_item)

    return prepared


def preflight_validate_inventory_intake(
    db: Session,
    *,
    family_id: str,
    request: InventoryIntakeRequest,
    check_versions: bool = False,
) -> None:
    """Read-only write-readiness validation sharing domain rules with apply_inventory_intake."""
    (
        shopping_ids,
        ingredient_ids,
        food_ids,
        state_ingredient_ids,
        optional_state_ingredient_ids,
    ) = _resolve_target_ids(request)

    shopping_items: dict[str, ShoppingListItem] = {}
    if shopping_ids:
        unique_shopping_ids = sorted(set(shopping_ids))
        rows = list(
            db.scalars(
                select(ShoppingListItem).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.id.in_(unique_shopping_ids),
                )
            )
        )
        shopping_items = {row.id: row for row in rows}

    ingredients: dict[str, Ingredient] = {}
    if ingredient_ids:
        unique_ingredient_ids = sorted(set(ingredient_ids))
        rows = list(
            db.scalars(
                select(Ingredient).where(
                    Ingredient.family_id == family_id,
                    Ingredient.id.in_(unique_ingredient_ids),
                )
            )
        )
        ingredients = {row.id: row for row in rows}

    foods: dict[str, Food] = {}
    food_batches_by_food_id: dict[str, list[InventoryItem]] = {food_id: [] for food_id in food_ids}
    if food_ids:
        unique_food_ids = sorted(set(food_ids))
        rows = list(
            db.scalars(
                select(Food).where(
                    Food.family_id == family_id,
                    Food.id.in_(unique_food_ids),
                )
            )
        )
        foods = {row.id: row for row in rows}
        batch_rows = list(
            db.scalars(
                select(InventoryItem).where(
                    InventoryItem.family_id == family_id,
                    InventoryItem.target_type == "food",
                    InventoryItem.food_id.in_(unique_food_ids),
                )
            )
        )
        for batch in batch_rows:
            if batch.food_id is not None:
                food_batches_by_food_id.setdefault(batch.food_id, []).append(batch)

    states_by_ingredient_id: dict[str, IngredientInventoryState] = {}
    all_state_ingredient_ids = sorted(set(state_ingredient_ids) | set(optional_state_ingredient_ids))
    if all_state_ingredient_ids:
        state_rows = list(
            db.scalars(
                select(IngredientInventoryState).where(
                    IngredientInventoryState.family_id == family_id,
                    IngredientInventoryState.ingredient_id.in_(all_state_ingredient_ids),
                )
            )
        )
        states_by_ingredient_id = {row.ingredient_id: row for row in state_rows}

    _validate_and_prepare_intake_items(
        request=request,
        shopping_items=shopping_items,
        ingredients=ingredients,
        foods=foods,
        states_by_ingredient_id=states_by_ingredient_id,
        food_batches_by_food_id=food_batches_by_food_id,
        check_versions=check_versions,
    )


def apply_inventory_intake(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    request: InventoryIntakeRequest,
    business_date: date,
    user_role: UserRole = UserRole.MEMBER,
    applied_at: datetime | None = None,
    revertible_until: datetime | None = None,
    operation_type: InventoryOperationType = InventoryOperationType.SHOPPING_INTAKE,
) -> InventoryIntakeResult:
    """Validate and mutate one complete intake operation; never commit."""
    del business_date  # intake_date comes from the request; business_date reserved for callers

    shopping_ids = [item.shopping_item_id for item in request.items if item.shopping_item_id is not None]
    if len(shopping_ids) != len(set(shopping_ids)):
        _raise_validation("请求中包含重复的采购项", code="duplicate_request_item", field="items")

    request_hash = canonical_request_hash(request)
    if operation_type != InventoryOperationType.SHOPPING_INTAKE:
        request_hash = canonical_request_hash(
            {"operation_type": operation_type, "request": request}
        )
    is_reconciliation = operation_type == InventoryOperationType.RECONCILIATION
    operation_title = "完成了一次库存盘点" if is_reconciliation else "登记本次购买"
    provisional_summary = InventoryOperationDisplaySummary(
        title=operation_title,
        description="处理中",
    )
    operation, created = claim_inventory_operation(
        db,
        family_id=family_id,
        actor_id=user_id,
        operation_type=operation_type,
        client_request_id=request.client_request_id,
        request_hash=request_hash,
        summary=provisional_summary,
        applied_at=applied_at,
        revertible_until=revertible_until,
    )
    if not created:
        existing = _load_operation_with_lines(
            db,
            family_id=family_id,
            operation_id=operation.id,
        )
        return _result_from_operation(
            existing,
            user_id=user_id,
            user_role=user_role,
        )

    (
        shopping_ids,
        ingredient_ids,
        food_ids,
        state_ingredient_ids,
        optional_state_ingredient_ids,
    ) = _resolve_target_ids(request)

    try:
        locked = lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=ingredient_ids,
            food_ids=food_ids,
            state_ingredient_ids=state_ingredient_ids,
            optional_state_ingredient_ids=optional_state_ingredient_ids,
            shopping_item_ids=shopping_ids,
        )
    except InventoryTargetNotFoundError as exc:
        raise InventoryIntakeValidationError(
            str(exc),
            code="invalid_target",
            field_errors=[
                _field_error(
                    line_id=None,
                    shopping_item_id=None,
                    field="items",
                    code="invalid_target",
                    message=str(exc),
                )
            ],
        ) from exc

    food_batches_by_food_id: dict[str, list[InventoryItem]] = {food_id: [] for food_id in food_ids}
    if food_ids:
        for batch in lock_food_inventory_batches(
            db,
            family_id=family_id,
            food_ids=food_ids,
        ):
            if batch.food_id is not None:
                food_batches_by_food_id.setdefault(batch.food_id, []).append(batch)

    prepared = _validate_and_prepare_intake_items(
        request=request,
        shopping_items=locked.shopping_items,
        ingredients=locked.ingredients,
        foods=locked.foods,
        states_by_ingredient_id=locked.states_by_ingredient_id,
        food_batches_by_food_id=food_batches_by_food_id,
        check_versions=True,
    )

    item_results: list[InventoryIntakeItemResult] = []
    sequence = 1
    touched_ingredient_guards: dict[str, tuple[Ingredient, int]] = {}
    touched_food_guards: dict[str, tuple[Food, int]] = {}

    for prepared_item in prepared:
        item = prepared_item.request_item
        shopping = prepared_item.shopping
        result_label = "completed"
        remaining_value: Decimal | None = None
        inventory_item_id: str | None = None
        state_id: str | None = None
        food_id: str | None = None

        if item.target_kind == "exact_ingredient":
            ingredient = prepared_item.ingredient
            assert ingredient is not None
            assert item.actual_quantity is not None
            assert item.unit is not None
            assert item.inventory_status is not None

            planned_unit = _resolve_exact_ingredient_planned_unit(
                ingredient=ingredient,
                shopping=shopping,
                is_free_text_shopping=prepared_item.is_free_text_shopping,
            )
            planned_quantity = Decimal(str(shopping.quantity or 0)) if shopping is not None else Decimal("0")

            inventory_item = create_inventory_batch(
                db,
                family_id=family_id,
                user_id=user_id,
                ingredient=ingredient,
                quantity=item.actual_quantity,
                unit=item.unit,
                status=item.inventory_status,
                purchase_date=request.intake_date,
                expiry_date=item.expiry_date,
                storage_location=item.storage_location or "",
                notes=item.notes,
                record_activity=False,
                already_locked=True,
            )
            inventory_item_id = inventory_item.id

            if item.source_kind == "shopping_item":
                assert shopping is not None
                actual_in_planned = convert_actual_to_planned_unit(
                    ingredient=ingredient,
                    actual_quantity=item.actual_quantity,
                    actual_unit=item.unit,
                    planned_unit=planned_unit,
                )
                if actual_in_planned < planned_quantity:
                    remaining_value = planned_quantity - actual_in_planned
                    shopping.quantity = remaining_value
                    shopping.done = False
                    result_label = "partial"
                else:
                    shopping.done = True
                    result_label = "completed"
                    remaining_value = None

                if prepared_item.is_free_text_shopping:
                    _bind_free_text_to_ingredient(shopping, ingredient)
                    # Keep shopping.quantity and shopping.unit paired in planned_unit
                    # for both partial remainders and completed records.
                    shopping.unit = planned_unit
                shopping.updated_by = user_id
            else:
                result_label = "direct_stocked"

            db.flush()
            record_operation_line(
                db,
                operation=operation,
                sequence=sequence,
                entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
                entity_id=inventory_item.id,
                change_type=InventoryOperationChangeType.CREATE,
                before_snapshot=None,
                after_snapshot=snapshot_inventory_item(inventory_item),
                before_row_version=None,
                after_row_version=inventory_item.row_version,
                change_metadata=(
                    _result_metadata(
                        line_id=item.line_id,
                        source_kind=item.source_kind,
                        shopping_item_id=item.shopping_item_id,
                        result=result_label,
                        remaining_planned_quantity=remaining_value,
                        inventory_item_id=inventory_item_id,
                    )
                    if item.source_kind == "direct"
                    else _line_identity_metadata(line_id=item.line_id, source_kind=item.source_kind)
                ),
            )
            sequence += 1
            if (
                prepared_item.ingredient_before_version is not None
                and ingredient.id not in touched_ingredient_guards
            ):
                touched_ingredient_guards[ingredient.id] = (ingredient, prepared_item.ingredient_before_version)

        elif item.target_kind == "presence_ingredient":
            ingredient = prepared_item.ingredient
            assert ingredient is not None
            assert item.resulting_availability_level is not None
            assert item.inventory_status is not None
            if prepared_item.is_free_text_shopping and shopping is not None:
                _bind_free_text_to_ingredient(shopping, ingredient)

            state = upsert_inventory_state(
                db,
                family_id=family_id,
                user_id=user_id,
                ingredient=ingredient,
                expected_ingredient_row_version=ingredient.row_version,
                state_id=item.state_id,
                expected_state_row_version=item.expected_state_row_version,
                availability_level=item.resulting_availability_level,
                inventory_status=item.inventory_status,
                purchase_date=request.intake_date,
                expiry_date=item.expiry_date,
                storage_location=item.storage_location,
                notes=item.notes,
                confirmation_source=InventoryConfirmationSource.SHOPPING_INTAKE,
                record_activity=False,
            )
            state_id = state.id
            if item.source_kind == "shopping_item":
                assert shopping is not None
                shopping.done = True
                shopping.updated_by = user_id
                result_label = "stocked"
            else:
                result_label = "direct_stocked"

            db.flush()
            change_type = (
                InventoryOperationChangeType.CREATE
                if prepared_item.state_before_snapshot is None
                else InventoryOperationChangeType.UPDATE
            )
            record_operation_line(
                db,
                operation=operation,
                sequence=sequence,
                entity_type=InventoryOperationEntityType.NON_TRACKED_INGREDIENT_STATE,
                entity_id=state.id,
                change_type=change_type,
                before_snapshot=prepared_item.state_before_snapshot,
                after_snapshot=snapshot_inventory_state(state),
                before_row_version=(
                    None
                    if prepared_item.state_before_snapshot is None
                    else int(prepared_item.state_before_snapshot["row_version"])
                ),
                after_row_version=state.row_version,
                change_metadata=(
                    _result_metadata(
                        line_id=item.line_id,
                        source_kind=item.source_kind,
                        shopping_item_id=item.shopping_item_id,
                        result=result_label,
                        state_id=state_id,
                    )
                    if item.source_kind == "direct"
                    else _line_identity_metadata(line_id=item.line_id, source_kind=item.source_kind)
                ),
            )
            sequence += 1
            if (
                prepared_item.ingredient_before_version is not None
                and ingredient.id not in touched_ingredient_guards
            ):
                touched_ingredient_guards[ingredient.id] = (ingredient, prepared_item.ingredient_before_version)

        elif item.target_kind == "food":
            food = prepared_item.food
            assert food is not None
            assert item.actual_quantity is not None
            assert item.unit is not None
            planned_quantity = Decimal("0")
            is_free_text_placeholder = _is_unmatched_free_text_placeholder_for_food(
                food=food,
                shopping=shopping,
                is_free_text_shopping=prepared_item.is_free_text_shopping,
            )
            planned_unit = _resolve_food_planned_unit(
                food=food,
                shopping=shopping,
                is_free_text_shopping=prepared_item.is_free_text_shopping,
            )
            if shopping is not None:
                planned_quantity = Decimal(str(shopping.quantity or 0))

            inventory_item = create_food_inventory_batch(
                db,
                family_id=family_id,
                user_id=user_id,
                food=food,
                quantity=item.actual_quantity,
                unit=item.unit,
                purchase_date=request.intake_date,
                expiry_date=item.expiry_date,
                storage_location=item.storage_location or "",
                status=item.inventory_status or food_batch_status_for_storage(item.storage_location),
                notes=item.notes,
                confirmation_source=InventoryConfirmationSource.SHOPPING_INTAKE,
                confirmed_at=utcnow(),
                record_activity=False,
                already_locked=True,
            )
            inventory_item_id = inventory_item.id
            food_id = food.id
            if item.source_kind == "shopping_item":
                assert shopping is not None
                canonical_food_unit = food_canonical_unit(food)
                if not is_free_text_placeholder or canonical_food_unit:
                    # Validate convertibility (raises structured InventoryIntakeValidationError on mismatch).
                    convert_food_actual_to_planned_unit(
                        food=food,
                        actual_quantity=item.actual_quantity,
                        actual_unit=item.unit,
                        planned_unit=planned_unit,
                        has_active_stock=prepared_item.food_has_active_stock,
                    )
                remaining_value, resulting_unit = _resolve_food_shopping_remainder(
                    food=food,
                    planned_quantity=planned_quantity,
                    planned_unit=planned_unit,
                    actual_quantity=item.actual_quantity,
                    actual_unit=item.unit,
                    is_free_text_placeholder=is_free_text_placeholder,
                )
                if remaining_value is not None:
                    shopping.quantity = remaining_value
                    shopping.done = False
                    result_label = "partial"
                else:
                    shopping.done = True
                    result_label = "stocked"
                if prepared_item.is_free_text_shopping:
                    _bind_free_text_to_food(shopping, food)
                    if is_free_text_placeholder and not canonical_food_unit:
                        shopping.unit = (
                            normalize_unit_label(item.unit)
                            or canonical_food_unit
                            or shopping.unit
                        )
                    elif resulting_unit:
                        shopping.unit = resulting_unit
                elif remaining_value is not None and resulting_unit:
                    shopping.unit = resulting_unit
                shopping.updated_by = user_id
            else:
                result_label = "direct_stocked"

            db.flush()
            record_operation_line(
                db,
                operation=operation,
                sequence=sequence,
                entity_type=InventoryOperationEntityType.INVENTORY_ITEM,
                entity_id=inventory_item.id,
                change_type=InventoryOperationChangeType.CREATE,
                before_snapshot=None,
                after_snapshot=snapshot_inventory_item(inventory_item),
                before_row_version=None,
                after_row_version=inventory_item.row_version,
                change_metadata=(
                    _result_metadata(
                        line_id=item.line_id,
                        source_kind=item.source_kind,
                        shopping_item_id=item.shopping_item_id,
                        result=result_label,
                        remaining_planned_quantity=remaining_value,
                        inventory_item_id=inventory_item_id,
                        food_id=food_id,
                    )
                    if item.source_kind == "direct"
                    else _line_identity_metadata(line_id=item.line_id, source_kind=item.source_kind)
                ),
            )
            sequence += 1
            if (
                prepared_item.food_before_version is not None
                and food.id not in touched_food_guards
            ):
                touched_food_guards[food.id] = (food, prepared_item.food_before_version)

        elif item.action == "fulfill_without_stock":
            assert shopping is not None
            shopping.done = True
            shopping.updated_by = user_id
            result_label = "completed_without_inventory"

        if item.source_kind == "shopping_item":
            assert shopping is not None
            db.flush()
            change_metadata = _result_metadata(
                line_id=item.line_id,
                source_kind=item.source_kind,
                shopping_item_id=shopping.id,
                result=result_label,
                remaining_planned_quantity=remaining_value,
                inventory_item_id=inventory_item_id,
                state_id=state_id,
                food_id=food_id,
            )
            record_operation_line(
                db,
                operation=operation,
                sequence=sequence,
                entity_type=InventoryOperationEntityType.SHOPPING_LIST_ITEM,
                entity_id=shopping.id,
                change_type=InventoryOperationChangeType.UPDATE,
                before_snapshot=prepared_item.shopping_before_snapshot,
                after_snapshot=snapshot_shopping_item(shopping),
                before_row_version=(
                    None
                    if prepared_item.shopping_before_snapshot is None
                    else int(prepared_item.shopping_before_snapshot["row_version"])
                ),
                after_row_version=shopping.row_version,
                change_metadata=change_metadata,
            )
            sequence += 1

        item_results.append(
            InventoryIntakeItemResult(
                line_id=item.line_id,
                source_kind=item.source_kind,
                shopping_item_id=item.shopping_item_id,
                result=result_label,  # pyright: ignore[reportArgumentType]
                remaining_planned_quantity=remaining_value,
                inventory_item_id=inventory_item_id,
                state_id=state_id,
                food_id=food_id,
            )
        )

    for ingredient_id in sorted(touched_ingredient_guards):
        ingredient, before_version = touched_ingredient_guards[ingredient_id]
        record_ingredient_collection_guard(
            db,
            operation=operation,
            sequence=sequence,
            ingredient=ingredient,
            before_row_version=before_version,
            after_row_version=ingredient.row_version,
        )
        sequence += 1

    for food_id in sorted(touched_food_guards):
        food, before_version = touched_food_guards[food_id]
        record_food_collection_guard(
            db,
            operation=operation,
            sequence=sequence,
            food=food,
            before_row_version=before_version,
            after_row_version=food.row_version,
        )
        sequence += 1

    full_completed = sum(
        1
        for item in item_results
        if item.result in {"completed", "stocked", "completed_without_inventory", "direct_stocked"}
    )
    partial_only = sum(1 for item in item_results if item.result == "partial")
    description = f"完成 {full_completed} 项"
    if partial_only:
        description = f"{description}，部分买到 {partial_only} 项"
    summary = InventoryOperationDisplaySummary(
        title=operation_title,
        description=description,
        completed_count=full_completed,
        partial_count=partial_only,
        confirmed_count=full_completed,
        adjusted_count=partial_only,
    )
    operation.summary_json = summary.model_dump(mode="json")
    if operation.applied_at is None:
        operation.applied_at = utcnow()
    if operation.revertible_until is None:
        operation.revertible_until = operation.applied_at + DOMAIN_REVERT_WINDOW
    if operation.status is None:
        operation.status = InventoryOperationStatus.APPLIED

    highlight_count = full_completed + partial_only
    log_activity(
        db,
        family_id=family_id,
        actor_id=user_id,
        action=ActivityAction.UPDATE,
        entity_type="InventoryOperation",
        entity_id=operation.id,
        summary=(
            f"完成了一次库存盘点：{description}"
            if is_reconciliation
            else f"登记了本次购买：{description}"
        ),
        highlight=ActivityHighlight(
            kind=(
                ActivityHighlightKind.INVENTORY
                if is_reconciliation
                else ActivityHighlightKind.SHOPPING
            ),
            summary=(
                f"完成库存盘点并确认 {highlight_count} 项"
                if is_reconciliation
                else f"完成 {highlight_count} 项采购入库"
            ),
        ),
    )
    db.flush()

    revertible_until = _as_aware(operation.revertible_until)
    return InventoryIntakeResult(
        operation_id=operation.id,
        operation_type=operation.operation_type,
        status=operation.status,
        applied_at=_as_aware(operation.applied_at) or operation.applied_at,
        revertible_until=revertible_until or operation.revertible_until,
        can_revert=compute_can_revert(
            operation,
            user_id=user_id,
            user_role=user_role,
            now=utcnow(),
            has_retired_legacy_food_stock=operation_has_retired_legacy_food_stock_line(
                getattr(operation, "lines", ()) or ()
            ),
        ),
        summary=summary,
        items=item_results,
    )
