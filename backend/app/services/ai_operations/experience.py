from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import InventoryTargetType
from app.core.utils import utcnow
from app.models.domain import (
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AITaskDraft,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
)
from app.services.clock import today_for_family
from app.services.food_inventory import (
    food_canonical_storage,
    food_canonical_unit,
    is_food_stock_managed,
)
from app.services.inventory_operations import require_inventory_item
from app.services.inventory_usage import remaining_quantity, tracks_quantity
from app.services.serializers import serialize_ai_approval_request, serialize_ai_task_draft
from app.services.ai_timeline import AITimelineService

CreateDraftApproval = Callable[..., tuple[AITaskDraft, AIApprovalRequest]]


def build_batch_backed_quick_operation(
    *,
    item: InventoryItem,
    matched_item: dict[str, Any],
    action: str,
    family_id: str,
) -> dict[str, Any]:
    del family_id
    available = max(remaining_quantity(item), Decimal("0"))
    if available <= 0:
        raise ValueError("该库存批次已无剩余数量")
    quantity = Decimal("1") if action != "dispose" else available
    if action == "consume":
        quantity = min(quantity, available)
    resolved_unit = item.unit or str(matched_item.get("unit") or "").strip()
    if item.target_type == InventoryTargetType.FOOD.value and item.food_id:
        return {
            "action": action,
            "targetType": "food",
            "foodId": item.food_id,
            "inventoryItemId": item.id,
            "quantity": float(quantity),
            "unit": resolved_unit,
            "reason": "用户从库存卡发起销毁" if action == "dispose" else "",
        }
    return {
        "action": action,
        "targetType": "ingredient",
        "ingredientId": item.ingredient_id,
        "inventoryItemId": item.id,
        "quantity": float(quantity),
        "unit": resolved_unit,
        "reason": "用户从库存卡发起销毁" if action == "dispose" else "",
    }


def record_recommendation_selection_for_card(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    message_id: str,
    part_id: str,
    card_id: str,
    entity_id: str,
    food_plan_item_id: str,
) -> AIMessage:
    # Discover conversation/run IDs via lock-free scalar projection so we do not
    # populate the identity map with a stale AIMessage or lock FoodPlanItem
    # ahead of the global ``AIAgentRun(S) -> AIConversation(X) -> AIMessage(X)``
    # timeline lock order.
    message_scope = db.execute(
        select(AIMessage.conversation_id, AIMessage.run_id).where(
            AIMessage.id == message_id,
            AIMessage.family_id == family_id,
        )
    ).first()
    if message_scope is None:
        raise LookupError("AI 消息不存在")
    conversation_id, run_id = message_scope[0], message_scope[1]

    selection: dict[str, Any] | None = None
    selected_plan_item_id: str | None = None

    def apply_selection(current_part: dict[str, Any] | None) -> dict[str, Any]:
        nonlocal selection, selected_plan_item_id
        # Lock FoodPlanItem AFTER AIAgentRun(S) -> AIConversation(X) -> AIMessage(X)
        # to obey global lock order and compute against the fresh locked part.
        plan_item = db.scalar(
            select(FoodPlanItem)
            .where(FoodPlanItem.id == food_plan_item_id, FoodPlanItem.family_id == family_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if plan_item is None:
            raise LookupError("菜单计划不存在")

        if not isinstance(current_part, dict) or not isinstance(current_part.get("card"), dict):
            raise ValueError("推荐卡片中没有找到对应食物")
        card = dict(current_part["card"])
        effective_card_id = (
            card.get("id") if isinstance(card.get("id"), str) and card["id"].strip() else f"{part_id}-card"
        )
        if effective_card_id != card_id or card.get("type") != "today_recommendation":
            raise ValueError("推荐卡片中没有找到对应食物")
        card["id"] = effective_card_id
        if not isinstance(card.get("title"), str) or not card["title"].strip():
            card["title"] = "今日吃什么"
        data = dict(card.get("data") or {})
        recommendations = []
        matched = False
        selected_name = ""
        meal_type_value = (
            plan_item.meal_type.value if hasattr(plan_item.meal_type, "value") else str(plan_item.meal_type)
        )
        for item in data.get("recommendations") or []:
            if not isinstance(item, dict) or str(item.get("entityId") or "") != entity_id:
                recommendations.append(item)
                continue
            if str(item.get("foodId") or "") != plan_item.food_id:
                raise ValueError("推荐食物与菜单计划不一致")
            selected_name = str(item.get("name") or (plan_item.food.name if plan_item.food else "推荐食物"))
            recommendations.append(
                {
                    **item,
                    "planSelection": {
                        "foodPlanItemId": plan_item.id,
                        "foodId": plan_item.food_id,
                        "name": selected_name,
                        "planDate": plan_item.plan_date.isoformat(),
                        "mealType": meal_type_value,
                        "selectedAt": utcnow().isoformat(),
                        "selectedBy": user_id,
                    },
                }
            )
            matched = True
        if not matched:
            raise ValueError("推荐卡片中没有找到对应食物")
        data["recommendations"] = recommendations
        selected_plan_item_id = plan_item.id
        selection = {
            "messageId": message_id,
            "cardId": card_id,
            "entityId": entity_id,
            "foodPlanItemId": plan_item.id,
            "foodId": plan_item.food_id,
            "name": selected_name,
            "planDate": plan_item.plan_date.isoformat(),
            "mealType": meal_type_value,
        }
        return {**current_part, "card": {**card, "data": data}}

    timeline = AITimelineService(db)
    part_mutation = timeline.update_part(
        family_id=family_id,
        conversation_id=conversation_id,
        message_id=message_id,
        run_id=run_id,
        part_id=part_id,
        updater=apply_selection,
        created_by=user_id,
        # Selecting a recommendation is an explicit user mutation on an
        # already completed assistant message, not a new model output.
        allow_after_terminal=True,
    )
    if selection is None or selected_plan_item_id is None:
        raise ValueError("推荐卡片中没有找到对应食物")

    def merge_selection(metadata: dict[str, Any]) -> dict[str, Any]:
        next_metadata = dict(metadata)
        existing_selections = [
            item
            for item in next_metadata.get("recommendationSelections") or []
            if isinstance(item, dict) and item.get("foodPlanItemId") != selected_plan_item_id
        ]
        next_metadata["recommendationSelections"] = [*existing_selections, selection]
        return next_metadata

    mutation = timeline.update_message_metadata(
        family_id=family_id,
        conversation_id=conversation_id,
        message_id=message_id,
        run_id=run_id,
        updater=merge_selection,
        created_by=user_id,
        allow_after_terminal=True,
    )
    message = mutation.message or part_mutation.message
    if message is None:
        raise LookupError("AI 消息不存在")

    conversation = db.scalar(
        select(AIConversation)
        .where(AIConversation.id == message.conversation_id, AIConversation.family_id == family_id)
        .execution_options(populate_existing=True)
    )
    if conversation is None:
        raise LookupError("会话不存在")
    context = dict(conversation.context or {})
    context_selections = [
        item
        for item in context.get("recommendationSelections") or []
        if isinstance(item, dict) and item.get("foodPlanItemId") != selected_plan_item_id
    ]
    context["recommendationSelections"] = [*context_selections[-9:], selection]
    conversation.context = context
    conversation.last_message_at = utcnow()
    db.flush()
    return message


def create_inventory_quick_draft_from_card(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    message_id: str,
    part_id: str,
    card_id: str,
    item_id: str,
    action: str,
    create_draft_approval: CreateDraftApproval,
) -> AIMessage:
    message = db.scalar(
        select(AIMessage).where(AIMessage.id == message_id, AIMessage.family_id == family_id)
    )
    if message is None:
        raise LookupError("AI 消息不存在")
    matched_item: dict[str, Any] | None = None
    effective_card_id = ""
    for part in message.parts or []:
        if part.get("id") != part_id or not isinstance(part.get("card"), dict):
            continue
        card = part["card"]
        effective_card_id = (
            str(card.get("id"))
            if isinstance(card.get("id"), str) and str(card.get("id")).strip()
            else f"{part_id}-card"
        )
        if effective_card_id != card_id or card.get("type") != "inventory_summary":
            continue
        for item in (card.get("data") or {}).get("items") or []:
            if isinstance(item, dict) and str(item.get("id") or "") == item_id:
                matched_item = item
                break
    if matched_item is None:
        raise ValueError("库存卡片中没有找到对应批次")
    if action not in {"restock", "consume", "dispose"}:
        raise ValueError("不支持的库存操作")

    if action == "restock":
        source_type = matched_item.get("sourceType")
        if source_type == "food":
            food_id = str(matched_item.get("foodId") or "").strip()
            if not food_id:
                raise ValueError("该卡片项目不支持此库存操作")
            food = db.scalar(
                select(Food).where(
                    Food.family_id == family_id,
                    Food.id == food_id,
                )
            )
            if food is None or not is_food_stock_managed(food):
                raise ValueError("食物不存在或不支持库存操作")
            canonical_unit = food_canonical_unit(food) or str(matched_item.get("unit") or "").strip() or "份"
            storage = food_canonical_storage(food) or str(matched_item.get("storageLocation") or "").strip() or "冷藏"
            intake_payload = {
                "draftType": "inventory_intake",
                "schemaVersion": "inventory_intake.v1",
                "sourceType": "manual_text",
                "sourceReference": {
                    "messageId": message.id,
                    "partId": part_id,
                    "cardId": effective_card_id,
                    "itemId": item_id,
                },
                "intakeDate": today_for_family(family_id).isoformat(),
                "intakeDateSource": "family_today",
                "items": [
                    {
                        "lineId": f"card:{item_id}",
                        "sourceLineId": item_id,
                        "sourceText": food.name,
                        "sourceKind": "direct",
                        "action": "stock_only",
                        "targetKind": "food",
                        "targetId": food.id,
                        "enteredQuantity": "1",
                        "enteredUnit": canonical_unit,
                        "inventoryStatus": "fresh",
                        "storageLocation": storage,
                        "notes": "",
                    }
                ],
                "ignoredItems": [],
            }
            draft_payload = {
                "draft_type": "inventory_intake",
                "schema_version": "inventory_intake.v1",
                "payload": intake_payload,
            }
            metadata_extra = {
                "action": action,
                "foodId": food.id,
                "inventoryItemId": matched_item.get("inventoryItemId"),
            }
        else:
            ingredient_id = str(matched_item.get("ingredientId") or "").strip()
            if not ingredient_id or source_type != "ingredient":
                raise ValueError("该卡片项目不支持此库存操作")
            ingredient = db.scalar(
                select(Ingredient).where(
                    Ingredient.family_id == family_id,
                    Ingredient.id == ingredient_id,
                )
            )
            if ingredient is None:
                raise ValueError("食材不存在或不属于当前家庭")
            is_exact = tracks_quantity(ingredient)
            intake_payload = {
                "draftType": "inventory_intake",
                "schemaVersion": "inventory_intake.v1",
                "sourceType": "manual_text",
                "sourceReference": {
                    "messageId": message.id,
                    "partId": part_id,
                    "cardId": effective_card_id,
                    "itemId": item_id,
                },
                "intakeDate": today_for_family(family_id).isoformat(),
                "intakeDateSource": "family_today",
                "items": [
                    {
                        "lineId": f"card:{item_id}",
                        "sourceLineId": item_id,
                        "sourceText": ingredient.name,
                        "sourceKind": "direct",
                        "action": "stock_only",
                        "targetKind": "exact_ingredient" if is_exact else "presence_ingredient",
                        "targetId": ingredient.id,
                        "enteredQuantity": "1" if is_exact else None,
                        "enteredUnit": ingredient.default_unit if is_exact else None,
                        "inventoryStatus": "fresh",
                        "storageLocation": ingredient.default_storage,
                        "notes": "",
                    }
                ],
                "ignoredItems": [],
            }
            draft_payload = {
                "draft_type": "inventory_intake",
                "schema_version": "inventory_intake.v1",
                "payload": intake_payload,
            }
            metadata_extra = {
                "action": action,
                "ingredientId": ingredient.id,
                "inventoryItemId": matched_item.get("inventoryItemId"),
            }
    else:
        inventory_item_id = str(matched_item.get("inventoryItemId") or "").strip()
        if not inventory_item_id:
            raise ValueError("该卡片项目不支持此库存操作")
        inventory_item = require_inventory_item(
            db,
            family_id=family_id,
            inventory_item_id=inventory_item_id,
        )
        raw_operation = build_batch_backed_quick_operation(
            item=inventory_item,
            matched_item=matched_item,
            action=action,
            family_id=family_id,
        )
        draft_payload = {
            "draft_type": "inventory_operation",
            "schema_version": "inventory_operation.v1",
            "payload": {
                "draftType": "inventory_operation",
                "schemaVersion": "inventory_operation.v1",
                "operations": [raw_operation],
                "source": {
                    "messageId": message.id,
                    "partId": part_id,
                    "cardId": effective_card_id,
                    "itemId": item_id,
                    "action": action,
                },
            },
        }
        metadata_extra = {
            "action": action,
            **(
                {"foodId": raw_operation["foodId"]}
                if raw_operation.get("targetType") == "food"
                else {"ingredientId": raw_operation["ingredientId"]}
            ),
            "inventoryItemId": raw_operation.get("inventoryItemId"),
        }

    draft, approval = create_draft_approval(
        family_id=family_id,
        user_id=user_id,
        conversation_id=message.conversation_id,
        message_id=message.id,
        run_id=message.run_id,
        draft_payload=draft_payload,
    )
    timeline = AITimelineService(db)
    timeline.append_part(
        family_id=message.family_id,
        conversation_id=message.conversation_id,
        message_id=message.id,
        run_id=message.run_id,
        part={
            "id": f"draft-part-{draft.id}",
            "type": "draft",
            "draft": jsonable_encoder(serialize_ai_task_draft(draft)),
        },
        created_by=user_id,
        allow_after_terminal=True,
    )
    mutation = timeline.append_part(
        family_id=message.family_id,
        conversation_id=message.conversation_id,
        message_id=message.id,
        run_id=message.run_id,
        part={
            "id": f"approval-part-{approval.id}",
            "type": "approval_request",
            "approval": jsonable_encoder(serialize_ai_approval_request(approval)),
        },
        created_by=user_id,
        allow_after_terminal=True,
    )

    def merge_inventory_draft(metadata: dict[str, Any]) -> dict[str, Any]:
        next_metadata = dict(metadata)
        next_metadata["lastInventoryDraft"] = {
            "draftId": draft.id,
            "approvalId": approval.id,
            **metadata_extra,
        }
        return next_metadata

    mutation = timeline.update_message_metadata(
        family_id=message.family_id,
        conversation_id=message.conversation_id,
        message_id=message.id,
        run_id=message.run_id,
        updater=merge_inventory_draft,
        created_by=user_id,
        allow_after_terminal=True,
    )
    message = mutation.message or message
    db.flush()
    return message
