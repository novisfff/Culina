from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy import select

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.observability import error_codes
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

    canonical_unit = food_canonical_unit(food)
    return {
        "id": food.id,
        "name": food.name,
        "targetType": "food",
        "matchType": match_type,
        "matchReason": reasons,
        "rowVersion": row_version_int(food.row_version),
        "defaultUnit": canonical_unit,
        "supportedUnits": get_supported_units(canonical_unit, food.unit_conversions or []),
        "foodType": food.type.value if hasattr(food.type, "value") else str(food.type),
        "stockUnit": canonical_unit,
        "storageLocation": food_canonical_storage(food),
    }


def _load_exact_entities_by_normalized_names(
    context: ToolContext,
    model: type[Ingredient] | type[Food],
    normalized_names: set[str],
    *,
    food_types: set[str] | None = None,
) -> list[Ingredient] | list[Food]:
    """Match family entities using Python `_normalized_name` (whitespace-collapsed, casefolded).

    Using a narrow `(id, name)` lookup ensures SQLite and MySQL agree 100% on
    internal whitespace collapsing (e.g. 'Oat  Milk' == 'Oat Milk') so duplicate
    names can never bypass exact-uniqueness ambiguity detection.
    """
    if not normalized_names:
        return []
    id_name_stmt = select(model.id, model.name).where(
        model.family_id == context.family_id,
        model.archived_at.is_(None),
    )
    if model is Food and food_types is not None:
        id_name_stmt = id_name_stmt.where(Food.type.in_(food_types))
    matched_ids = [
        entity_id
        for entity_id, entity_name in context.db.execute(id_name_stmt).all()
        if _normalized_name(str(entity_name or "")) in normalized_names
    ]
    if not matched_ids:
        return []
    load_stmt = select(model).where(
        model.family_id == context.family_id,
        model.archived_at.is_(None),
        model.id.in_(matched_ids),
    )
    if model is Food and food_types is not None:
        load_stmt = load_stmt.where(Food.type.in_(food_types))
    return list(context.db.scalars(load_stmt))


def _resolve_items(
    context: ToolContext,
    payload: dict[str, Any],
    *,
    entity_type: Literal["ingredient", "food"],
    exact_entities: list[Ingredient] | list[Food],
    load_semantic_entities: Callable[[list[str]], list[Ingredient] | list[Food]],
    serialize_candidate: Callable[..., dict[str, Any]],
    search_limit: int | None = None,
    paginated_filter: bool = False,
) -> dict[str, Any]:
    limit = int(payload.get("limitPerItem") or 3)
    # Always fetch at least `limit + 1` rows from hybrid_search so `limitPerItem=1`
    # still detects ambiguity when multiple matches exist.
    page_size = max(limit + 1, int(search_limit or 0))
    max_pages = 5 if paginated_filter else 1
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
                all_matched: list[dict[str, Any]] = []
                seen_raw_ids: set[str] = set()
                seen_matched_ids: set[str] = set()
                for page_idx in range(max_pages):
                    search_result = hybrid_search(
                        context.db,
                        family_id=context.family_id,
                        user_id=context.user_id,
                        query=name,
                        scopes=[entity_type],
                        limit=page_size,
                        offset=page_idx * page_size,
                    )
                    raw_items = list(search_result.items or [])
                    if not raw_items:
                        break
                    search_items = [
                        item
                        for item in raw_items
                        if item.entity_type == entity_type and item.entity_id not in seen_raw_ids
                    ]
                    if not search_items:
                        break
                    seen_raw_ids.update(item.entity_id for item in search_items)
                    entities_by_id = {
                        entity.id: entity
                        for entity in load_semantic_entities([item.entity_id for item in search_items])
                    }
                    for item in search_items:
                        entity = entities_by_id.get(item.entity_id)
                        if entity is None or entity.id in seen_matched_ids:
                            continue
                        seen_matched_ids.add(entity.id)
                        all_matched.append(
                            serialize_candidate(
                                entity,
                                match_type=(
                                    "exact"
                                    if _normalized_name(entity.name) == normalized
                                    else "semantic"
                                ),
                                reasons=list(item.match_reason or []) or ["语义候选"],
                            )
                        )
                    if len(all_matched) >= limit + 1 or len(raw_items) < page_size:
                        break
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
    normalized_names = {_normalized_name(name) for name in names}
    exact_entities = _load_exact_entities_by_normalized_names(context, Ingredient, normalized_names)

    def load(ids: list[str]) -> list[Ingredient]:
        if not ids:
            return []
        return list(
            context.db.scalars(
                select(Ingredient).where(
                    Ingredient.family_id == context.family_id,
                    Ingredient.archived_at.is_(None),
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
    normalized_names = {_normalized_name(name) for name in names}
    exact_ingredients = _load_exact_entities_by_normalized_names(context, Ingredient, normalized_names)
    exact_foods = _load_exact_entities_by_normalized_names(
        context,
        Food,
        normalized_names,
        food_types=PURCHASABLE_FOOD_TYPES,
    )
    exact_by_name: dict[str, list[Ingredient | Food]] = {}
    for entity in [*exact_ingredients, *exact_foods]:
        exact_by_name.setdefault(_normalized_name(entity.name), []).append(entity)

    limit = int(payload.get("limitPerItem") or 3)
    page_size = max(limit * 4, 20)
    max_pages = 5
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
                all_matched: list[dict[str, Any]] = []
                seen_raw_keys: set[tuple[str, str]] = set()
                seen_matched_keys: set[tuple[str, str]] = set()
                for page_idx in range(max_pages):
                    search_result = hybrid_search(
                        context.db,
                        family_id=context.family_id,
                        user_id=context.user_id,
                        query=name,
                        scopes=["ingredient", "food"],
                        limit=page_size,
                        offset=page_idx * page_size,
                    )
                    raw_items = list(search_result.items or [])
                    if not raw_items:
                        break
                    fresh_items = [
                        item
                        for item in raw_items
                        if (item.entity_type, item.entity_id) not in seen_raw_keys
                    ]
                    if not fresh_items:
                        break
                    seen_raw_keys.update((item.entity_type, item.entity_id) for item in fresh_items)
                    ingredient_ids = [
                        item.entity_id for item in fresh_items if item.entity_type == "ingredient"
                    ]
                    food_ids = [item.entity_id for item in fresh_items if item.entity_type == "food"]
                    ingredients_by_id = {
                        entity.id: entity
                        for entity in context.db.scalars(
                            select(Ingredient).where(
                                Ingredient.family_id == context.family_id,
                                Ingredient.archived_at.is_(None),
                                Ingredient.id.in_(ingredient_ids),
                            )
                        )
                    } if ingredient_ids else {}
                    foods_by_id = {
                        entity.id: entity
                        for entity in context.db.scalars(
                            select(Food).where(
                                Food.family_id == context.family_id,
                                Food.archived_at.is_(None),
                                Food.type.in_(PURCHASABLE_FOOD_TYPES),
                                Food.id.in_(food_ids),
                            )
                        )
                    } if food_ids else {}
                    for item in fresh_items:
                        key = (item.entity_type, item.entity_id)
                        if key in seen_matched_keys:
                            continue
                        entity = (
                            ingredients_by_id.get(item.entity_id)
                            if item.entity_type == "ingredient"
                            else foods_by_id.get(item.entity_id)
                        )
                        if entity is None:
                            continue
                        seen_matched_keys.add(key)
                        match_type = "exact" if _normalized_name(entity.name) == normalized else "semantic"
                        reasons = list(item.match_reason or []) or ["语义候选"]
                        all_matched.append(
                            _ingredient_candidate(entity, match_type=match_type, reasons=reasons)
                            if isinstance(entity, Ingredient)
                            else _food_candidate(entity, match_type=match_type, reasons=reasons)
                        )
                    if len(all_matched) >= limit + 1 or len(raw_items) < page_size:
                        break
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
        "filteredByFoodTypes": {"type": "boolean"},
    },
}


def _summarize_batch_resolve(
    raw_results: list[dict[str, Any]],
    *,
    filtered_by_food_types: bool = False,
) -> dict[str, Any]:
    projected = [
        {
            "name": row["name"],
            "status": row["status"],
            "candidates": row["candidates"],
        }
        for row in raw_results
    ]
    summary: dict[str, Any] = {
        "results": projected,
        "exactCount": sum(1 for row in projected if row["status"] == "exact"),
        "missingNames": [row["name"] for row in projected if row["status"] == "missing"],
        "ambiguousNames": [row["name"] for row in projected if row["status"] == "ambiguous"],
    }
    if filtered_by_food_types:
        summary["filteredByFoodTypes"] = True
    return summary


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
    normalized_names = {_normalized_name(name) for name in names}
    raw_food_types = payload.get("foodTypes")
    # Food.type is a String(32) column (not SqlEnum); bind plain string values
    # so PyMySQL does not escape StrEnum instances as 'FoodType.PACKAGED'.
    allowed_types = (
        {FoodType(str(item)).value for item in raw_food_types if str(item) in FOOD_TYPE_VALUES}
        if isinstance(raw_food_types, list) and raw_food_types
        else None
    )

    exact_entities = _load_exact_entities_by_normalized_names(
        context,
        Food,
        normalized_names,
        food_types=allowed_types,
    )

    def load(ids: list[str]) -> list[Food]:
        if not ids:
            return []
        stmt = select(Food).where(
            Food.family_id == context.family_id,
            Food.archived_at.is_(None),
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
        paginated_filter=allowed_types is not None,
    )
    return _summarize_batch_resolve(
        resolved["results"],
        filtered_by_food_types=allowed_types is not None,
    )


CATALOG_RESOLVE_INPUT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "names"],
    "properties": {
        "kind": {
            "type": "string",
            "enum": ["ingredient", "food", "purchasable"],
            "description": (
                "解析目标类型：ingredient 仅解析食材档案；food 解析家庭食物资料（可配 foodTypes 过滤）；"
                "purchasable 同时解析食材档案与可采购成品食物（ready_made/instant/packaged，禁止传 foodTypes）。"
            ),
        },
        "names": {
            "type": "array",
            "minItems": 1,
            "maxItems": 30,
            "items": {"type": "string", "minLength": 1, "maxLength": 120},
            "description": "待批量解析的名称列表（1~30 项）；严格按输入顺序 1:1 返回，不去重折叠。",
        },
        "foodTypes": {
            "type": ["array", "null"],
            "minItems": 1,
            "maxItems": len(FOOD_TYPE_VALUES),
            "items": {"type": "string", "enum": sorted(FOOD_TYPE_VALUES)},
            "description": "可选：仅当 kind='food' 时允许传入，按食物类型过滤候选；kind='ingredient' 或 'purchasable' 禁止传入。",
        },
        "limitPerItem": {
            "type": ["integer", "null"],
            "minimum": 1,
            "maximum": 10,
            "description": "可选：每项最多返回候选数（1~10，默认 5）。",
        },
    },
}

CATALOG_RESOLVE_OUTPUT = {
    "type": "object",
    "required": ["kind", "results", "exactCount", "ambiguousCount", "missingCount", "missingNames", "ambiguousNames"],
    "additionalProperties": False,
    "properties": {
        "kind": {"type": "string", "enum": ["ingredient", "food", "purchasable"]},
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["index", "name", "status", "candidates"],
                "additionalProperties": False,
                "properties": {
                    "index": {"type": "integer", "minimum": 0},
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
        "ambiguousCount": {"type": "integer", "minimum": 0},
        "missingCount": {"type": "integer", "minimum": 0},
        "missingNames": {"type": "array", "items": {"type": "string"}},
        "ambiguousNames": {"type": "array", "items": {"type": "string"}},
        "filteredByFoodTypes": {"type": "boolean"},
    },
}


def catalog_resolve(context: ToolContext, payload: dict[str, Any]) -> dict[str, Any]:
    kind = str(payload.get("kind") or "").strip()
    if kind not in {"ingredient", "food", "purchasable"}:
        raise ToolExecutionError(
            f"不支持的解析类型 kind={kind!r}，仅支持 ingredient/food/purchasable。",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
        )
    raw_names = payload.get("names")
    if not isinstance(raw_names, list) or not raw_names:
        raise ToolExecutionError(
            "names 必须为非空字符串数组（1~30 项）。",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
        )
    names: list[str] = []
    for idx, raw in enumerate(raw_names):
        cleaned = str(raw or "").strip()
        if not cleaned:
            raise ToolExecutionError(
                f"names[{idx}] 不能为空白字符串。",
                code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
            )
        names.append(cleaned)
    raw_food_types = payload.get("foodTypes")
    if raw_food_types is not None and kind != "food":
        raise ToolExecutionError(
            f"kind={kind!r} 不支持传入 foodTypes（仅 kind='food' 允许按食物类型过滤；kind='purchasable' 固定限定可采购类型）。",
            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
        )
    limit = int(payload.get("limitPerItem") or 5)

    filtered_by_food_types = False
    if kind == "ingredient":
        wrapped = {
            "items": [{"clientKey": f"item-{idx}", "name": name} for idx, name in enumerate(names)],
            "limitPerItem": limit,
        }
        raw_results = ingredient_resolve_candidates(context, wrapped)["results"]
    elif kind == "purchasable":
        wrapped = {
            "items": [{"clientKey": f"item-{idx}", "name": name} for idx, name in enumerate(names)],
            "limitPerItem": limit,
        }
        raw_results = purchasable_resolve_candidates(context, wrapped)["results"]
    else:
        food_res = food_batch_resolve(
            context,
            {
                "names": names,
                "limitPerItem": limit,
                **({"foodTypes": raw_food_types} if raw_food_types is not None else {}),
            },
        )
        raw_results = food_res["results"]
        filtered_by_food_types = bool(food_res.get("filteredByFoodTypes"))

    projected = [
        {
            "index": idx,
            "name": row["name"],
            "status": row["status"],
            "candidates": row["candidates"],
        }
        for idx, row in enumerate(raw_results)
    ]
    missing_names = [row["name"] for row in projected if row["status"] == "missing"]
    ambiguous_names = [row["name"] for row in projected if row["status"] == "ambiguous"]
    output: dict[str, Any] = {
        "kind": kind,
        "results": projected,
        "exactCount": sum(1 for row in projected if row["status"] == "exact"),
        "ambiguousCount": len(ambiguous_names),
        "missingCount": len(missing_names),
        "missingNames": missing_names,
        "ambiguousNames": ambiguous_names,
    }
    if filtered_by_food_types:
        output["filteredByFoodTypes"] = True
    return output


def register_resolution_tools(registry: ToolRegistry) -> None:
    register_tool(
        registry,
        name="catalog.resolve",
        display_name="批量解析食材/食物候选",
        description=(
            "按 kind(ingredient/food/purchasable) 单次批量解析最多 30 个名称，"
            "严格按输入顺序 1:1 返回 exact/candidate/ambiguous/missing；"
            "仅 exact 唯一精确匹配可直接绑定，其余需用户确认或建档。"
        ),
        side_effect="read",
        handler=catalog_resolve,
        input_schema=CATALOG_RESOLVE_INPUT,
        output_schema=CATALOG_RESOLVE_OUTPUT,
        requires_followup=True,
        followup_hint="批量解析后仅 exact 可直接绑定；ambiguous 或 candidate 需请用户选择，missing 需进入建档 handoff 或明确处理。",
    )
