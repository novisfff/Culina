from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.pool import NullPool, QueuePool

from app.models.domain import (
    Food,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    ShoppingListItem,
)


def probe_committed_mysql_ids(db: Session, statement: Any) -> tuple[bool, list[str]]:
    """Read committed scalar IDs on MySQL without taking gap locks or resetting the session snapshot.

    Returns ``(True, ids)`` when the caller can safely rely on session + probed IDs (including
    non-MySQL dialects where no separate committed-read probe is required), or ``(False, [])``
    when on MySQL without spare pool capacity so the caller can fall back to a current locking read.
    Intended only AFTER the owning parent entity PK is already locked ``FOR UPDATE``.
    """
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    dialect = getattr(engine, "dialect", None)
    if getattr(dialect, "name", None) != "mysql":
        return True, []
    pool = getattr(engine, "pool", None)
    if isinstance(pool, QueuePool):
        max_overflow = getattr(pool, "_max_overflow", 0)
        if max_overflow >= 0:
            capacity = pool.size() + max_overflow
            if capacity <= 1 or pool.checkedout() >= capacity:
                return False, []
    elif not isinstance(pool, NullPool):
        return False, []
    with engine.connect() as probe_conn:
        try:
            return True, [str(value) for value in probe_conn.execute(statement).scalars().all() if value]
        finally:
            probe_conn.rollback()


class InventoryTargetNotFoundError(ValueError):
    """Raised when a family-scoped lock set is incomplete (missing or cross-family)."""


@dataclass(slots=True)
class LockedInventoryTargets:
    ingredients: dict[str, Ingredient]
    foods: dict[str, Food]
    states_by_ingredient_id: dict[str, IngredientInventoryState]
    inventory_items: dict[str, InventoryItem]
    shopping_items: dict[str, ShoppingListItem]


def _unique_sorted_ids(ids: Iterable[str]) -> list[str]:
    return sorted({item_id for item_id in ids if item_id})


def lock_inventory_targets(
    db: Session,
    *,
    family_id: str,
    ingredient_ids: Iterable[str] = (),
    food_ids: Iterable[str] = (),
    state_ingredient_ids: Iterable[str] = (),
    optional_state_ingredient_ids: Iterable[str] = (),
    inventory_item_ids: Iterable[str] = (),
    shopping_item_ids: Iterable[str] = (),
) -> LockedInventoryTargets:
    """Lock inventory-related rows in the global parent-first order.

    Order: Ingredient → Food → IngredientInventoryState → InventoryItem → ShoppingListItem.
    InventoryOperation locking is handled by undo/history callers separately.
    """
    ordered_ingredient_ids = _unique_sorted_ids(ingredient_ids)
    ordered_food_ids = _unique_sorted_ids(food_ids)
    required_state_ingredient_ids = _unique_sorted_ids(state_ingredient_ids)
    ordered_state_ingredient_ids = sorted(
        {
            *required_state_ingredient_ids,
            *_unique_sorted_ids(optional_state_ingredient_ids),
        }
    )
    ordered_inventory_item_ids = _unique_sorted_ids(inventory_item_ids)
    ordered_shopping_item_ids = _unique_sorted_ids(shopping_item_ids)

    ingredients: dict[str, Ingredient] = {}
    if ordered_ingredient_ids:
        locked_ingredients = list(
            db.scalars(
                select(Ingredient)
                .with_hint(Ingredient, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    Ingredient.family_id == family_id,
                    Ingredient.id.in_(ordered_ingredient_ids),
                )
                .order_by(Ingredient.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(locked_ingredients) != len(ordered_ingredient_ids):
            raise InventoryTargetNotFoundError("食材不存在或不属于当前家庭")
        ingredients = {item.id: item for item in locked_ingredients}

    foods: dict[str, Food] = {}
    if ordered_food_ids:
        locked_foods = list(
            db.scalars(
                select(Food)
                .with_hint(Food, "FORCE INDEX (PRIMARY)", "mysql")
                .where(Food.family_id == family_id, Food.id.in_(ordered_food_ids))
                .order_by(Food.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(locked_foods) != len(ordered_food_ids):
            raise InventoryTargetNotFoundError("食物不存在或不属于当前家庭")
        foods = {item.id: item for item in locked_foods}

    states_by_ingredient_id: dict[str, IngredientInventoryState] = {}
    if ordered_state_ingredient_ids:
        locked_states = list(
            db.scalars(
                select(IngredientInventoryState)
                .where(
                    IngredientInventoryState.family_id == family_id,
                    IngredientInventoryState.ingredient_id.in_(ordered_state_ingredient_ids),
                )
                .order_by(IngredientInventoryState.ingredient_id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        states_by_ingredient_id = {item.ingredient_id: item for item in locked_states}
        if any(
            ingredient_id not in states_by_ingredient_id
            for ingredient_id in required_state_ingredient_ids
        ):
            raise InventoryTargetNotFoundError("库存状态不存在或不属于当前家庭")

    inventory_items: dict[str, InventoryItem] = {}
    if ordered_inventory_item_ids:
        # Never eager-load parent Ingredient/Food via selectinload on a locking
        # populate_existing=True query: SQLAlchemy propagates populate_existing to
        # the non-locking selectinload SELECT, which under MySQL REPEATABLE READ
        # overwrites already-locked parent rows with a stale snapshot.
        locked_items = list(
            db.scalars(
                select(InventoryItem)
                .with_hint(InventoryItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    InventoryItem.family_id == family_id,
                    InventoryItem.id.in_(ordered_inventory_item_ids),
                )
                .order_by(InventoryItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(locked_items) != len(ordered_inventory_item_ids):
            raise InventoryTargetNotFoundError("库存批次不存在或不属于当前家庭")
        for item in locked_items:
            if item.ingredient_id and item.ingredient_id in ingredients:
                set_committed_value(item, "ingredient", ingredients[item.ingredient_id])
            if item.food_id and item.food_id in foods:
                set_committed_value(item, "food", foods[item.food_id])
        inventory_items = {item.id: item for item in locked_items}

    shopping_items: dict[str, ShoppingListItem] = {}
    if ordered_shopping_item_ids:
        locked_shopping = list(
            db.scalars(
                select(ShoppingListItem)
                .with_hint(ShoppingListItem, "FORCE INDEX (PRIMARY)", "mysql")
                .where(
                    ShoppingListItem.family_id == family_id,
                    ShoppingListItem.id.in_(ordered_shopping_item_ids),
                )
                .order_by(ShoppingListItem.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(locked_shopping) != len(ordered_shopping_item_ids):
            raise InventoryTargetNotFoundError("采购项不存在或不属于当前家庭")
        shopping_items = {item.id: item for item in locked_shopping}

    return LockedInventoryTargets(
        ingredients=ingredients,
        foods=foods,
        states_by_ingredient_id=states_by_ingredient_id,
        inventory_items=inventory_items,
        shopping_items=shopping_items,
    )
