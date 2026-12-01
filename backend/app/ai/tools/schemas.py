from __future__ import annotations

from typing import Any


EMPTY_INPUT: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
MEAL_TYPE_VALUES = ["breakfast", "lunch", "dinner", "snack"]
FOOD_TYPE_VALUES = ["selfMade", "takeout", "diningOut", "readyMade", "instant", "packaged"]
INVENTORY_STATUS_VALUES = ["fresh", "opened", "frozen", "expiring"]
OPERATION_ACTION_VALUES = ["create", "update", "delete"]
MEAL_PLAN_OPERATION_ACTION_VALUES = ["create", "update", "set_status", "delete"]
SHOPPING_OPERATION_ACTION_VALUES = ["create", "update", "set_done", "delete"]

INTENT_CLARITY_MODEL_DESCRIPTION = """
只选择一个档位，不生成置信度：
- explicit_complete：当前用户明确要求该操作，并直接给出唯一目标和全部关键值。
- explicit_context_resolved：当前用户明确要求该操作；只有唯一目标/指代来自当前 UI、本轮 Tool 结果或可信 Artifact，且没有关键默认值。
- explicit_incomplete：用户要求了操作，但关键值或目标缺失、歧义、冲突或依赖默认值。
- inferred：用户没有直接要求写入；事实陈述、称赞或可能的未来打算都不是操作指令。
resolutionSources 的 referenceId 必须使用可信来源提供的原始 ID：Tool 结果中的 `_intentEvidenceSource.referenceId`（不能填写工具名），kind 同步照抄；用户在 human.request_input 中选择的候选使用恢复后提供的 `human.input_result` artifact id，且只能引用实际选中的 option。
收藏 Food 时，用户消息同时证明动作和收藏方向，sourceQuotes.fields 必须覆盖 `["action", "payload.favorite"]`；候选/详情来源只用 resolutionSources.fields `["targetId"]`，详情里的当前 favorite 状态不能证明要设置的方向。
不得因为 Draft 看起来合理而升级档位。没有证据时省略 intentEvidence，服务端会要求人工确认。
intentEvidence 必须放在 draft 对象上，路径是 arguments.draft.intentEvidence；它与 arguments.draft.payload 平级，不能放进 payload，也不能放在 arguments 根部。
""".strip()

INTENT_EVIDENCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": INTENT_CLARITY_MODEL_DESCRIPTION,
    "required": ["intentClarity", "sourceQuotes", "resolutionSources", "ambiguityCodes", "defaultedFields"],
    "properties": {
        "intentClarity": {
            "type": "string",
            "description": INTENT_CLARITY_MODEL_DESCRIPTION,
            "enum": ["explicit_complete", "explicit_context_resolved", "explicit_incomplete", "inferred"],
        },
        "sourceQuotes": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["fields", "text"],
                "properties": {
                    "fields": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 24,
                        "description": "使用零基具体 payload 路径；[] 通配符不能证明全部数组项。",
                        "items": {"type": "string", "minLength": 1, "maxLength": 80},
                    },
                    "text": {"type": "string", "minLength": 1, "maxLength": 240},
                },
            },
        },
        "resolutionSources": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["fields", "kind", "referenceId", "entityId"],
                "properties": {
                    "fields": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 24,
                        "description": "使用由该可信实体解析出的零基具体 payload 路径。",
                        "items": {"type": "string", "minLength": 1, "maxLength": 80},
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["current_ui_context", "tool_result", "conversation_artifact"],
                    },
                    "referenceId": {"type": "string", "minLength": 1, "maxLength": 120},
                    "entityId": {"type": "string", "minLength": 1, "maxLength": 64},
                    "rowVersion": {
                        "type": ["integer", "string", "null"],
                        "description": "可省略；服务端依据可信 Tool/Artifact provenance 自动绑定，模型不需要填写或猜测。",
                    },
                },
            },
        },
        "ambiguityCodes": {
            "type": "array",
            "maxItems": 12,
            "items": {"type": "string", "minLength": 1, "maxLength": 80},
        },
        "defaultedFields": {
            "type": "array",
            "maxItems": 24,
            "items": {"type": "string", "minLength": 1, "maxLength": 80},
        },
    },
}

LIMIT_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100}},
}
SEARCH_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "query": {"type": "string", "maxLength": 100},
        "ids": {"type": "array", "maxItems": 50, "items": {"type": "string", "minLength": 1}},
        "exact": {"type": "boolean"},
        "category": {"type": ["string", "null"], "maxLength": 80},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        "offset": {"type": "integer", "minimum": 0, "maximum": 1000},
    },
}
READ_BY_ID_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id"],
    "properties": {"id": {"type": "string", "minLength": 1, "maxLength": 64}},
}
DAYS_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 30}},
}
DAYS_LIMIT_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "days": {"type": "integer", "minimum": 1, "maximum": 30},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
    },
}
DRAFT_INPUT: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["draft"],
    "properties": {"draft": {"type": "object"}},
}
DRAFT_OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": ["draft", "itemCount"],
    "properties": {
        "draft": {"type": "object"},
        "itemCount": {"type": "integer", "minimum": 0},
    },
}


def draft_input_schema(draft_schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["draft"],
        "properties": {"draft": draft_schema},
    }


def draft_output_schema(draft_schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["draft", "itemCount"],
        "properties": {
            "draft": draft_schema,
            "itemCount": {"type": "integer", "minimum": 0},
        },
    }


SHOPPING_LIST_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["draftType", "schemaVersion"],
    "properties": {
        "draftType": {"type": "string", "enum": ["shopping_list"]},
        "schemaVersion": {"type": "string", "enum": ["shopping_list.v1", "shopping_list_operation.v1"]},
        "sourceDraftId": {"type": ["string", "null"]},
        "items": {
            "type": "array",
            "minItems": 1,
            "maxItems": 100,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title"],
                "properties": {
                    "title": {"type": "string", "minLength": 1, "maxLength": 80},
                    "ingredient_id": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "ingredientId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "food_id": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "foodId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "quantity": {"type": "number", "exclusiveMinimum": 0},
                    "unit": {"type": "string", "minLength": 1, "maxLength": 20},
                    "quantity_mode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                    "quantityMode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                    "display_label": {"type": ["string", "null"], "maxLength": 80},
                    "displayLabel": {"type": ["string", "null"], "maxLength": 80},
                    "reason": {"type": "string", "maxLength": 255},
                    "sourceMeals": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 80}},
                    "alreadyPending": {"type": "boolean"},
                },
            },
        },
        "operations": {
            "type": "array",
            "minItems": 1,
            "maxItems": 100,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action"],
                "properties": {
                    "operationId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "action": {"type": "string", "enum": SHOPPING_OPERATION_ACTION_VALUES},
                    "targetId": {"type": ["string", "null"]},
                    "expectedRowVersion": {"type": ["integer", "null"], "minimum": 1},
                    "before": {"type": ["object", "null"]},
                    "payload": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "title": {"type": "string", "minLength": 1, "maxLength": 80},
                            "ingredient_id": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                            "ingredientId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                            "food_id": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                            "foodId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                            "quantity": {"type": "number", "exclusiveMinimum": 0},
                            "unit": {"type": "string", "minLength": 1, "maxLength": 20},
                            "quantity_mode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                            "quantityMode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                            "display_label": {"type": ["string", "null"], "maxLength": 80},
                            "displayLabel": {"type": ["string", "null"], "maxLength": 80},
                            "reason": {"type": "string", "maxLength": 255},
                            "done": {"type": "boolean"},
                            "sourceMeals": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 80}},
                            "alreadyPending": {"type": "boolean"},
                        },
                    },
                },
            },
        },
    },
}

MEAL_PLAN_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["draftType", "schemaVersion"],
    "properties": {
        "draftType": {"type": "string", "enum": ["meal_plan"]},
        "schemaVersion": {"type": "string", "enum": ["meal_plan.v1", "meal_plan_operation.v1"]},
        "items": {
            "type": "array",
            "minItems": 1,
            "maxItems": 28,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["date", "mealType", "title", "foodId"],
                "properties": {
                    "date": {"type": "string", "minLength": 10, "maxLength": 10},
                    "mealType": {"type": "string", "enum": MEAL_TYPE_VALUES},
                    "title": {"type": "string", "minLength": 1, "maxLength": 80},
                    "foodId": {"type": "string", "minLength": 1},
                    "recipeId": {"type": ["string", "null"]},
                    "reason": {"type": "string", "maxLength": 255},
                    "usedInventory": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 80}},
                    "missingIngredients": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 80}},
                    "missingIngredientItems": {
                        "type": "array",
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "quantity", "unit"],
                            "properties": {
                                "ingredientId": {"type": ["string", "null"]},
                                "name": {"type": "string", "minLength": 1, "maxLength": 80},
                                "quantity": {"type": "number", "exclusiveMinimum": 0},
                                "unit": {"type": "string", "minLength": 1, "maxLength": 20},
                            },
                        },
                    },
                    "source": {"type": "object"},
                },
            },
        },
        "operations": {
            "type": "array",
            "minItems": 1,
            "maxItems": 28,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action"],
                "properties": {
                    "operationId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "action": {"type": "string", "enum": MEAL_PLAN_OPERATION_ACTION_VALUES},
                    "targetId": {"type": ["string", "null"]},
                    "expectedRowVersion": {"type": ["integer", "null"], "minimum": 1},
                    "before": {"type": ["object", "null"]},
                    "payload": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "date": {"type": "string", "minLength": 10, "maxLength": 10},
                            "mealType": {"type": "string", "enum": MEAL_TYPE_VALUES},
                            "title": {"type": "string", "minLength": 1, "maxLength": 80},
                            "foodId": {"type": "string", "minLength": 1},
                            "recipeId": {"type": ["string", "null"]},
                            "reason": {"type": "string", "maxLength": 255},
                            "status": {"type": "string", "enum": ["planned", "skipped"]},
                            "usedInventory": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 80}},
                            "missingIngredients": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 80}},
                            "missingIngredientItems": {
                                "type": "array",
                                "maxItems": 20,
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["name", "quantity", "unit"],
                                    "properties": {
                                        "ingredientId": {"type": ["string", "null"]},
                                        "name": {"type": "string", "minLength": 1, "maxLength": 80},
                                        "quantity": {"type": "number", "exclusiveMinimum": 0},
                                        "unit": {"type": "string", "minLength": 1, "maxLength": 20},
                                    },
                                },
                            },
                            "source": {"type": "object"},
                        },
                    },
                },
            },
        },
        "source": {"type": "object"},
    },
}

INGREDIENT_PROFILE_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "食材档案草稿。单个创建/更新使用 action 和 payload；更新时还必须提供 targetId；一次创建 2-5 个食材时使用 operations，每项 action=create。",
    "additionalProperties": False,
    "required": ["draftType", "schemaVersion"],
    "properties": {
        "draftType": {"type": "string", "enum": ["ingredient_profile"]},
        "schemaVersion": {"type": "string", "enum": ["ingredient_profile.v1", "ingredient_profile_operation.v1"]},
        "action": {"type": "string", "enum": ["create", "update", "transition_tracking_mode"]},
        "targetId": {"type": ["string", "null"]},
        "expectedRowVersion": {"type": ["integer", "null"], "minimum": 1},
        "before": {"type": ["object", "null"]},
        "payload": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "category", "default_unit", "default_storage", "default_expiry_mode"],
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 120},
                "category": {"type": "string", "minLength": 1, "maxLength": 120},
                "default_unit": {"type": "string", "minLength": 1, "maxLength": 32},
                "quantity_tracking_mode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                "unit_conversions": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["unit", "ratio_to_default"],
                        "properties": {
                            "unit": {"type": "string", "minLength": 1, "maxLength": 32},
                            "ratio_to_default": {"type": "number", "exclusiveMinimum": 0},
                        },
                    },
                },
                "default_storage": {"type": "string", "minLength": 1, "maxLength": 120},
                "default_expiry_mode": {"type": "string", "enum": ["days", "manual_date", "none"]},
                "default_expiry_days": {"type": ["integer", "null"], "minimum": 1, "maximum": 3650},
                "default_low_stock_threshold": {"type": ["number", "null"], "exclusiveMinimum": 0},
                "notes": {"type": "string", "maxLength": 5000},
                "media_ids": {"type": "array", "maxItems": 20, "items": {"type": "string", "minLength": 1}},
            },
        },
        "operations": {
            "type": "array",
            "minItems": 1,
            "maxItems": 5,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action", "payload"],
                "properties": {
                    "operationId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "operation_id": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "action": {"type": "string", "enum": ["create"]},
                    "payload": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["name", "category", "default_unit", "default_storage", "default_expiry_mode"],
                        "properties": {
                            "name": {"type": "string", "minLength": 1, "maxLength": 120},
                            "category": {"type": "string", "minLength": 1, "maxLength": 120},
                            "default_unit": {"type": "string", "minLength": 1, "maxLength": 32},
                            "quantity_tracking_mode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                            "unit_conversions": {
                                "type": "array",
                                "maxItems": 20,
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["unit", "ratio_to_default"],
                                    "properties": {
                                        "unit": {"type": "string", "minLength": 1, "maxLength": 32},
                                        "ratio_to_default": {"type": "number", "exclusiveMinimum": 0},
                                    },
                                },
                            },
                            "default_storage": {"type": "string", "minLength": 1, "maxLength": 120},
                            "default_expiry_mode": {"type": "string", "enum": ["days", "manual_date", "none"]},
                            "default_expiry_days": {"type": ["integer", "null"], "minimum": 1, "maximum": 3650},
                            "default_low_stock_threshold": {"type": ["number", "null"], "exclusiveMinimum": 0},
                            "notes": {"type": "string", "maxLength": 5000},
                            "media_ids": {"type": "array", "maxItems": 20, "items": {"type": "string", "minLength": 1}},
                        },
                    },
                },
            },
        },
    },
}

MEAL_LOG_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["draftType", "schemaVersion"],
    "properties": {
        "draftType": {"type": "string", "enum": ["meal_log"]},
        "schemaVersion": {"type": "string", "enum": ["meal_log.v1", "meal_log_operation.v1"]},
        "action": {"type": "string", "enum": ["create", "update_details", "rate_food", "update_composition"]},
        "targetId": {"type": ["string", "null"]},
        "expectedRowVersion": {"type": ["integer", "null"], "minimum": 1},
        "before": {"type": ["object", "null"]},
        "date": {"type": "string", "minLength": 10, "maxLength": 10},
        "mealType": {"type": "string", "enum": MEAL_TYPE_VALUES},
        "participantUserIds": {"type": "array", "maxItems": 20, "items": {"type": "string", "minLength": 1}},
        "mood": {"type": "string", "maxLength": 255},
        "mediaIds": {"type": "array", "maxItems": 20, "items": {"type": "string", "minLength": 1}},
        "planItemId": {"type": ["string", "null"]},
        "expectedPlanItemRowVersion": {"type": ["integer", "null"], "minimum": 1},
        "foods": {
            "type": "array",
            "minItems": 1,
            "maxItems": 20,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["foodId", "name", "servings", "note"],
                "properties": {
                    "foodId": {"type": "string", "minLength": 1},
                    "name": {"type": "string", "maxLength": 80},
                    "foodType": {"type": "string", "enum": ["selfMade", "takeout", "diningOut", "readyMade", "instant", "packaged"]},
                    "servings": {"type": "number", "exclusiveMinimum": 0},
                    "note": {"type": "string", "maxLength": 255},
                    "rating": {"type": ["number", "null"], "minimum": 0.5, "maximum": 5},
                    "deductStock": {"type": "boolean", "default": False},
                    "stockQuantity": {"type": "string", "pattern": "^[0-9]+(?:\\.[0-9]+)?$"},
                    "stockUnit": {"type": "string", "minLength": 1, "maxLength": 32},
                    "stockCurrentQuantity": {"type": "string", "pattern": "^[0-9]+(?:\\.[0-9]+)?$"},
                    "stockAfterQuantity": {"type": "string", "pattern": "^[0-9]+(?:\\.[0-9]+)?$"},
                },
                "allOf": [
                    {
                        "if": {
                            "required": ["deductStock"],
                            "properties": {"deductStock": {"const": True}},
                        },
                        "then": {"required": ["stockQuantity", "stockUnit"]},
                    }
                ],
            },
        },
        "notes": {"type": "string", "maxLength": 1000},
        "payload": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "participantUserIds": {"type": "array", "maxItems": 20, "items": {"type": "string", "minLength": 1}},
                "notes": {"type": "string", "maxLength": 1000},
                "mood": {"type": "string", "maxLength": 255},
                "mediaIds": {"type": "array", "maxItems": 20, "items": {"type": "string", "minLength": 1}},
                "foodEntryRatings": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["id"],
                        "properties": {
                            "id": {"type": "string", "minLength": 1},
                            "rating": {"type": ["number", "null"], "minimum": 0.5, "maximum": 5},
                        },
                    },
                },
            },
        },
    },
}

SHOPPING_OPERATION_ITEM_SCHEMA = SHOPPING_LIST_DRAFT_SCHEMA["properties"]["operations"]["items"]
SHOPPING_OPERATION_PAYLOAD_SCHEMA = SHOPPING_OPERATION_ITEM_SCHEMA["properties"]["payload"]
SHOPPING_LIST_DRAFT_SCHEMA.update(
    {
        "description": "购物清单草稿必须提供 items，或提供 operations；不要提交只有 draftType/schemaVersion 的空草稿。",
        "anyOf": [
            {"description": "普通新增购物清单草稿。", "required": ["draftType", "schemaVersion", "items"], "properties": {"schemaVersion": {"enum": ["shopping_list.v1"]}}},
            {"description": "操作式购物清单草稿。", "required": ["draftType", "schemaVersion", "operations"], "properties": {"schemaVersion": {"enum": ["shopping_list_operation.v1"]}}},
        ],
    }
)

INVENTORY_INTAKE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "lineId",
        "sourceLineId",
        "sourceText",
        "sourceKind",
        "action",
        "targetKind",
    ],
    "properties": {
        "lineId": {"type": "string", "minLength": 1, "maxLength": 64},
        "sourceLineId": {"type": "string", "minLength": 1, "maxLength": 64},
        "sourceText": {"type": "string", "minLength": 1, "maxLength": 255},
        "sourceKind": {"type": "string", "enum": ["shopping_item", "direct"]},
        "action": {
            "type": "string",
            "enum": ["stock_and_fulfill", "fulfill_without_stock", "stock_only", "skip"],
        },
        "shoppingItemId": {"type": ["string", "null"], "maxLength": 64},
        "title": {"type": ["string", "null"], "maxLength": 120},
        "expectedShoppingItemRowVersion": {"type": ["integer", "null"], "minimum": 1},
        "targetKind": {
            "type": "string",
            "enum": ["exact_ingredient", "presence_ingredient", "food", "none"],
        },
        "targetId": {"type": ["string", "null"], "maxLength": 64},
        "expectedIngredientRowVersion": {"type": ["integer", "null"], "minimum": 1},
        "expectedFoodRowVersion": {"type": ["integer", "null"], "minimum": 1},
        "stateId": {"type": ["string", "null"], "maxLength": 64},
        "expectedStateRowVersion": {"type": ["integer", "null"], "minimum": 1},
        "plannedQuantity": {"type": ["string", "null"]},
        "plannedUnit": {"type": ["string", "null"], "maxLength": 32},
        "enteredQuantity": {"type": ["string", "number", "null"]},
        "enteredUnit": {"type": ["string", "null"], "maxLength": 32},
        "packageConversion": {
            "type": ["object", "null"],
            "additionalProperties": False,
            "properties": {
                "ratio": {"type": ["string", "number", "null"]},
                "targetUnit": {"type": ["string", "null"], "maxLength": 32},
                "evidence": {"type": ["string", "null"], "maxLength": 255},
            },
        },
        "actualQuantity": {"type": ["string", "null"]},
        "actualUnit": {"type": ["string", "null"], "maxLength": 32},
        "inventoryStatus": {
            "type": ["string", "null"],
            "enum": ["fresh", "opened", "frozen", "expiring", None],
        },
        "resultingAvailabilityLevel": {
            "type": ["string", "null"],
            "enum": ["present_unknown", "low", "sufficient", None],
        },
        "expiryDate": {"type": ["string", "null"], "format": "date"},
        "storageLocation": {"type": ["string", "null"], "maxLength": 120},
        "notes": {"type": "string", "maxLength": 500},
        "before": {"type": "object"},
        "impact": {"type": "object"},
    },
}

INVENTORY_INTAKE_IGNORED_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sourceLineId", "sourceText", "displayName", "reasonCode", "reason"],
    "properties": {
        "sourceLineId": {"type": "string", "minLength": 1, "maxLength": 64},
        "sourceText": {"type": "string", "minLength": 1, "maxLength": 255},
        "displayName": {"type": "string", "minLength": 1, "maxLength": 120},
        "reasonCode": {"type": "string", "minLength": 1, "maxLength": 64},
        "reason": {"type": "string", "minLength": 1, "maxLength": 255},
    },
}

INVENTORY_INTAKE_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "draftType",
        "schemaVersion",
        "sourceType",
        "intakeDate",
        "intakeDateSource",
        "items",
        "ignoredItems",
    ],
    "properties": {
        "draftType": {"type": "string", "enum": ["inventory_intake"]},
        "schemaVersion": {"type": "string", "enum": ["inventory_intake.v1"]},
        "clientRequestId": {"type": ["string", "null"], "maxLength": 120},
        "sourceType": {
            "type": "string",
            "enum": [
                "manual_text",
                "receipt_image",
                "receipt_text",
                "inventory_photo",
                "gift",
                "reconciliation",
                "initial_inventory",
                "historical_entry",
            ],
        },
        "sourceReference": {"type": ["object", "null"]},
        "intakeDate": {"type": "string", "format": "date"},
        "intakeDateSource": {
            "type": "string",
            "enum": ["user_explicit", "receipt", "family_today", "historical"],
        },
        "items": {
            "type": "array",
            "minItems": 0,
            "maxItems": 30,
            "items": INVENTORY_INTAKE_ITEM_SCHEMA,
        },
        "ignoredItems": {
            "type": "array",
            "minItems": 0,
            "maxItems": 30,
            "items": INVENTORY_INTAKE_IGNORED_ITEM_SCHEMA,
        },
        "summary": {"type": "object"},
    },
}
SHOPPING_OPERATION_ITEM_SCHEMA["anyOf"] = [
    {
        "description": "新增购物项。",
        "required": ["action", "payload"],
        "properties": {"action": {"enum": ["create"]}, "payload": {**SHOPPING_OPERATION_PAYLOAD_SCHEMA, "required": ["title"]}},
    },
    {
        "description": "更新购物项。",
        "required": ["action", "targetId", "payload"],
        "properties": {
            "action": {"enum": ["update"]},
            "targetId": {"type": "string", "minLength": 1},
            "expectedRowVersion": {
                "type": ["integer", "null"],
                "minimum": 1,
                "description": "可省略；服务端按目标当前整数版本归一化，模型不需要填写。",
            },
            "payload": {**SHOPPING_OPERATION_PAYLOAD_SCHEMA, "required": ["title"]},
        },
    },
    {
        "description": "标记购物项买到或未买到。",
        "required": ["action", "targetId", "payload"],
        "properties": {
            "action": {"enum": ["set_done"]},
            "targetId": {"type": "string", "minLength": 1},
            "expectedRowVersion": {
                "type": ["integer", "null"],
                "minimum": 1,
                "description": "可省略；服务端按目标当前整数版本归一化，模型不需要填写。",
            },
            "payload": {
                "type": "object",
                "additionalProperties": False,
                "required": ["done"],
                "properties": {"done": {"type": "boolean"}, "reason": {"type": "string", "maxLength": 255}},
            },
        },
    },
    {
        "description": "删除购物项。",
        "required": ["action", "targetId", "expectedRowVersion"],
        "properties": {"action": {"enum": ["delete"]}, "targetId": {"type": "string", "minLength": 1}, "expectedRowVersion": {"type": "integer", "minimum": 1}},
    },
]

MEAL_PLAN_OPERATION_ITEM_SCHEMA = MEAL_PLAN_DRAFT_SCHEMA["properties"]["operations"]["items"]
MEAL_PLAN_OPERATION_PAYLOAD_SCHEMA = MEAL_PLAN_OPERATION_ITEM_SCHEMA["properties"]["payload"]
MEAL_PLAN_DRAFT_SCHEMA.update(
    {
        "description": "餐食计划草稿必须提供 items，或提供 operations；不要提交只有 draftType/schemaVersion 的空草稿。",
        "anyOf": [
            {"description": "普通餐食计划草稿。", "required": ["draftType", "schemaVersion", "items"], "properties": {"schemaVersion": {"enum": ["meal_plan.v1"]}}},
            {"description": "操作式餐食计划草稿。", "required": ["draftType", "schemaVersion", "operations"], "properties": {"schemaVersion": {"enum": ["meal_plan_operation.v1"]}}},
        ],
    }
)
MEAL_PLAN_OPERATION_ITEM_SCHEMA["anyOf"] = [
    {
        "description": "新增餐食计划项。",
        "required": ["action", "payload"],
        "properties": {"action": {"enum": ["create"]}, "payload": {**MEAL_PLAN_OPERATION_PAYLOAD_SCHEMA, "required": ["date", "mealType", "title", "foodId"]}},
    },
    {
        "description": "更新餐食计划项。",
        "required": ["action", "targetId", "expectedRowVersion", "payload"],
        "properties": {
            "action": {"enum": ["update"]},
            "targetId": {"type": "string", "minLength": 1},
            "expectedRowVersion": {"type": "integer", "minimum": 1},
            "payload": {**MEAL_PLAN_OPERATION_PAYLOAD_SCHEMA, "required": ["date", "mealType", "title", "foodId"]},
        },
    },
    {
        "description": "更新餐食计划状态。",
        "required": ["action", "targetId", "expectedRowVersion", "payload"],
        "properties": {
            "action": {"enum": ["set_status"]},
            "targetId": {"type": "string", "minLength": 1},
            "expectedRowVersion": {"type": "integer", "minimum": 1},
            "payload": {
                "type": "object",
                "additionalProperties": False,
                "required": ["status"],
                "properties": {"status": {"type": "string", "enum": ["planned", "skipped"]}, "reason": {"type": "string", "maxLength": 255}},
            },
        },
    },
    {
        "description": "删除餐食计划项。",
        "required": ["action", "targetId", "expectedRowVersion"],
        "properties": {"action": {"enum": ["delete"]}, "targetId": {"type": "string", "minLength": 1}, "expectedRowVersion": {"type": "integer", "minimum": 1}},
    },
]

INGREDIENT_PROFILE_PAYLOAD_SCHEMA = INGREDIENT_PROFILE_DRAFT_SCHEMA["properties"]["payload"]
INGREDIENT_PROFILE_DRAFT_SCHEMA["properties"]["payload"] = {"type": "object"}
INGREDIENT_PROFILE_DRAFT_SCHEMA.update(
    {
        "description": "食材档案草稿。单个创建/更新使用 action 和 payload；更新时还必须提供 targetId；一次创建 2-5 个食材时使用 operations，每项 action=create。",
        "anyOf": [
            {
                "description": "新增食材档案。",
                "required": ["draftType", "schemaVersion", "action", "payload"],
                "properties": {"action": {"enum": ["create"]}, "payload": INGREDIENT_PROFILE_PAYLOAD_SCHEMA},
            },
            {
                "description": "更新食材档案。",
                "required": ["draftType", "schemaVersion", "action", "targetId", "expectedRowVersion", "payload"],
                "properties": {
                    "action": {"enum": ["update"]},
                    "targetId": {"type": "string", "minLength": 1},
                    "expectedRowVersion": {"type": "integer", "minimum": 1},
                    "payload": INGREDIENT_PROFILE_PAYLOAD_SCHEMA,
                },
            },
            {
                "description": "批量新增 2-5 个食材档案。",
                "required": ["draftType", "schemaVersion", "operations"],
                "properties": {
                    "operations": INGREDIENT_PROFILE_DRAFT_SCHEMA["properties"]["operations"],
                },
            },
            {
                "description": "切换已有食材的数量记录方式，并明确新的库存表示。",
                "required": ["draftType", "schemaVersion", "action", "targetId", "expectedRowVersion", "payload"],
                "properties": {
                    "action": {"enum": ["transition_tracking_mode"]},
                    "targetId": {"type": "string", "minLength": 1},
                    "expectedRowVersion": {"type": "integer", "minimum": 1},
                    "payload": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["target_mode"],
                        "properties": {
                            "target_mode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                            "presence_resolution": {"type": ["object", "null"]},
                            "exact_resolution": {"type": ["object", "null"]},
                            "expected_ingredient_row_version": {"type": "integer", "minimum": 1},
                            "expected_state_row_version": {"type": ["integer", "null"], "minimum": 1},
                            "observed_batches": {"type": "array", "items": {"type": "object"}},
                        },
                    },
                },
            },
        ],
    }
)

MEAL_LOG_CREATE_PAYLOAD_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["date", "mealType", "foods"],
    "properties": {
        "date": MEAL_LOG_DRAFT_SCHEMA["properties"]["date"],
        "mealType": MEAL_LOG_DRAFT_SCHEMA["properties"]["mealType"],
        "participantUserIds": MEAL_LOG_DRAFT_SCHEMA["properties"]["participantUserIds"],
        "mood": MEAL_LOG_DRAFT_SCHEMA["properties"]["mood"],
        "mediaIds": MEAL_LOG_DRAFT_SCHEMA["properties"]["mediaIds"],
        "planItemId": MEAL_LOG_DRAFT_SCHEMA["properties"]["planItemId"],
        "expectedPlanItemRowVersion": MEAL_LOG_DRAFT_SCHEMA["properties"]["expectedPlanItemRowVersion"],
        "foods": MEAL_LOG_DRAFT_SCHEMA["properties"]["foods"],
        "notes": MEAL_LOG_DRAFT_SCHEMA["properties"]["notes"],
    },
}
MEAL_LOG_UPDATE_PAYLOAD_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "participantUserIds": MEAL_LOG_DRAFT_SCHEMA["properties"]["payload"]["properties"]["participantUserIds"],
        "notes": MEAL_LOG_DRAFT_SCHEMA["properties"]["payload"]["properties"]["notes"],
        "mood": MEAL_LOG_DRAFT_SCHEMA["properties"]["payload"]["properties"]["mood"],
        "mediaIds": MEAL_LOG_DRAFT_SCHEMA["properties"]["payload"]["properties"]["mediaIds"],
    },
}
MEAL_LOG_RATING_PAYLOAD_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["foodEntryRatings"],
    "properties": {"foodEntryRatings": {**MEAL_LOG_DRAFT_SCHEMA["properties"]["payload"]["properties"]["foodEntryRatings"], "minItems": 1}},
}
MEAL_LOG_DRAFT_SCHEMA["properties"]["payload"] = {"type": "object"}
MEAL_LOG_COMPOSITION_PAYLOAD_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["foods"],
    "properties": {
        "foods": {
            "type": "array",
            "minItems": 1,
            "maxItems": 20,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["foodId", "servings"],
                "properties": {
                    "entryId": {"type": ["string", "null"]},
                    "foodId": {"type": "string", "minLength": 1},
                    "name": {"type": "string", "maxLength": 80},
                    "servings": {"type": "number", "exclusiveMinimum": 0},
                    "note": {"type": "string", "maxLength": 500},
                },
            },
        },
        "inventoryAdjustment": {"type": "string", "enum": ["none"]},
    },
}
MEAL_LOG_DRAFT_SCHEMA.update(
    {
        "description": "餐食记录草稿必须提供 date、mealType、foods，或提供有效 action 操作草稿；不要提交只有 draftType/schemaVersion 的空草稿。",
        "anyOf": [
            {"description": "普通新增餐食记录。", "required": ["draftType", "schemaVersion", "date", "mealType", "foods"], "properties": {"schemaVersion": {"enum": ["meal_log.v1"]}}},
            {
                "description": "操作式新增餐食记录。",
                "required": ["draftType", "schemaVersion", "action", "payload"],
                "properties": {"schemaVersion": {"enum": ["meal_log_operation.v1"]}, "action": {"enum": ["create"]}, "payload": MEAL_LOG_CREATE_PAYLOAD_SCHEMA},
            },
            {
                "description": "更新餐食记录详情。",
                "required": ["draftType", "schemaVersion", "action", "targetId", "expectedRowVersion", "payload"],
                "properties": {
                    "schemaVersion": {"enum": ["meal_log_operation.v1"]},
                    "action": {"enum": ["update_details"]},
                    "targetId": {"type": "string", "minLength": 1},
                    "expectedRowVersion": {"type": "integer", "minimum": 1},
                    "payload": MEAL_LOG_UPDATE_PAYLOAD_SCHEMA,
                },
            },
            {
                "description": "更新餐食记录评分。",
                "required": ["draftType", "schemaVersion", "action", "targetId", "payload"],
                "properties": {
                    "schemaVersion": {"enum": ["meal_log_operation.v1"]},
                    "action": {"enum": ["rate_food"]},
                    "targetId": {"type": "string", "minLength": 1},
                    "expectedRowVersion": {
                        "type": ["integer", "null"],
                        "minimum": 1,
                        "description": "可省略；服务端按目标当前整数版本归一化，模型不需要填写。",
                    },
                    "payload": MEAL_LOG_RATING_PAYLOAD_SCHEMA,
                },
            },
            {
                "description": "纠正餐食记录组成；不会调整历史库存或计划事实。",
                "required": ["draftType", "schemaVersion", "action", "targetId", "expectedRowVersion", "payload"],
                "properties": {
                    "schemaVersion": {"enum": ["meal_log_operation.v1"]},
                    "action": {"enum": ["update_composition"]},
                    "targetId": {"type": "string", "minLength": 1},
                    "expectedRowVersion": {"type": "integer", "minimum": 1},
                    "payload": MEAL_LOG_COMPOSITION_PAYLOAD_SCHEMA,
                },
            },
        ],
    }
)

_RECIPE_COOK_SHARED_PROPERTIES: dict[str, Any] = {
    "draftType": {"type": "string", "enum": ["recipe_cook"]},
    "recipeId": {"type": "string", "minLength": 1},
    "title": {"type": "string", "minLength": 1, "maxLength": 120},
    "expectedRowVersion": {"type": ["integer", "null"], "minimum": 1},
    "before": {"type": ["object", "null"]},
    "servings": {"type": "number", "exclusiveMinimum": 0},
    "date": {"type": "string", "minLength": 10, "maxLength": 10},
    "mealType": {"type": "string", "enum": MEAL_TYPE_VALUES},
    "participantUserIds": {"type": "array", "maxItems": 20, "items": {"type": "string", "minLength": 1}},
    "notes": {"type": "string", "maxLength": 1000},
    "planItemId": {"type": ["string", "null"]},
    "expectedPlanItemRowVersion": {"type": ["integer", "null"], "minimum": 1},
    "resultNote": {"type": "string", "maxLength": 2000},
    "adjustments": {"type": "string", "maxLength": 2000},
    "rating": {"type": ["integer", "null"], "minimum": 1, "maximum": 5},
    "operationId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
    "previewItems": {
        "type": "array",
        "maxItems": 50,
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["ingredient_id", "ingredient_name", "requested_quantity", "unit", "batches"],
            "properties": {
                "ingredient_id": {"type": "string", "minLength": 1},
                "ingredient_name": {"type": "string", "minLength": 1, "maxLength": 120},
                "requested_quantity": {"type": "number", "exclusiveMinimum": 0},
                "unit": {"type": "string", "minLength": 1, "maxLength": 32},
                "quantity_tracking_mode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                "deduction_note": {"type": ["string", "null"], "maxLength": 255},
                "batches": {
                    "type": "array",
                    "maxItems": 50,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["inventory_item_id", "quantity", "unit", "purchase_date", "storage_location"],
                        "properties": {
                            "inventory_item_id": {"type": "string", "minLength": 1},
                            "quantity": {"type": "number", "exclusiveMinimum": 0},
                            "unit": {"type": "string", "minLength": 1, "maxLength": 32},
                            "purchase_date": {"type": "string", "minLength": 10, "maxLength": 10},
                            "expiry_date": {"type": ["string", "null"]},
                            "storage_location": {"type": "string", "minLength": 1, "maxLength": 120},
                        },
                    },
                },
            },
        },
    },
    "shortages": {
        "type": "array",
        "maxItems": 50,
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["ingredient_name", "required_quantity", "available_quantity", "missing_quantity", "unit"],
            "properties": {
                "ingredient_id": {"type": ["string", "null"]},
                "ingredient_name": {"type": "string", "minLength": 1, "maxLength": 120},
                "required_quantity": {"type": "number", "minimum": 0},
                "available_quantity": {"type": "number", "minimum": 0},
                "missing_quantity": {"type": "number", "exclusiveMinimum": 0},
                "unit": {"type": "string", "minLength": 1, "maxLength": 32},
                "shortage_type": {"type": "string", "maxLength": 64},
            },
        },
    },
    "inventoryBoundaries": {
        "type": "array",
        "maxItems": 50,
        "description": "后端根据库存预览固化的并发边界；模型不需要自行填写。",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "ingredientId",
                "quantityTrackingMode",
                "expectedIngredientRowVersion",
                "stateId",
                "expectedStateRowVersion",
                "batches",
            ],
            "properties": {
                "ingredientId": {"type": "string", "minLength": 1, "maxLength": 64},
                "quantityTrackingMode": {
                    "type": "string",
                    "enum": ["track_quantity", "not_track_quantity"],
                },
                "expectedIngredientRowVersion": {"type": "integer", "minimum": 1},
                "stateId": {"type": ["string", "null"], "maxLength": 64},
                "expectedStateRowVersion": {"type": ["integer", "null"], "minimum": 1},
                "batches": {
                    "type": "array",
                    "maxItems": 100,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["inventoryItemId", "expectedRowVersion"],
                        "properties": {
                            "inventoryItemId": {"type": "string", "minLength": 1, "maxLength": 64},
                            "expectedRowVersion": {"type": "integer", "minimum": 1},
                        },
                    },
                },
            },
        },
    },
}

# Generator and acceptance schema are v2-only (no createMealLog).
RECIPE_COOK_DRAFT_V2_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "draftType",
        "schemaVersion",
        "recipeId",
        "title",
        "servings",
        "date",
        "mealType",
        "previewItems",
        "shortages",
        "inventoryBoundaries",
    ],
    "properties": {
        **_RECIPE_COOK_SHARED_PROPERTIES,
        "schemaVersion": {"type": "string", "enum": ["recipe_cook_operation.v2"]},
    },
}

# Alias kept for catalog imports that still reference the generic name.
RECIPE_COOK_DRAFT_SCHEMA: dict[str, Any] = RECIPE_COOK_DRAFT_V2_SCHEMA

RECIPE_COOK_DRAFT_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "做菜确认草稿输入。模型只需要提供真实 recipeId、份数和用户明确给出的日期/餐别；"
        "previewItems 和 shortages 会由后端根据当前库存重新计算，不要求模型手写。"
        "生成版本固定为 recipe_cook_operation.v2；完成后始终记录餐食。"
    ),
    "additionalProperties": False,
    "required": ["draftType", "schemaVersion", "recipeId", "servings"],
    "properties": RECIPE_COOK_DRAFT_SCHEMA["properties"],
}

FOOD_PROFILE_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "食物资料草稿。创建食物资料时必须填写 name、type、category；"
        "如果用户描述中可推断这些字段，必须先推断并填入，不要提交空 payload；"
        "确实无法推断时应调用 human.request_input，而不是调用本工具。"
    ),
    "additionalProperties": False,
    "required": ["draftType", "schemaVersion"],
    "anyOf": [
        {
            "description": "普通新增食物资料草稿。",
            "required": ["draftType", "schemaVersion", "name", "type", "category"],
            "properties": {
                "schemaVersion": {"enum": ["food_profile.v1"]},
                "name": {"type": "string", "minLength": 1},
                "type": {"type": "string", "enum": FOOD_TYPE_VALUES},
                "category": {"type": "string", "minLength": 1},
            },
        },
        {
            "description": "操作式新增食物资料草稿。",
            "required": ["draftType", "schemaVersion", "action", "payload"],
            "properties": {
                "schemaVersion": {"enum": ["food_profile_operation.v1"]},
                "action": {"enum": ["create"]},
                "payload": {
                    "type": "object",
                    "required": ["name", "type", "category"],
                    "properties": {
                        "name": {"type": "string", "minLength": 1},
                        "type": {"type": "string", "enum": FOOD_TYPE_VALUES},
                        "category": {"type": "string", "minLength": 1},
                    },
                },
            },
        },
        {
            "description": "操作式更新食物资料草稿。",
            "required": ["draftType", "schemaVersion", "action", "targetId", "expectedRowVersion", "payload"],
            "properties": {
                "schemaVersion": {"enum": ["food_profile_operation.v1"]},
                "action": {"enum": ["update"]},
                "targetId": {"type": "string", "minLength": 1},
                "expectedRowVersion": {"type": "integer", "minimum": 1},
                "payload": {
                    "type": "object",
                    "required": ["name", "type", "category"],
                    "properties": {
                        "name": {"type": "string", "minLength": 1},
                        "type": {"type": "string", "enum": FOOD_TYPE_VALUES},
                        "category": {"type": "string", "minLength": 1},
                    },
                },
            },
        },
        {
            "description": "操作式收藏状态草稿。",
            "required": ["draftType", "schemaVersion", "action", "targetId", "payload"],
            "properties": {
                "schemaVersion": {"enum": ["food_profile_operation.v1"]},
                "action": {"enum": ["set_favorite"]},
                "targetId": {"type": "string", "minLength": 1},
                "expectedRowVersion": {
                    "type": ["integer", "null"],
                    "minimum": 1,
                    "description": "可省略；服务端按目标当前整数版本归一化，模型不需要填写。",
                },
                "payload": {
                    "type": "object",
                    "required": ["favorite"],
                    "properties": {"favorite": {"type": "boolean"}},
                },
            },
        },
    ],
    "properties": {
        "draftType": {"type": "string", "enum": ["food_profile"], "description": "固定为 food_profile。"},
        "schemaVersion": {
            "type": "string",
            "enum": ["food_profile.v1", "food_profile_operation.v1"],
            "description": "新增食物资料优先使用 food_profile.v1；操作式草稿使用 food_profile_operation.v1。",
        },
        "action": {
            "type": "string",
            "enum": ["create", "update", "set_favorite"],
            "description": "操作式草稿动作。action=create 时 payload.name、payload.type、payload.category 必填。",
        },
        "targetId": {"type": ["string", "null"]},
        "expectedRowVersion": {"type": ["integer", "null"], "minimum": 1},
        "before": {"type": ["object", "null"]},
        "name": {"type": "string", "minLength": 1, "maxLength": 80, "description": "食物名称，创建草稿必填，例如 盒装牛奶。"},
        "type": {
            "type": "string",
            "enum": FOOD_TYPE_VALUES,
            "description": "食物类型，创建草稿必填。自制= selfMade，外卖= takeout，堂食/外食= diningOut，即食/现成/盒装= readyMade，速食/方便食品= instant。",
        },
        "category": {"type": "string", "maxLength": 80, "description": "食物分类，创建草稿必填；可根据名称推断，例如牛奶/酸奶=饮品。"},
        "flavor_tags": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 40}},
        "scene_tags": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 40}},
        "suitable_meal_types": {"type": "array", "maxItems": 4, "items": {"type": "string", "enum": MEAL_TYPE_VALUES}},
        "source_name": {"type": "string", "maxLength": 80},
        "purchase_source": {"type": "string", "maxLength": 80},
        "scene": {"type": "string", "maxLength": 255},
        "notes": {"type": "string", "maxLength": 1000},
        "routine_note": {"type": "string", "maxLength": 1000},
        "price": {"type": ["number", "null"], "minimum": 0},
        "rating": {"type": ["integer", "null"], "minimum": 1, "maximum": 5},
        "repurchase": {"type": ["boolean", "null"]},
        "expiry_date": {"type": ["string", "null"]},
        "stock_quantity": {"type": ["number", "null"], "minimum": 0, "multipleOf": 0.1},
        "stock_unit": {"type": "string", "maxLength": 20},
        "storage_location": {"type": "string", "enum": ["冷藏", "冷冻", "常温", ""]},
        "favorite": {"type": "boolean"},
        "recipe_id": {"type": ["string", "null"]},
        "media_ids": {"type": "array", "maxItems": 20, "items": {"type": "string"}},
        "payload": {
            "type": "object",
            "description": "操作式草稿 payload。action=create/update 时 name、type、category 必填；set_favorite 时只提供 favorite。",
            "additionalProperties": False,
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 80, "description": "食物名称，create/update 必填。"},
                "type": {
                    "type": "string",
                    "enum": FOOD_TYPE_VALUES,
                    "description": "食物类型，create/update 必填。即食/现成/盒装通常用 readyMade；速食/方便食品用 instant。",
                },
                "category": {"type": "string", "maxLength": 80, "description": "食物分类，create/update 必填；可根据食物名称推断。"},
                "flavor_tags": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 40}},
                "scene_tags": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 40}},
                "suitable_meal_types": {"type": "array", "maxItems": 4, "items": {"type": "string", "enum": MEAL_TYPE_VALUES}},
                "source_name": {"type": "string", "maxLength": 80},
                "purchase_source": {"type": "string", "maxLength": 80},
                "scene": {"type": "string", "maxLength": 255},
                "notes": {"type": "string", "maxLength": 1000},
                "routine_note": {"type": "string", "maxLength": 1000},
                "price": {"type": ["number", "null"], "minimum": 0},
                "rating": {"type": ["integer", "null"], "minimum": 1, "maximum": 5},
                "repurchase": {"type": ["boolean", "null"]},
                "expiry_date": {"type": ["string", "null"]},
                "stock_quantity": {"type": ["number", "null"], "minimum": 0, "multipleOf": 0.1},
                "stock_unit": {"type": "string", "maxLength": 20},
                "storage_location": {"type": "string", "enum": ["冷藏", "冷冻", "常温", ""]},
                "favorite": {"type": "boolean"},
                "recipe_id": {"type": ["string", "null"]},
                "media_ids": {"type": "array", "maxItems": 20, "items": {"type": "string"}},
            },
        },
    },
}

INVENTORY_OPERATION_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["draftType", "schemaVersion", "operations"],
    "properties": {
        "draftType": {"type": "string", "enum": ["inventory_operation"]},
        "schemaVersion": {"type": "string", "enum": ["inventory_operation.v1"]},
        "source": {"type": "object"},
        "operations": {
            "type": "array",
            "minItems": 1,
            "maxItems": 50,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["action", "ingredientId"],
                "properties": {
                    "action": {"type": "string", "enum": ["consume", "dispose"]},
                    "ingredientId": {"type": "string", "minLength": 1, "maxLength": 64},
                    "ingredientName": {"type": "string", "maxLength": 120},
                    "quantityTrackingMode": {
                        "type": "string",
                        "enum": ["track_quantity", "not_track_quantity"],
                        "description": "后端归一化草稿时固化的食材数量记录方式；模型不需要自行填写。",
                    },
                    "expectedIngredientRowVersion": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "后端归一化草稿时固化的食材库存集合版本；模型不需要自行填写。",
                    },
                    "stateId": {
                        "type": ["string", "null"],
                        "maxLength": 64,
                        "description": "后端归一化 presence-only 草稿时固化的库存状态 ID。",
                    },
                    "expectedStateRowVersion": {
                        "type": ["integer", "null"],
                        "minimum": 1,
                        "description": "后端归一化 presence-only 草稿时固化的库存状态版本。",
                    },
                    "inventoryItemId": {
                        "type": ["string", "null"],
                        "maxLength": 64,
                        "description": (
                            "库存批次 ID。consume 操作可省略，后端会按到期日、采购日和创建时间扣减可用批次，"
                            "并在草稿中展示 batchOptions；dispose 操作必须提供真实批次 ID。"
                        ),
                    },
                    "expectedInventoryItemRowVersion": {
                        "type": ["integer", "null"],
                        "minimum": 1,
                        "description": "后端归一化显式批次草稿时固化的库存批次版本。",
                    },
                    "quantity": {"type": ["number", "null"], "exclusiveMinimum": 0},
                    "unit": {"type": "string", "minLength": 1, "maxLength": 32},
                    "reason": {"type": "string", "maxLength": 255},
                    "image": {"type": ["object", "null"]},
                    "remainingQuantity": {"type": ["number", "null"], "minimum": 0},
                    "batchOptions": {
                        "type": "array",
                        "description": "后端归一化草稿时补充的可用批次候选，供用户审批时核对；模型不需要自行编造。",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["id", "label", "remainingQuantity", "unit"],
                            "properties": {
                                "id": {"type": "string"},
                                "label": {"type": "string"},
                                "remainingQuantity": {"type": "number", "minimum": 0},
                                "unit": {"type": "string"},
                                "expiryDate": {"type": ["string", "null"]},
                                "rowVersion": {
                                    "type": "integer",
                                    "minimum": 1,
                                    "description": "后端归一化候选批次时固化的并发版本。",
                                },
                            },
                        },
                    },
                },
            },
        },
    },
}

for _intent_evidence_draft_schema in (
    FOOD_PROFILE_DRAFT_SCHEMA,
    MEAL_LOG_DRAFT_SCHEMA,
    MEAL_PLAN_DRAFT_SCHEMA,
    SHOPPING_LIST_DRAFT_SCHEMA,
):
    _intent_evidence_draft_schema["properties"]["intentEvidence"] = INTENT_EVIDENCE_SCHEMA
