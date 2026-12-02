from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy import func, select

from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.common import register_tool, row_version_int
from app.ai.tools.registry import ToolRegistry
from app.core.enums import FOOD_TYPE_VALUES, FoodType
from app.models.domain import Food, Ingredient
from app.services.ingredient_units import get_supported_units
from app.services.search.hybrid import hybrid_search


RESOLVE_CANDIDATES_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items"],
    "properties": {
        "items": {
            "type": "array",
            "minItems": 1,
            "maxItems": 30,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["clientKey", "name"],
                "properties": {
                    "clientKey": {"type": "string", "minLength": 1, "maxLength": 64},
                    "name": {"type": "string", "minLength": 1, "maxLength": 120},
                },
            },
        },
        "limitPerItem": {"type": "integer", "minimum": 1, "maximum": 5},
    },
}

RESOLUTION_CANDIDATE_OUTPUT = {
    "type": "object",
    "required": ["id", "name", "targetType", "matchType", "matchReason", "rowVersion"],
    "properties": {
        "id": {"type": "string"},
        "name": {"type": "string"},
        "targetType": {"type": "string", "enum": ["ingredient", "food"]},
        "matchType": {"type": "string", "enum": ["exact", "semantic"]},
        "matchReason": {"type": "array", "items": {"type": "string"}},
        "rowVersion": {"type": "integer", "minimum": 1},
        "defaultUnit": {"type": ["string", "null"]},
        "supportedUnits": {"type": "array", "items": {"type": "string"}},
        "quantityTrackingMode": {"type": ["string", "null"]},
        "foodType": {"type": ["string", "null"]},
        "stockUnit": {"type": ["string", "null"]},
        "storageLocation": {"type": ["string", "null"]},
    },
}

RESOLVE_CANDIDATES_OUTPUT = {
    "type": "object",
    "required": ["results"],
    "additionalProperties": False,
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["clientKey", "name", "status", "candidates"],
                "additionalProperties": False,
                "properties": {
                    "clientKey": {"type": "string"},
                    "name": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["exact", "candidate", "ambiguous", "missing"],
                    },
                    "candidates": {
                        "type": "array",
                        "items": RESOLUTION_CANDIDATE_OUTPUT,
                    },
                },
            },
        }
    },
}


def _normalized_name(value: str) -> str:
    return " ".join(value.split()).casefold()


def _status(
    candidates: list[dict[str, Any]],
    *,
    force_ambiguous: bool = False,
) -> Literal["exact", "candidate", "ambiguous", "missing"]:
    if not candidates:
        return "missing"
    if force_ambiguous:
        return "ambiguous"
    if len(candidates) == 1 and candidates[0]["matchType"] == "exact":
        return "exact"
    if len(candidates) == 1:
        return "candidate"
    return "ambiguous"


def _ingredient_candidate(
    ingredient: Ingredient,
    *,
    match_type: str,
    reasons: list[str],
) -> dict[str, Any]:
    return {
        "id": ingredient.id,
        "name": ingredient.name,
        "targetType": "ingredient",
        "matchType": match_type,
        "matchReason": reasons,
        "rowVersion": row_version_int(ingredient.row_version),
        "defaultUnit": ingredient.default_unit,
        "supportedUnits": get_supported_units(ingredient.default_unit, ingredient.unit_conversions),
        "quantityTrackingMode": (
            ingredient.quantity_tracking_mode.value
            if hasattr(ingredient.quantity_tracking_mode, "value")
            else str(ingredient.quantity_tracking_mode)
        ),
    }


def _food_candidate(
    food: Food,
    *,
    match_type: str,
    reasons: list[str],
) -> dict[str, Any]:
    from app.services.food_inventory import food_canonical_storage, food_canonical_unit

    return {
        "id": food.id,
        "name": food.name,
        "targetType": "food",
        "matchType": match_type,
        "matchReason": reasons,
        "rowVersion": row_version_int(food.row_version),
        "foodType": food.type.value if hasattr(food.type, "value") else str(food.type),
        "stockUnit": food_canonical_unit(food),
        "storageLocation": food_canonical_storage(food),
    }


def _resolve_items(
    context: ToolContext,
    payload: dict[str, Any],
    *,
    entity_type: Literal["ingredient", "food"],
    exact_entities: list[Ingredient] | list[Food],
    load_semantic_entities: Callable[[list[str]], list[Ingredient] | list[Food]],
    serialize_candidate: Callable[..., dict[str, Any]],
    search_limit: int | None = None,
) -> dict[str, Any]:
    limit = int(payload.get("limitPerItem") or 3)
    effective_search_limit = max(limit, int(search_limit or limit))
    exact_by_name: dict[str, list[Ingredient | Food]] = {}
    for entity in exact_entities:
        exact_by_name.setdefault(_normalized_name(entity.name), []).append(entity)

    semantic_cache: dict[str, tuple[list[dict[str, Any]], bool]] = {}
    results: list[dict[str, Any]] = []
    for raw in payload["items"]:
        client_key = str(raw["clientKey"]).strip()
        name = str(raw["name"]).strip()
        normalized = _normalized_name(name)
        exact_all = exact_by_name.get(normalized, [])
        force_ambiguous = len(exact_all) > 1
        exact = exact_all[:limit]
        candidates = [
            serialize_candidate(entity, match_type="exact", reasons=["名称完全匹配"])
            for entity in exact
        ]
        if not candidates:
            cached = semantic_cache.get(normalized)
            if cached is None:
                search_result = hybrid_search(
                    context.db,
                    family_id=context.family_id,
                    user_id=context.user_id,
                    query=name,
                    scopes=[entity_type],
                    limit=effective_search_limit,
                    offset=0,
                )
                search_items = [item for item in search_result.items if item.entity_type == entity_type]
                entities_by_id = {
                    entity.id: entity
                    for entity in load_semantic_entities([item.entity_id for item in search_items])
                }
                all_matched = [
                    serialize_candidate(
                        entities_by_id[item.entity_id],
                        match_type=(
                            "exact"
                            if _normalized_name(entities_by_id[item.entity_id].name) == normalized
                            else "semantic"
                        ),
                        reasons=list(item.match_reason or []) or ["语义候选"],
                    )
                    for item in search_items
                    if item.entity_id in entities_by_id
                ]
                semantic_ambiguous = len(all_matched) > 1
                cached = (all_matched[:limit], semantic_ambiguous)
                semantic_cache[normalized] = cached
            candidates, force_ambiguous = cached
        results.append(
            {
                "clientKey": client_key,
                "name": name,
                "status": _status(candidates, force_ambiguous=force_ambiguous),
                "candidates": candidates,
            }
        )
    return {"results": results}


def ingredient_resolve_candidates(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    names = [str(item["name"]).strip() for item in payload["items"]]
    normalized_names = list({_normalized_name(name) for name in names})
    exact_entities = list(
        context.db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == context.family_id,
                func.lower(func.trim(Ingredient.name)).in_(normalized_names),
            )
        )
    )

    def load(ids: list[str]) -> list[Ingredient]:
        if not ids:
            return []
        return list(
            context.db.scalars(
                select(Ingredient).where(
                    Ingredient.family_id == context.family_id,
                    Ingredient.id.in_(ids),
                )
            )
        )

    return _resolve_items(
        context,
        payload,
        entity_type="ingredient",
        exact_entities=exact_entities,
        load_semantic_entities=load,
        serialize_candidate=_ingredient_candidate,
    )


PURCHASABLE_FOOD_TYPES = {
    FoodType.READY_MADE.value,
    FoodType.INSTANT.value,
    FoodType.PACKAGED.value,
}


def purchasable_resolve_candidates(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    names = [str(item["name"]).strip() for item in payload["items"]]
    normalized_names = list({_normalized_name(name) for name in names})
    exact_ingredients = list(
        context.db.scalars(
            select(Ingredient).where(
                Ingredient.family_id == context.family_id,
                func.lower(func.trim(Ingredient.name)).in_(normalized_names),
            )
        )
    )
    exact_foods = list(
        context.db.scalars(
            select(Food).where(
                Food.family_id == context.family_id,
                Food.type.in_(PURCHASABLE_FOOD_TYPES),
                func.lower(func.trim(Food.name)).in_(normalized_names),
            )
        )
    )
    exact_by_name: dict[str, list[Ingredient | Food]] = {}
    for entity in [*exact_ingredients, *exact_foods]:
        exact_by_name.setdefault(_normalized_name(entity.name), []).append(entity)

    limit = int(payload.get("limitPerItem") or 3)
    search_limit = max(limit * 4, 20)
    semantic_cache: dict[str, tuple[list[dict[str, Any]], bool]] = {}
    results: list[dict[str, Any]] = []
    for raw in payload["items"]:
        client_key = str(raw["clientKey"]).strip()
        name = str(raw["name"]).strip()
        normalized = _normalized_name(name)
        exact_all = exact_by_name.get(normalized, [])
        force_ambiguous = len(exact_all) > 1
        exact = exact_all[:limit]
        candidates = [
            (
                _ingredient_candidate(entity, match_type="exact", reasons=["名称完全匹配"])
                if isinstance(entity, Ingredient)
                else _food_candidate(entity, match_type="exact", reasons=["名称完全匹配"])
            )
            for entity in exact
        ]
        if not candidates:
            cached = semantic_cache.get(normalized)
            if cached is None:
                search_result = hybrid_search(
                    context.db,
                    family_id=context.family_id,
                    user_id=context.user_id,
                    query=name,
                    scopes=["ingredient", "food"],
                    limit=search_limit,
                    offset=0,
                )
                ingredient_ids = [
                    item.entity_id for item in search_result.items if item.entity_type == "ingredient"
                ]
                food_ids = [item.entity_id for item in search_result.items if item.entity_type == "food"]
                ingredients_by_id = {
                    entity.id: entity
                    for entity in context.db.scalars(
                        select(Ingredient).where(
                            Ingredient.family_id == context.family_id,
                            Ingredient.id.in_(ingredient_ids),
                        )
                    )
                } if ingredient_ids else {}
                foods_by_id = {
                    entity.id: entity
                    for entity in context.db.scalars(
                        select(Food).where(
                            Food.family_id == context.family_id,
                            Food.type.in_(PURCHASABLE_FOOD_TYPES),
                            Food.id.in_(food_ids),
                        )
                    )
                } if food_ids else {}
                all_matched: list[dict[str, Any]] = []
                for item in search_result.items:
                    entity = (
                        ingredients_by_id.get(item.entity_id)
                        if item.entity_type == "ingredient"
                        else foods_by_id.get(item.entity_id)
                    )
                    if entity is None:
                        continue
                    match_type = "exact" if _normalized_name(entity.name) == normalized else "semantic"
                    reasons = list(item.match_reason or []) or ["语义候选"]
                    all_matched.append(
                        _ingredient_candidate(entity, match_type=match_type, reasons=reasons)
                        if isinstance(entity, Ingredient)
                        else _food_candidate(entity, match_type=match_type, reasons=reasons)
                    )
                cached = (all_matched[:limit], len(all_matched) > 1)
                semantic_cache[normalized] = cached
            candidates, force_ambiguous = cached
        results.append(
            {
                "clientKey": client_key,
                "name": name,
                "status": _status(candidates, force_ambiguous=force_ambiguous),
                "candidates": candidates,
            }
        )
    return {"results": results}


BATCH_RESOLVE_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["names"],
    "properties": {
        "names": {
            "type": "array",
            "minItems": 1,
            "maxItems": 30,
            "items": {"type": "string", "minLength": 1, "maxLength": 120},
        },
        "limitPerItem": {"type": "integer", "minimum": 1, "maximum": 5},
    },
}

FOOD_BATCH_RESOLVE_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["names"],
    "properties": {
        "names": {
            "type": "array",
            "minItems": 1,
            "maxItems": 30,
            "items": {"type": "string", "minLength": 1, "maxLength": 120},
        },
        "limitPerItem": {"type": "integer", "minimum": 1, "maximum": 5},
        "foodTypes": {
            "type": "array",
            "minItems": 1,
            "maxItems": len(FOOD_TYPE_VALUES),
            "items": {"type": "string", "enum": sorted(FOOD_TYPE_VALUES)},
        },
    },
}

BATCH_RESOLVE_OUTPUT = {
    "type": "object",
    "required": ["results", "exactCount", "missingNames", "ambiguousNames"],
    "additionalProperties": False,
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "status", "candidates"],
                "additionalProperties": False,
                "properties": {
                    "name": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["exact", "candidate", "ambiguous", "missing"],
                    },
                    "candidates": {
                        "type": "array",
                        "items": RESOLUTION_CANDIDATE_OUTPUT,
                    },
                },
            },
        },
        "exactCount": {"type": "integer", "minimum": 0},
        "missingNames": {"type": "array", "items": {"type": "string"}},
        "ambiguousNames": {"type": "array", "items": {"type": "string"}},
    },
}


def _summarize_batch_resolve(raw_results: list[dict[str, Any]]) -> dict[str, Any]:
    projected = [
        {
            "name": row["name"],
            "status": row["status"],
            "candidates": row["candidates"],
        }
        for row in raw_results
    ]
    return {
        "results": projected,
        "exactCount": sum(1 for row in projected if row["status"] == "exact"),
        "missingNames": [row["name"] for row in projected if row["status"] == "missing"],
        "ambiguousNames": [row["name"] for row in projected if row["status"] == "ambiguous"],
    }


def ingredient_batch_resolve(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    names = [str(item).strip() for item in payload["names"] if str(item).strip()]
    wrapped = {
        "items": [
            {"clientKey": f"ing-{idx}", "name": name}
            for idx, name in enumerate(names, start=1)
        ],
        "limitPerItem": int(payload.get("limitPerItem") or 3),
    }
    resolved = ingredient_resolve_candidates(context, wrapped)
    return _summarize_batch_resolve(resolved["results"])


def food_batch_resolve(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    names = [str(item).strip() for item in payload["names"] if str(item).strip()]
    normalized_names = list({_normalized_name(name) for name in names})
    raw_food_types = payload.get("foodTypes")
    # Food.type is a String(32) column (not SqlEnum); bind plain string values
    # so PyMySQL does not escape StrEnum instances as 'FoodType.PACKAGED'.
    allowed_types = (
        {FoodType(str(item)).value for item in raw_food_types if str(item) in FOOD_TYPE_VALUES}
        if isinstance(raw_food_types, list) and raw_food_types
        else None
    )

    exact_stmt = select(Food).where(
        Food.family_id == context.family_id,
        func.lower(func.trim(Food.name)).in_(normalized_names),
    )
    if allowed_types is not None:
        exact_stmt = exact_stmt.where(Food.type.in_(allowed_types))
    exact_entities = list(context.db.scalars(exact_stmt))

    def load(ids: list[str]) -> list[Food]:
        if not ids:
            return []
        stmt = select(Food).where(
            Food.family_id == context.family_id,
            Food.id.in_(ids),
        )
        if allowed_types is not None:
            stmt = stmt.where(Food.type.in_(allowed_types))
        return list(context.db.scalars(stmt))

    limit = int(payload.get("limitPerItem") or 3)
    wrapped = {
        "items": [
            {"clientKey": f"food-{idx}", "name": name}
            for idx, name in enumerate(names, start=1)
        ],
        "limitPerItem": limit,
    }
    resolved = _resolve_items(
        context,
        wrapped,
        entity_type="food",
        exact_entities=exact_entities,
        load_semantic_entities=load,
        serialize_candidate=_food_candidate,
        search_limit=max(limit * 4, 20) if allowed_types is not None else limit,
    )
    return _summarize_batch_resolve(resolved["results"])


def register_resolution_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="ingredient.resolve_candidates",
        display_name="批量解析食材候选",
        description="批量解析当前家庭食材候选；仅名称完全匹配可直接绑定，其他结果需要用户确认。",
        side_effect="read",
        handler=ingredient_resolve_candidates,
        input_schema=RESOLVE_CANDIDATES_INPUT,
        output_schema=RESOLVE_CANDIDATES_OUTPUT,
        requires_followup=True,
        followup_hint="遇到 ambiguous 必须请用户选择，遇到 missing 必须进入食材档案 handoff。",
    )
    register_tool(
        registry,
        name="ingredient.batch_resolve",
        display_name="按名称批量解析食材",
        description="单次按名称列表批量解析最多 30 个当前家庭食材，返回精确匹配、语义候选与缺失项。",
        side_effect="read",
        handler=ingredient_batch_resolve,
        input_schema=BATCH_RESOLVE_INPUT,
        output_schema=BATCH_RESOLVE_OUTPUT,
        requires_followup=True,
        followup_hint="批量解析后仅 exact 可直接绑定；ambiguous 或 candidate 需请用户确认，missing 需进入建档或明确处理。",
    )
    register_tool(
        registry,
        name="food.batch_resolve",
        display_name="按名称批量解析食物",
        description="单次按名称列表批量解析最多 30 个当前家庭食物资料（支持可选 foodTypes 过滤），返回精确匹配、语义候选与缺失项。",
        side_effect="read",
        handler=food_batch_resolve,
        input_schema=FOOD_BATCH_RESOLVE_INPUT,
        output_schema=BATCH_RESOLVE_OUTPUT,
        requires_followup=True,
        followup_hint="批量解析后仅 exact 可直接绑定；ambiguous 或 candidate 需请用户确认，missing 需进入食物资料 handoff 或明确处理。",
    )
    register_tool(
        registry,
        name="purchasable.resolve_candidates",
        display_name="批量解析可购买候选",
        description="批量解析当前家庭食材及可购买成品候选；语义候选不得自动绑定。",
        side_effect="read",
        handler=purchasable_resolve_candidates,
        input_schema=RESOLVE_CANDIDATES_INPUT,
        output_schema=RESOLVE_CANDIDATES_OUTPUT,
        requires_followup=True,
        followup_hint="遇到 ambiguous 必须请用户选择，遇到 missing 必须进入对应资料 handoff。",
    )
