from __future__ import annotations

from app.services.ai_auto_execution.policy_types import AICacheScope, DraftExecutionReceipt
from app.services.ai_operations.draft_specs.common import _spec
from app.services.ai_operations.inventory import refresh_inventory_intake_result_card
from app.services.ai_operations.inventory_intake import (
    execute_inventory_intake_draft,
    is_pure_inventory_intake_payload,
    normalize_inventory_intake_draft,
    validate_inventory_intake_approval_value,
)
from app.services.ai_operations.registry_types import (
    DraftExecuteContext,
    DraftOperationSpec,
    DraftPostExecuteContext,
    DraftResultMetadata,
)


def _execute(context: DraftExecuteContext) -> DraftExecutionReceipt:
    business_entity, entity_ids = execute_inventory_intake_draft(context)
    items = [item for item in business_entity.get("items") or [] if isinstance(item, dict)]
    scopes: list[AICacheScope] = []
    if any(item.get("food_id") for item in items):
        scopes.append("food")
    if any(item.get("shopping_item_id") for item in items):
        scopes.append("shopping_list")
    scopes.extend(("inventory", "ai_conversation"))
    pure_inventory = is_pure_inventory_intake_payload(context.payload)
    inventory_operation_id = business_entity.get("operation_id")
    return DraftExecutionReceipt(
        business_entity=business_entity,
        entity_ids=tuple(sorted(entity_ids)),
        cache_scopes=tuple(scopes),
        revert_adapter_key=(
            "inventory.operation_ref.v1" if pure_inventory and inventory_operation_id else None
        ),
        revert_context=(
            {
                "schema_version": 1,
                "inventory_operation_id": inventory_operation_id,
            }
            if pure_inventory and inventory_operation_id
            else None
        ),
    )


def _preview(payload: dict) -> str:
    items = payload.get("items") or []
    ignored = payload.get("ignoredItems") or []
    executable = [
        item
        for item in items
        if isinstance(item, dict) and str(item.get("action") or "") != "skip"
    ]
    suffix = f" · {len(ignored)} 项已忽略" if ignored else ""
    return f"{len(executable)} 项统一入库{suffix}"


def _after_inventory_intake_success(context: DraftPostExecuteContext) -> None:
    if not context.persist_message_result:
        return
    refresh_inventory_intake_result_card(
        context.db,
        family_id=context.family_id,
        message_id=context.message_id,
        result=context.business_entity,
        user_id=context.user_id,
    )


def inventory_intake_operation_specs() -> list[DraftOperationSpec]:
    return [
        _spec(
            "inventory_intake",
            normalize=normalize_inventory_intake_draft,
            execute=_execute,
            after_success=_after_inventory_intake_success,
            preview_summary=_preview,
            validate_approval_value=validate_inventory_intake_approval_value,
            result_metadata=DraftResultMetadata(
                workspace_label="库存",
                count_noun="项入库",
                fallback_label="统一入库",
                default_action="inventory_intake",
                action_labels={
                    "stock_and_fulfill": "入库并完成采购项",
                    "fulfill_without_stock": "仅完成采购项",
                    "stock_only": "直接入库",
                },
                recovery_hint="请按冲突行刷新真实采购项和库存目标后重新生成整份草稿；本次不会部分提交。",
            ),
        )
    ]
