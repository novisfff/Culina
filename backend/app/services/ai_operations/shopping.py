from __future__ import annotations

from decimal import Decimal
from typing import Any
import unicodedata

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.services.ai_contracts.errors import AIConflictError
from app.core.enums import IngredientQuantityTrackingMode, InventoryOperationEntityType
from app.models.domain import InventoryOperation, InventoryOperationLine, ShoppingListItem
from app.schemas.shopping import CreateShoppingListItemRequest, UpdateShoppingListItemRequest
from app.services.ai_auto_execution.catalog import AUTO_EXECUTION_CATALOG
from app.services.ai_auto_execution.policy_types import ConcurrencyStrategy, DraftExecutionReceipt
from app.services.ai_operations.common import (
    assert_row_version_matches,
    extract_supplied_row_version,
    parse_expected_row_version,
)
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.ingredient_units import quantize_quantity
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    LockedInventoryTargets,
    lock_inventory_targets,
)
from app.services.inventory_versions import InventoryConflictError
from app.services.serializers import serialize_shopping_item
from app.services.shopping_writes import (
    READY_LIKE_FOOD_TYPES,
    ShoppingItemNotFoundError,
    ShoppingTargetNotFoundError,
    ShoppingWriteResult,
    ShoppingWriteValidationError,
    create_or_merge_shopping_item,
    delete_shopping_item as delete_shopping_item_record,
    set_shopping_item_done as set_shopping_item_done_record,
    update_shopping_item as update_shopping_item_record,
    validate_shopping_quantity_and_unit,
)


_SHOPPING_TOP_FIELDS = {"draftType", "schemaVersion", "sourceDraftId"}
_SHOPPING_ITEM_FIELDS = {
    "title",
    "quantity",
    "unit",
    "ingredient_id",
    "food_id",
    "quantity_mode",
    "display_label",
    "reason",
}
_SHOPPING_CREATE_OPERATION_FIELDS = {"operationId", "action", "payload"}
_SHOPPING_MUTATION_OPERATION_FIELDS = {
    "operationId",
    "action",
    "targetId",
    "expectedRowVersion",
    "before",
    "payload",
}


def _shopping_safe_mode(payload: dict[str, Any], *, in_changeset: bool = False) -> str | None:
    if payload.get("draftType") != "shopping_list":
        return None
    max_add_or_restore = (
        100
        if in_changeset
        else AUTO_EXECUTION_CATALOG["shopping_list.safe_write"].limits["add_or_restore_items"]
    )
    max_update = (
        100
        if in_changeset
        else AUTO_EXECUTION_CATALOG["shopping_list.safe_write"].limits["update_items"]
    )
    max_delete = (
        100
        if in_changeset
        else AUTO_EXECUTION_CATALOG["shopping_list.safe_write"].limits["delete_items"]
    )
    if payload.get("schemaVersion") == "shopping_list.v1":
        items = payload.get("items")
        if (
            set(payload) == _SHOPPING_TOP_FIELDS | {"items"}
            and isinstance(items, list)
            and bool(items)
            and len(items) <= max_add_or_restore
            and all(isinstance(item, dict) and set(item) == _SHOPPING_ITEM_FIELDS for item in items)
            and _shopping_create_identities_are_unique(items)
        ):
            return "add"
        return None
    if payload.get("schemaVersion") != "shopping_list_operation.v1":
        return None
    operations = payload.get("operations")
    if (
        set(payload) != _SHOPPING_TOP_FIELDS | {"operations"}
        or not isinstance(operations, list)
        or not operations
        or not all(isinstance(operation, dict) for operation in operations)
    ):
        return None
    actions = {str(operation.get("action") or "") for operation in operations}
    if (
        actions == {"create"}
        and all(
            set(operation) == _SHOPPING_CREATE_OPERATION_FIELDS
            and isinstance(operation.get("payload"), dict)
            and set(operation["payload"]) == _SHOPPING_ITEM_FIELDS
            for operation in operations
        )
        and len(operations) <= max_add_or_restore
        and _shopping_create_identities_are_unique(
            [operation["payload"] for operation in operations]
        )
    ):
        return "add"
    if (
        actions == {"update"}
        and 1 <= len(operations) <= max_update
        and all(
            set(operation) == _SHOPPING_MUTATION_OPERATION_FIELDS
            and isinstance(operation.get("before"), dict)
            and isinstance(operation.get("payload"), dict)
            and set(operation["payload"]) == _SHOPPING_ITEM_FIELDS
            for operation in operations
        )
        and len({str(operation.get("targetId") or "") for operation in operations})
        == len(operations)
    ):
        return "update"
    if (
        actions == {"set_done"}
        and all(
            set(operation) == _SHOPPING_MUTATION_OPERATION_FIELDS
            and isinstance(operation.get("before"), dict)
            and isinstance(operation.get("payload"), dict)
            and set(operation["payload"]) == {"done", "reason"}
            and isinstance(operation["payload"].get("done"), bool)
            and operation["payload"].get("reason") == ""
            for operation in operations
        )
        and len(operations) <= max_add_or_restore
        and len({str(operation.get("targetId") or "") for operation in operations})
        == len(operations)
    ):
        done_flags = {bool(operation["payload"]["done"]) for operation in operations}
        if done_flags == {False}:
            return "restore"
        if done_flags == {True}:
            return "complete"
    if (
        actions == {"delete"}
        and 1 <= len(operations) <= max_delete
        and all(
            set(operation) == _SHOPPING_MUTATION_OPERATION_FIELDS
            and isinstance(operation.get("before"), dict)
            and isinstance(operation.get("payload"), dict)
            and set(operation["payload"]) == {"reason"}
            and isinstance(operation["payload"].get("reason"), str)
            for operation in operations
        )
        and len({str(operation.get("targetId") or "") for operation in operations})
        == len(operations)
    ):
        return "delete"
    return None


def _shopping_create_identities_are_unique(items: list[dict[str, Any]]) -> bool:
    identities: list[str] = []
    for item in items:
        ingredient_id = str(item.get("ingredient_id") or "")
        food_id = str(item.get("food_id") or "")
        if ingredient_id and food_id:
            return False
        if ingredient_id:
            identities.append(f"ing:{ingredient_id}")
        elif food_id:
            identities.append(f"food:{food_id}")
        else:
            title = " ".join(unicodedata.normalize("NFC", str(item.get("title") or "")).split()).casefold()
            if not title:
                return False
            identities.append(f"free:{title}")
    return len(identities) == len(set(identities))


def _shopping_create_result_matches_payload(
    payload: dict[str, Any],
    result: ShoppingWriteResult,
) -> bool:
    item = result.item
    item_mode = getattr(item.quantity_mode, "value", item.quantity_mode)
    if (
        payload.get("ingredient_id") != item.ingredient_id
        or payload.get("food_id") != item.food_id
        or payload.get("quantity_mode") != item_mode
    ):
        return False
    if result.merged:
        if result.before_snapshot is None:
            return False
        if item_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY.value:
            return (
                payload.get("unit") == item.unit
                and payload.get("display_label") == item.display_label
            )
        return True
    if (
        payload.get("title") != item.title
        or payload.get("unit") != item.unit
        or payload.get("display_label") != item.display_label
    ):
        return False
    try:
        raw_qty = payload.get("quantity")
        if raw_qty is None:
            return False
        quantity_matches = quantize_quantity(Decimal(str(raw_qty))) == Decimal(str(item.quantity))
    except Exception:
        return False
    return quantity_matches and (payload.get("reason") or "").strip() == item.reason


def _shopping_add_has_mutation(record: dict[str, Any]) -> bool:
    before = record.get("before")
    if before is None:
        return True
    after = record.get("after")
    if not isinstance(after, dict):
        return False
    return {
        "quantity": after.get("quantity"),
        "unit": after.get("unit"),
        "notes": after.get("notes"),
    } != before


def _translate_target_not_found(exc: ShoppingTargetNotFoundError) -> ValueError:
    message = str(exc)
    if "Ingredient" in message:
        return ValueError("购物清单项目引用了不存在的食材")
    if "Food" in message:
        return ValueError("购物清单项目引用了不存在的食物")
    return ValueError(message)


def _prelock_shopping_batch(
    db: Session,
    *,
    family_id: str,
    item_payloads: list[dict[str, Any]],
    mutation_target_ids: list[str] = (),
) -> LockedInventoryTargets | None:
    ingredient_ids: set[str] = set()
    food_ids: set[str] = set()
    if mutation_target_ids:
        discovered = list(
            db.scalars(
                select(ShoppingListItem).where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.id.in_(mutation_target_ids),
                )
            )
        )
        ingredient_ids.update(item.ingredient_id for item in discovered if item.ingredient_id)
        food_ids.update(item.food_id for item in discovered if item.food_id)
    for item_payload in item_payloads:
        if not isinstance(item_payload, dict):
            continue
        if item_payload.get("ingredient_id"):
            ingredient_ids.add(str(item_payload["ingredient_id"]))
        if item_payload.get("food_id"):
            food_ids.add(str(item_payload["food_id"]))
    if not ingredient_ids and not food_ids and not mutation_target_ids:
        return None
    try:
        return lock_inventory_targets(
            db,
            family_id=family_id,
            ingredient_ids=tuple(sorted(ingredient_ids)),
            food_ids=tuple(sorted(food_ids)),
            shopping_item_ids=tuple(sorted(mutation_target_ids)),
        )
    except InventoryTargetNotFoundError as exc:
        if mutation_target_ids:
            raise AIConflictError("购物项不存在或已被删除") from exc
        raise ValueError(str(exc)) from exc


def execute_shopping_list_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    concurrency_strategy: ConcurrencyStrategy = "entity_version",
    revert_capture: dict[str, Any] | None = None,
    in_changeset: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    if isinstance(payload.get("operations"), list):
        return _apply_shopping_item_operations(
            db,
            family_id=family_id,
            user_id=user_id,
            payload=payload,
            concurrency_strategy=concurrency_strategy,
            revert_capture=revert_capture,
            in_changeset=in_changeset,
        )
    return _create_shopping_items_from_payload(
        db,
        family_id=family_id,
        user_id=user_id,
        payload=payload,
        revert_capture=revert_capture,
        in_changeset=in_changeset,
    )


def _apply_shopping_item_operations(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    concurrency_strategy: ConcurrencyStrategy = "entity_version",
    revert_capture: dict[str, Any] | None = None,
    in_changeset: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    results: list[dict[str, Any]] = []
    entity_ids: list[str] = []
    operations = list(payload.get("operations") or [])
    eligible_mode = _shopping_safe_mode(payload, in_changeset=in_changeset)
    captured_items: list[dict[str, Any]] = []
    mutation_target_ids = sorted(
        {
            str(operation.get("targetId") or "")
            for operation in operations
            if isinstance(operation, dict)
            and str(operation.get("action") or "") != "create"
            and str(operation.get("targetId") or "")
        }
    )
    op_payloads = [
        operation.get("payload")
        for operation in operations
        if isinstance(operation, dict) and isinstance(operation.get("payload"), dict)
    ]
    locked_targets = _prelock_shopping_batch(
        db,
        family_id=family_id,
        item_payloads=op_payloads,
        mutation_target_ids=mutation_target_ids,
    )
    initial_row_versions: dict[str, int] = (
        {
            item_id: int(row.row_version)
            for item_id, row in locked_targets.shopping_items.items()
        }
        if locked_targets is not None
        else {}
    )
    referenced_delete_ids: set[str] = set()
    if eligible_mode == "delete" and mutation_target_ids:
        referenced_delete_ids = {
            str(entity_id)
            for entity_id in db.scalars(
                select(InventoryOperationLine.entity_id)
                .join(
                    InventoryOperation,
                    InventoryOperation.id == InventoryOperationLine.operation_id,
                )
                .where(
                    InventoryOperation.family_id == family_id,
                    InventoryOperationLine.entity_type
                    == InventoryOperationEntityType.SHOPPING_LIST_ITEM,
                    InventoryOperationLine.entity_id.in_(mutation_target_ids),
                )
            )
            if entity_id
        }
    deleted_target_ids: set[str] = set()

    for operation in operations:
        action = str(operation.get("action") or "")
        if action == "create":
            raw_payload = operation.get("payload") or {}
            item_in = CreateShoppingListItemRequest.model_validate(raw_payload)
            try:
                write_result = create_or_merge_shopping_item(
                    db,
                    family_id=family_id,
                    user_id=user_id,
                    payload=item_in,
                    allow_free_text=True,
                    locked_targets=locked_targets,
                    activity_summary=lambda row, merged: (
                        f"AI 合并购物清单 {row.title}" if merged else f"AI 加入购物清单 {row.title}"
                    ),
                )
            except ShoppingTargetNotFoundError as exc:
                raise _translate_target_not_found(exc) from exc
            item = write_result.item
            if eligible_mode == "add" and _shopping_create_result_matches_payload(raw_payload, write_result):
                captured_items.append(
                    _shopping_revert_item(
                        item,
                        before=write_result.before_snapshot if write_result.merged else None,
                        mode="add",
                    )
                )
            elif eligible_mode == "add":
                eligible_mode = None
                captured_items.clear()
            results.append(
                {
                    "operationId": operation.get("operationId"),
                    "action": "create",
                    "item": serialize_shopping_item(item),
                }
            )
            entity_ids.append(item.id)
            continue

        target_id = str(operation.get("targetId") or "")
        if target_id in deleted_target_ids:
            raise AIConflictError("购物项不存在或已被删除")
        relaxed_concurrency = (
            action == "update" and concurrency_strategy == "field_patch"
        ) or (
            action == "set_done"
            and concurrency_strategy == "idempotent_set"
            and bool((operation.get("payload") or {}).get("done")) is False
        )
        expected_row_version = (
            None
            if relaxed_concurrency
            else parse_expected_row_version(
                extract_supplied_row_version(
                    operation, "expectedRowVersion", "expected_row_version"
                )
            )
        )

        def _check_row_version(row: ShoppingListItem) -> None:
            if expected_row_version is not None:
                assert_row_version_matches(
                    actual=initial_row_versions.get(row.id, row.row_version),
                    expected=expected_row_version,
                    label=f"购物项 {row.title}",
                )

        if action == "delete":
            delete_before_snapshot: dict[str, Any] | None = None

            def _check_before_delete(row: ShoppingListItem) -> None:
                nonlocal delete_before_snapshot
                _check_row_version(row)
                if (
                    eligible_mode == "delete"
                    and not row.done
                    and not (row.ingredient_id and row.food_id)
                    and row.id not in referenced_delete_ids
                    and _shopping_delete_row_is_revertible(row, locked_targets=locked_targets)
                ):
                    delete_before_snapshot = _shopping_delete_snapshot(row)

            try:
                snapshot = delete_shopping_item_record(
                    db,
                    family_id=family_id,
                    user_id=user_id,
                    item_id=target_id,
                    before_delete_check=_check_before_delete,
                    locked_targets=locked_targets,
                    activity_summary=lambda row: f"AI 删除购物项 {row.title}",
                )
            except ShoppingItemNotFoundError as exc:
                raise AIConflictError("购物项不存在或已被删除") from exc
            except InventoryConflictError as exc:
                if exc.code in {"food_archived", "ingredient_archived"} and str(exc):
                    raise AIConflictError(str(exc)) from exc
                raise AIConflictError("购物项已被其他修改更新，请刷新后重试") from exc
            except StaleDataError as exc:
                raise AIConflictError("购物项已被其他修改更新，请刷新后重试") from exc
            if eligible_mode == "delete":
                if delete_before_snapshot is not None:
                    captured_items.append(
                        {
                            "shopping_item_id": target_id,
                            "before": delete_before_snapshot,
                            "after": None,
                            "after_row_version": 0,
                        }
                    )
                else:
                    eligible_mode = None
                    captured_items.clear()
            deleted_target_ids.add(target_id)
            results.append({"operationId": operation.get("operationId"), "action": "delete", "item": snapshot})
            entity_ids.append(target_id)
            continue

        if action == "set_done":
            done = bool((operation.get("payload") or {}).get("done"))
            before_sync_state: tuple[Any, Decimal, str, str | None] | None = None

            def _check_before_set_done(row: ShoppingListItem) -> None:
                nonlocal before_sync_state
                _check_row_version(row)
                if done and (row.ingredient_id is not None or row.food_id is not None):
                    raise AIConflictError(
                        "完成采购并入库请改由 inventory_analysis 处理，使用统一入库草稿同时更新购物状态和库存"
                    )
                if relaxed_concurrency:
                    if bool(row.done) is done or (row.ingredient_id and row.food_id):
                        raise AIConflictError("购物项已被其他修改更新，请刷新后重试")
                before_sync_state = (
                    row.quantity_mode,
                    Decimal(str(row.quantity)),
                    row.unit,
                    row.display_label,
                )

            try:
                item, before_done = set_shopping_item_done_record(
                    db,
                    family_id=family_id,
                    user_id=user_id,
                    item_id=target_id,
                    done=done,
                    before_update_check=_check_before_set_done,
                    locked_targets=locked_targets,
                    activity_summary=lambda row: f"AI {'完成' if row.done else '恢复'}购物项 {row.title}",
                )
            except ShoppingItemNotFoundError as exc:
                raise AIConflictError("购物项不存在或已被删除") from exc
            except InventoryConflictError as exc:
                if exc.code in {"food_archived", "ingredient_archived"} and str(exc):
                    raise AIConflictError(str(exc)) from exc
                raise AIConflictError("购物项已被其他修改更新，请刷新后重试") from exc
            except StaleDataError as exc:
                raise AIConflictError("购物项已被其他修改更新，请刷新后重试") from exc
            after_sync_state = (
                item.quantity_mode,
                Decimal(str(item.quantity)),
                item.unit,
                item.display_label,
            )
            resynced_fields = before_sync_state is not None and after_sync_state != before_sync_state
            if resynced_fields and relaxed_concurrency:
                raise AIConflictError("食材计量模式已变更，请刷新后重试")
            if eligible_mode == "restore":
                if (
                    not resynced_fields
                    and not (item.ingredient_id and item.food_id)
                    and before_done
                    and not done
                ):
                    captured_items.append(
                        _shopping_revert_item(item, before={"done": True}, mode="restore")
                    )
                else:
                    eligible_mode = None
                    captured_items.clear()
            elif eligible_mode == "complete":
                if (
                    not resynced_fields
                    and item.ingredient_id is None
                    and item.food_id is None
                    and item.quantity_mode == IngredientQuantityTrackingMode.TRACK_QUANTITY
                    and item.display_label is None
                    and not before_done
                    and done
                ):
                    captured_items.append(
                        _shopping_revert_item(item, before={"done": False}, mode="complete")
                    )
                else:
                    eligible_mode = None
                    captured_items.clear()
            results.append(
                {
                    "operationId": operation.get("operationId"),
                    "action": "set_done",
                    "item": serialize_shopping_item(item),
                }
            )
            entity_ids.append(item.id)
            continue

        if locked_targets is None or target_id not in locked_targets.shopping_items:
            raise AIConflictError("购物项不存在或已被删除")
        existing_item = locked_targets.shopping_items[target_id]
        before_identity = (
            existing_item.ingredient_id,
            existing_item.food_id,
            existing_item.title,
            existing_item.quantity_mode,
            existing_item.display_label,
        )
        before = _shopping_safe_values(existing_item)
        raw_update = dict(operation.get("payload") or {})
        if existing_item.done and (
            raw_update.get("ingredient_id") is not None
            or raw_update.get("food_id") is not None
        ) and existing_item.ingredient_id is None and existing_item.food_id is None:
            raise AIConflictError(
                "完成采购并入库请改由 inventory_analysis 处理，使用统一入库草稿同时更新购物状态和库存"
            )
        if relaxed_concurrency:
            if existing_item.done:
                raise AIConflictError("购物项已完成，请刷新后重试")
            existing_mode = getattr(existing_item.quantity_mode, "value", existing_item.quantity_mode)
            raw_mode = getattr(raw_update.get("quantity_mode"), "value", raw_update.get("quantity_mode"))
            if (
                existing_item.ingredient_id != raw_update.get("ingredient_id")
                or existing_item.food_id != raw_update.get("food_id")
                or existing_item.title != raw_update.get("title")
                or existing_mode != raw_mode
                or existing_item.display_label != raw_update.get("display_label")
            ):
                raise AIConflictError("购物项内容已被其他修改更新，请刷新后重试")
        item_in = UpdateShoppingListItemRequest.model_validate(
            {
                **raw_update,
                "expected_row_version": int(existing_item.row_version),
            }
        )
        try:
            item = update_shopping_item_record(
                db,
                family_id=family_id,
                user_id=user_id,
                item_id=target_id,
                payload=item_in,
                expected_row_version=None,
                before_update_check=_check_row_version,
                allow_free_text=True,
                locked_targets=locked_targets,
                activity_summary=lambda row: f"AI 更新购物项 {row.title}",
            )
        except ShoppingItemNotFoundError as exc:
            raise AIConflictError("购物项不存在或已被删除") from exc
        except InventoryConflictError as exc:
            if exc.code in {"food_archived", "ingredient_archived"} and str(exc):
                raise AIConflictError(str(exc)) from exc
            raise AIConflictError("购物项已被其他修改更新，请刷新后重试") from exc
        except StaleDataError as exc:
            raise AIConflictError("购物项已被其他修改更新，请刷新后重试") from exc
        except ShoppingTargetNotFoundError as exc:
            raise _translate_target_not_found(exc) from exc

        after_identity = (
            item.ingredient_id,
            item.food_id,
            item.title,
            item.quantity_mode,
            item.display_label,
        )
        if relaxed_concurrency and (
            item.done
            or after_identity != before_identity
            or _shopping_safe_values(item) == before
        ):
            raise AIConflictError("购物项已被其他修改更新，请刷新后重试")
        if eligible_mode == "update":
            if (
                not (item.ingredient_id and item.food_id)
                and after_identity == before_identity
                and not item.done
                and _shopping_safe_values(item) != before
            ):
                captured_items.append(_shopping_revert_item(item, before=before, mode="update"))
            else:
                eligible_mode = None
                captured_items.clear()
        results.append(
            {
                "operationId": operation.get("operationId"),
                "action": "update",
                "item": serialize_shopping_item(item),
            }
        )
        entity_ids.append(item.id)

    if (
        revert_capture is not None
        and eligible_mode
        and len(captured_items) == len(operations)
        and len({record["shopping_item_id"] for record in captured_items}) == len(captured_items)
    ):
        revert_items = (
            [record for record in captured_items if _shopping_add_has_mutation(record)]
            if eligible_mode == "add"
            else captured_items
        )
        if revert_items:
            revert_capture.update(
                {
                    "schema_version": 1,
                    "mode": eligible_mode,
                    "items": sorted(revert_items, key=lambda record: record["shopping_item_id"]),
                }
            )
    return {"operations": results}, list(dict.fromkeys(entity_ids))


def _create_shopping_items_from_payload(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    revert_capture: dict[str, Any] | None = None,
    in_changeset: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    item_payloads = list(payload.get("items") or [])
    eligible_mode = _shopping_safe_mode(payload, in_changeset=in_changeset)
    locked_targets = _prelock_shopping_batch(
        db,
        family_id=family_id,
        item_payloads=[item for item in item_payloads if isinstance(item, dict)],
    )
    write_results: list[ShoppingWriteResult] = []
    for item_payload in item_payloads:
        item_in = CreateShoppingListItemRequest.model_validate(item_payload)
        try:
            write_result = create_or_merge_shopping_item(
                db,
                family_id=family_id,
                user_id=user_id,
                payload=item_in,
                allow_free_text=True,
                locked_targets=locked_targets,
                activity_summary=lambda row, merged: (
                    f"AI 合并购物清单 {row.title}" if merged else f"AI 加入购物清单 {row.title}"
                ),
            )
        except ShoppingTargetNotFoundError as exc:
            raise _translate_target_not_found(exc) from exc
        write_results.append(write_result)

    captured_add_items = [
        _shopping_revert_item(
            write_result.item,
            before=write_result.before_snapshot if write_result.merged else None,
            mode="add",
        )
        for write_result in sorted(write_results, key=lambda res: res.item.id)
    ]
    mutated_add_items = [
        record for record in captured_add_items if _shopping_add_has_mutation(record)
    ]
    eligible = (
        eligible_mode == "add"
        and len(item_payloads) == len(write_results)
        and all(
            _shopping_create_result_matches_payload(item_payload, write_result)
            for item_payload, write_result in zip(item_payloads, write_results, strict=True)
        )
        and len({write_result.item.id for write_result in write_results}) == len(write_results)
        and bool(mutated_add_items)
    )
    if revert_capture is not None and write_results and eligible:
        revert_capture.update(
            {
                "schema_version": 1,
                "mode": "add",
                "items": mutated_add_items,
            }
        )
    unique_items = list(
        {write_result.item.id: write_result.item for write_result in write_results}.values()
    )
    return (
        {"items": [serialize_shopping_item(item) for item in unique_items]},
        [item.id for item in unique_items],
    )


def _shopping_safe_values(item: ShoppingListItem) -> dict[str, Any]:
    return {
        "quantity": float(item.quantity),
        "unit": item.unit,
        "notes": item.reason,
    }


def _shopping_delete_row_is_revertible(
    row: ShoppingListItem,
    *,
    locked_targets: LockedInventoryTargets | None,
) -> bool:
    if (
        not isinstance(row.title, str)
        or not row.title.strip()
        or not isinstance(row.unit, str)
        or not row.unit.strip()
        or not isinstance(row.reason, str)
        or Decimal(str(row.quantity)) <= 0
    ):
        return False
    mode = (
        row.quantity_mode
        if isinstance(row.quantity_mode, IngredientQuantityTrackingMode)
        else IngredientQuantityTrackingMode(str(row.quantity_mode))
    )
    if row.ingredient_id is not None:
        ingredient = (
            locked_targets.ingredients.get(row.ingredient_id)
            if locked_targets is not None
            else None
        )
        if ingredient is None or ingredient.archived_at is not None:
            return False
        if ingredient.quantity_tracking_mode != mode:
            return False
        if mode == IngredientQuantityTrackingMode.TRACK_QUANTITY:
            try:
                validate_shopping_quantity_and_unit(
                    ingredient=ingredient,
                    food=None,
                    quantity=row.quantity,
                    unit=row.unit,
                    quantity_mode=mode,
                )
            except ShoppingWriteValidationError:
                return False
        return True
    if row.food_id is not None:
        food = (
            locked_targets.foods.get(row.food_id)
            if locked_targets is not None
            else None
        )
        food_type = (
            food.type.value
            if (food is not None and hasattr(food.type, "value"))
            else (str(food.type) if food is not None else "")
        )
        if (
            food is None
            or food.archived_at is not None
            or food_type not in READY_LIKE_FOOD_TYPES
            or mode != IngredientQuantityTrackingMode.TRACK_QUANTITY
        ):
            return False
        try:
            validate_shopping_quantity_and_unit(
                ingredient=None,
                food=food,
                quantity=row.quantity,
                unit=row.unit,
                quantity_mode=mode,
            )
        except ShoppingWriteValidationError:
            return False
        return True
    if mode != IngredientQuantityTrackingMode.TRACK_QUANTITY:
        return False
    try:
        validate_shopping_quantity_and_unit(
            ingredient=None,
            food=None,
            quantity=row.quantity,
            unit=row.unit,
            quantity_mode=mode,
        )
    except ShoppingWriteValidationError:
        return False
    return True


def _shopping_delete_snapshot(item: ShoppingListItem) -> dict[str, Any]:
    return {
        "ingredient_id": item.ingredient_id,
        "food_id": item.food_id,
        "title": item.title,
        "quantity": str(Decimal(str(item.quantity))),
        "unit": item.unit,
        "quantity_mode": (
            item.quantity_mode.value
            if hasattr(item.quantity_mode, "value")
            else str(item.quantity_mode)
        ),
        "display_label": item.display_label,
        "reason": item.reason,
        "done": bool(item.done),
        "created_by": item.created_by,
        "created_at": item.created_at.isoformat() if item.created_at is not None else None,
    }


def _shopping_revert_item(
    item: ShoppingListItem,
    *,
    before: dict[str, Any] | None,
    mode: str,
) -> dict[str, Any]:
    if mode == "restore":
        after: dict[str, Any] = {"done": False}
    elif mode == "complete":
        after = {"done": True}
    else:
        after = _shopping_safe_values(item)
        if mode == "add":
            after["done"] = False
    return {
        "shopping_item_id": item.id,
        "before": before,
        "after": after,
        "after_row_version": int(item.row_version),
    }


def execute_shopping_list_draft_receipt(context: DraftExecuteContext) -> DraftExecutionReceipt:
    revert_context: dict[str, Any] = {}
    in_changeset = bool(context.changeset_id)
    business_entity, entity_ids = execute_shopping_list_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=context.payload,
        concurrency_strategy=context.concurrency_strategy,
        revert_capture=revert_context,
        in_changeset=in_changeset,
    )
    eligible = _shopping_safe_mode(context.payload, in_changeset=in_changeset) is not None and bool(revert_context)
    return DraftExecutionReceipt(
        business_entity=business_entity,
        entity_ids=tuple(sorted(entity_ids)),
        cache_scopes=("shopping_list", "ai_conversation"),
        revert_adapter_key="shopping_list.safe_write.v1" if eligible else None,
        revert_context=revert_context if eligible else None,
    )
