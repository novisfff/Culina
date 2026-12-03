from __future__ import annotations

from typing import Any


EMPTY_INPUT: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
MEAL_TYPE_VALUES = ["breakfast", "lunch", "dinner", "snack"]
FOOD_TYPE_VALUES = ["selfMade", "takeout", "diningOut", "readyMade", "instant", "packaged"]
INVENTORY_STATUS_VALUES = ["fresh", "opened", "frozen", "expiring"]
OPERATION_ACTION_VALUES = ["create", "update", "delete"]
MEAL_PLAN_OPERATION_ACTION_VALUES = ["create", "update", "set_status", "delete"]
SHOPPING_OPERATION_ACTION_VALUES = ["create", "update", "set_done", "delete"]

INTENT_CLARITY_MODEL_DESCRIPTION = (
    "可选免确认证据（放顶层 arguments.intentEvidence，与 draft 平级；无证据省略）。"
    "档位：explicit_complete（明确指令+唯一目标+全关键值）、"
    "explicit_context_resolved（明确指令，目标来自当前UI/Tool/Artifact且无关键默认值）、"
    "explicit_incomplete（缺失/歧义/默认值）、"
    "inferred（事实陈述、称赞或可能的未来打算都不是操作指令）。"
    "勿因草稿合理升级档位；resolutionSources.referenceId 照抄 _intentEvidenceSource.referenceId 或 human.input_result ID。"
)

INTENT_EVIDENCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": INTENT_CLARITY_MODEL_DESCRIPTION,
    "required": ["intentClarity", "sourceQuotes", "resolutionSources", "ambiguityCodes", "defaultedFields"],
    "properties": {
        "intentClarity": {
            "type": "string",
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
                    "fields": {"type": "array", "minItems": 1, "maxItems": 24, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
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
                    "fields": {"type": "array", "minItems": 1, "maxItems": 24, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
                    "kind": {"type": "string", "enum": ["current_ui_context", "tool_result", "conversation_artifact"]},
                    "referenceId": {"type": "string", "minLength": 1, "maxLength": 120},
                    "entityId": {"type": "string", "minLength": 1, "maxLength": 64},
                    "rowVersion": {"type": ["integer", "string", "null"]},
                },
            },
        },
        "ambiguityCodes": {"type": "array", "maxItems": 12, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
        "defaultedFields": {"type": "array", "maxItems": 24, "items": {"type": "string", "minLength": 1, "maxLength": 80}},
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


_COMPACT_INPUT_STRIP_KEYS = frozenset(
    {
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "default",
        "format",
    }
)


def _compact_draft_input_schema(
    node: Any,
    *,
    key_name: str | None = None,
    depth: int = 0,
) -> Any:
    """Strip redundant JSON Schema length/numeric bounds from model-facing draft inputs.

    Strict limits remain enforced by domain normalizers (`draft_validation.py`), Pydantic
    request models, and `draft_output_schema(...)`. Keeping `type`, `enum`, `required`,
    `additionalProperties`, `properties`, `items`, `description`, and root collection
    `maxItems` preserves full structural guidance for the LLM at minimal token cost.
    """
    if isinstance(node, list):
        return [_compact_draft_input_schema(item, depth=depth + 1) for item in node]
    if not isinstance(node, dict):
        return node
    compacted: dict[str, Any] = {}
    for key, value in node.items():
        if key in _COMPACT_INPUT_STRIP_KEYS:
            continue
        if key == "minItems" and value == 0:
            continue
        if key == "maxItems" and not (depth <= 2 and key_name in {"items", "operations", "ignoredItems"}):
            continue
        if key == "properties" and isinstance(value, dict):
            has_sibling_domain_fields = "foods" in value or "name" in value
            compacted_props: dict[str, Any] = {}
            for prop_name, prop_schema in value.items():
                if (
                    prop_name == "payload"
                    and isinstance(prop_schema, dict)
                    and (depth >= 2 or has_sibling_domain_fields)
                ):
                    collapsed: dict[str, Any] = {"type": "object"}
                    if isinstance(prop_schema.get("description"), str):
                        collapsed["description"] = prop_schema["description"]
                    compacted_props[prop_name] = collapsed
                else:
                    compacted_props[prop_name] = _compact_draft_input_schema(
                        prop_schema,
                        key_name=prop_name,
                        depth=depth + 1,
                    )
            compacted[key] = compacted_props
        else:
            compacted[key] = _compact_draft_input_schema(value, key_name=key_name, depth=depth + 1)
    return compacted


def draft_input_schema(
    draft_schema: dict[str, Any],
    *,
    include_intent_evidence: bool = False,
) -> dict[str, Any]:
    properties: dict[str, Any] = {"draft": _compact_draft_input_schema(draft_schema)}
    if include_intent_evidence:
        properties["intentEvidence"] = INTENT_EVIDENCE_SCHEMA
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["draft"],
        "properties": properties,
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


_SHOPPING_ITEM_PROPERTIES: dict[str, Any] = {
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
}

SHOPPING_LIST_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "购物清单草稿：新增填 items(shopping_list.v1)，增删改/标记完成填 operations(shopping_list_operation.v1)；不可提交空草稿。",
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
                "properties": _SHOPPING_ITEM_PROPERTIES,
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
                        "description": "create/update 同 items 项字段；set_done 填 done(boolean) 与可选 reason；delete 可填 reason。",
                        "additionalProperties": False,
                        "properties": {
                            **_SHOPPING_ITEM_PROPERTIES,
                            "done": {"type": "boolean"},
                        },
                    },
                },
            },
        },
    },
}

_MEAL_PLAN_ITEM_PROPERTIES: dict[str, Any] = {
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
}

MEAL_PLAN_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "餐食计划草稿：新增填 items(meal_plan.v1)，增删改/改状态填 operations(meal_plan_operation.v1)；不可提交空草稿。",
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
                "properties": _MEAL_PLAN_ITEM_PROPERTIES,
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
                        "description": "create/update 同 items 项字段；set_status 填 status(planned/skipped) 与可选 reason；delete 可填 reason。",
                        "additionalProperties": False,
                        "properties": {
                            **_MEAL_PLAN_ITEM_PROPERTIES,
                            "status": {"type": "string", "enum": ["planned", "skipped"]},
                        },
                    },
                },
            },
        },
        "source": {"type": "object"},
    },
}

_INGREDIENT_PROFILE_CREATE_PROPERTIES: dict[str, Any] = {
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
}

INGREDIENT_PROFILE_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "食材档案草稿：单个 create/update/transition_tracking_mode 填 action+payload（update/切换需 targetId+expectedRowVersion）；批量新增 2-5 个填 operations。",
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
            "description": "create/update 必填 name/category/default_unit/default_storage/default_expiry_mode；transition_tracking_mode 填 target_mode 及 resolution。",
            "additionalProperties": False,
            "properties": {
                **_INGREDIENT_PROFILE_CREATE_PROPERTIES,
                "target_mode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                "presence_resolution": {"type": ["object", "null"]},
                "exact_resolution": {"type": ["object", "null"]},
                "expected_ingredient_row_version": {"type": "integer", "minimum": 1},
                "expected_state_row_version": {"type": ["integer", "null"], "minimum": 1},
                "observed_batches": {"type": "array", "items": {"type": "object"}},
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
                        "description": "同顶层 payload 的 create 字段（name/category/default_unit/default_storage/default_expiry_mode 必填）。",
                        "additionalProperties": False,
                        "required": ["name", "category", "default_unit", "default_storage", "default_expiry_mode"],
                        "properties": _INGREDIENT_PROFILE_CREATE_PROPERTIES,
                    },
                },
            },
        },
    },
}

_MEAL_LOG_FOOD_ITEM_PROPERTIES: dict[str, Any] = {
    "foodId": {"type": "string", "minLength": 1},
    "name": {"type": "string", "maxLength": 80},
    "foodType": {"type": "string", "enum": FOOD_TYPE_VALUES},
    "servings": {"type": "number", "exclusiveMinimum": 0},
    "note": {"type": "string", "maxLength": 255},
    "rating": {"type": ["number", "null"], "minimum": 0.5, "maximum": 5},
    "deductStock": {"type": "boolean", "default": False},
    "stockQuantity": {"type": "string"},
    "stockUnit": {"type": "string", "minLength": 1, "maxLength": 32},
    "stockDefaultUnit": {"type": "string", "minLength": 1, "maxLength": 32},
    "stockConversionRatio": {"type": "string"},
    "stockCurrentQuantity": {"type": "string"},
    "stockAfterQuantity": {"type": "string"},
}

MEAL_LOG_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "餐食记录草稿：新增填 date/mealType/foods(meal_log.v1)，操作式填 action+payload(meal_log_operation.v1)；不可提交空草稿。",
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
                "properties": _MEAL_LOG_FOOD_ITEM_PROPERTIES,
            },
        },
        "notes": {"type": "string", "maxLength": 1000},
        "payload": {
            "type": "object",
            "description": "create 同顶层字段；update_details 填 notes/mood/participantUserIds/mediaIds；rate_food 填 foodEntryRatings[{id,rating}]；update_composition 填 foods[{entryId?,foodId,servings,note?}]。",
            "additionalProperties": False,
            "properties": {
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
                            **_MEAL_LOG_FOOD_ITEM_PROPERTIES,
                            "entryId": {"type": ["string", "null"]},
                            "note": {"type": "string", "maxLength": 500},
                        },
                    },
                },
                "notes": {"type": "string", "maxLength": 1000},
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
                "inventoryAdjustment": {"type": "string", "enum": ["none"]},
            },
        },
    },
}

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
        "做菜确认草稿输入：提供 recipeId、servings 及用户明确的 date/mealType；"
        "previewItems/shortages/inventoryBoundaries 由后端按库存重算，无需手写。"
    ),
    "additionalProperties": False,
    "required": ["draftType", "schemaVersion", "recipeId", "servings"],
    "properties": {
        **{
            key: value
            for key, value in RECIPE_COOK_DRAFT_SCHEMA["properties"].items()
            if key not in {"previewItems", "shortages", "inventoryBoundaries"}
        },
        "previewItems": {"type": "array"},
        "shortages": {"type": "array"},
        "inventoryBoundaries": {"type": "array"},
    },
}

_FOOD_PROFILE_FIELD_PROPERTIES: dict[str, Any] = {
    "name": {"type": "string", "minLength": 1, "maxLength": 80},
    "type": {
        "type": "string",
        "enum": FOOD_TYPE_VALUES,
        "description": "selfMade/takeout/diningOut/readyMade/instant/packaged。",
    },
    "category": {"type": "string", "minLength": 1, "maxLength": 80},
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
    "default_unit": {"type": "string", "maxLength": 20},
    "default_storage": {"type": "string", "enum": ["冷藏", "冷冻", "常温", ""]},
    "linked_ingredient_id": {"type": ["string", "null"]},
    "default_low_stock_threshold": {"type": ["number", "null"], "exclusiveMinimum": 0},
    "unit_conversions": {
        "type": "array",
        "maxItems": 20,
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["unit", "ratio_to_default"],
            "properties": {
                "unit": {"type": "string", "minLength": 1, "maxLength": 20},
                "ratio_to_default": {"type": "number", "exclusiveMinimum": 0},
            },
        },
    },
    "favorite": {"type": "boolean"},
    "recipe_id": {"type": ["string", "null"]},
    "media_ids": {"type": "array", "maxItems": 20, "items": {"type": "string"}},
}

FOOD_PROFILE_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "食物资料草稿：新增(food_profile.v1)必填 name/type/category；操作式(food_profile_operation.v1)填 action+payload"
        "（create/update 同顶层字段，update 需 targetId+expectedRowVersion；set_favorite 填 targetId 与 payload.favorite）。"
        "信息不足应先调用 human.request_input。"
    ),
    "additionalProperties": False,
    "required": ["draftType", "schemaVersion"],
    "properties": {
        "draftType": {"type": "string", "enum": ["food_profile"]},
        "schemaVersion": {"type": "string", "enum": ["food_profile.v1", "food_profile_operation.v1"]},
        "action": {"type": "string", "enum": ["create", "update", "set_favorite"]},
        "targetId": {"type": ["string", "null"]},
        "expectedRowVersion": {"type": ["integer", "null"], "minimum": 1},
        "before": {"type": ["object", "null"]},
        **_FOOD_PROFILE_FIELD_PROPERTIES,
        "payload": {
            "type": "object",
            "description": "create/update 同顶层食物字段（name/type/category 必填）；set_favorite 只填 favorite(boolean)。",
            "additionalProperties": False,
            "properties": _FOOD_PROFILE_FIELD_PROPERTIES,
        },
    },
}

INVENTORY_OPERATION_DRAFT_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "库存消耗/销毁草稿：支持食材（targetType='ingredient'+ingredientId）或成品/速食/包装食品"
        "（targetType='food'+foodId）；consume 可省略 inventoryItemId 由后端按批次扣减；"
        "dispose 必填真实 inventoryItemId；版本与 batchOptions 由后端固化。"
    ),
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
                "required": ["action"],
                "properties": {
                    "action": {"type": "string", "enum": ["consume", "dispose"]},
                    "targetType": {"type": "string", "enum": ["ingredient", "food"]},
                    "ingredientId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "ingredientName": {"type": ["string", "null"], "maxLength": 120},
                    "foodId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "foodName": {"type": ["string", "null"], "maxLength": 120},
                    "quantityTrackingMode": {"type": "string", "enum": ["track_quantity", "not_track_quantity"]},
                    "expectedIngredientRowVersion": {"type": ["integer", "null"], "minimum": 1},
                    "expectedFoodRowVersion": {"type": ["integer", "null"], "minimum": 1},
                    "stateId": {"type": ["string", "null"], "maxLength": 64},
                    "expectedStateRowVersion": {"type": ["integer", "null"], "minimum": 1},
                    "inventoryItemId": {"type": ["string", "null"], "maxLength": 64},
                    "expectedInventoryItemRowVersion": {"type": ["integer", "null"], "minimum": 1},
                    "quantity": {"type": ["number", "null"], "exclusiveMinimum": 0},
                    "disposeAll": {"type": "boolean"},
                    "unit": {"type": "string", "minLength": 1, "maxLength": 32},
                    "reason": {"type": "string", "maxLength": 255},
                    "image": {"type": ["object", "null"]},
                    "remainingQuantity": {"type": ["number", "null"], "minimum": 0},
                    "batchOptions": {"type": "array"},
                },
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
                "required": ["action"],
                "properties": {
                    "action": {"type": "string", "enum": ["consume", "dispose"]},
                    "targetType": {"type": "string", "enum": ["ingredient", "food"]},
                    "ingredientId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "ingredientName": {"type": ["string", "null"], "maxLength": 120},
                    "foodId": {"type": ["string", "null"], "minLength": 1, "maxLength": 64},
                    "foodName": {"type": ["string", "null"], "maxLength": 120},
                    "quantityTrackingMode": {
                        "type": "string",
                        "enum": ["track_quantity", "not_track_quantity"],
                        "description": "后端归一化草稿时固化的数量记录方式；模型不需要自行填写。",
                    },
                    "expectedIngredientRowVersion": {
                        "type": ["integer", "null"],
                        "minimum": 1,
                        "description": "后端归一化草稿时固化的食材库存集合版本；模型不需要自行填写。",
                    },
                    "expectedFoodRowVersion": {
                        "type": ["integer", "null"],
                        "minimum": 1,
                        "description": "后端归一化草稿时固化的成品食物库存集合版本；模型不需要自行填写。",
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
                    "disposeAll": {"type": "boolean"},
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
