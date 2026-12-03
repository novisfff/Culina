from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.enums import (
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryStatus,
    InventoryTargetType,
)
from app.models.domain import (
    Base,
    Family,
    Food,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    ShoppingListItem,
    User,
)
from app.services.food_inventory import load_food_stock_summary
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    lock_inventory_targets,
)
from app.services.inventory_operations import (
    consume_food_inventory,
    consume_ingredient_inventory,
    create_food_inventory_batch,
    create_inventory_batch,
    dispose_food_inventory_quantity,
    dispose_inventory_quantity,
)
from app.services.inventory_versions import (
    InventoryConflictError,
    bump_ingredient_collection,
    require_expected_version,
)


@pytest.fixture()
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    with SessionLocal() as session:
        family = Family(id="family-version", name="版本家庭", motto="", location="")
        user = User(
            id="user-version",
            username="version-user",
            display_name="版本用户",
            avatar_seed="",
            is_active=True,
        )
        ingredient = Ingredient(
            id="ingredient-tomato",
            family_id=family.id,
            name="番茄",
            category="蔬菜",
            default_unit="个",
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.NONE,
            unit_conversions=[],
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            notes="",
            created_by=user.id,
            updated_by=user.id,
        )
        food = Food(
            id="food-yogurt",
            family_id=family.id,
            name="酸奶",
            type=FoodType.READY_MADE.value,
            category="饮品",
            flavor_tags=[],
            scene_tags=[],
            suitable_meal_types=["breakfast"],
            source_name="",
            purchase_source="",
            scene="",
            notes="",
            routine_note="",
            default_unit="盒",
            default_storage="冷藏",
            favorite=False,
            created_by=user.id,
            updated_by=user.id,
        )
        food_batch = InventoryItem(
            id="inv-food-yogurt-init",
            family_id=family.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=food.id,
            quantity=Decimal("2"),
            consumed_quantity=Decimal("0"),
            disposed_quantity=Decimal("0"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=date(2026, 7, 10),
            expiry_date=date(2026, 7, 18),
            storage_location="冷藏",
            notes="",
            low_stock_threshold=Decimal("0"),
            created_by=user.id,
            updated_by=user.id,
        )
        shopping = ShoppingListItem(
            id="shopping-tomato",
            family_id=family.id,
            ingredient_id=ingredient.id,
            food_id=None,
            title="番茄",
            quantity=Decimal("2"),
            unit="个",
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            display_label=None,
            reason="测试",
            done=False,
            created_by=user.id,
            updated_by=user.id,
        )
        session.add_all([family, user, ingredient, food, food_batch, shopping])
        session.commit()
        yield session


def _reload_ingredient(db: Session, ingredient_id: str = "ingredient-tomato") -> Ingredient:
    ingredient = db.get(Ingredient, ingredient_id)
    assert ingredient is not None
    db.refresh(ingredient)
    return ingredient


def _reload_item(db: Session, item_id: str) -> InventoryItem:
    item = db.get(InventoryItem, item_id)
    assert item is not None
    db.refresh(item)
    return item


def test_require_expected_version_rejects_stale_before_mutation(db: Session) -> None:
    ingredient = _reload_ingredient(db)
    assert ingredient.row_version == 1
    with pytest.raises(InventoryConflictError) as raised:
        require_expected_version(
            ingredient,
            99,
            entity_type="ingredient",
            entity_id=ingredient.id,
        )
    error = raised.value
    assert error.code == "stale_version"
    assert error.conflicts == [
        {
            "entity_type": "ingredient",
            "entity_id": ingredient.id,
            "expected_row_version": 99,
            "current_row_version": 1,
        }
    ]
    assert ingredient.row_version == 1
    assert ingredient.updated_by == "user-version"


def test_bump_ingredient_collection_advances_exactly_once(db: Session) -> None:
    ingredient = _reload_ingredient(db)
    before = ingredient.row_version
    bump_ingredient_collection(ingredient, user_id="user-version")
    db.flush()
    db.refresh(ingredient)
    assert ingredient.row_version == before + 1
    assert ingredient.updated_by == "user-version"


def test_create_consume_dispose_bump_parent_and_child_versions(db: Session) -> None:
    ingredient = _reload_ingredient(db)
    before = ingredient.row_version

    item = create_inventory_batch(
        db,
        family_id="family-version",
        user_id="user-version",
        ingredient=ingredient,
        quantity=Decimal("5"),
        unit="个",
        status=InventoryStatus.FRESH,
        purchase_date=date(2026, 7, 1),
        expiry_date=date(2026, 7, 10),
        storage_location="冷藏",
    )
    db.flush()
    db.refresh(ingredient)
    db.refresh(item)
    assert item.row_version == 1
    assert ingredient.row_version == before + 1
    after_create = ingredient.row_version
    item_before = item.row_version

    consume_ingredient_inventory(
        db,
        family_id="family-version",
        user_id="user-version",
        ingredient=ingredient,
        quantity=Decimal("2"),
        unit="个",
        today=date(2026, 7, 2),
    )
    db.flush()
    db.refresh(ingredient)
    changed_item = _reload_item(db, item.id)
    assert ingredient.row_version == after_create + 1
    assert changed_item.row_version == item_before + 1
    after_consume = ingredient.row_version
    item_before = changed_item.row_version

    dispose_inventory_quantity(
        db,
        family_id="family-version",
        user_id="user-version",
        item=changed_item,
        quantity=Decimal("1"),
        unit="个",
        reason="测试销毁",
    )
    db.flush()
    db.refresh(ingredient)
    disposed_item = _reload_item(db, item.id)
    assert ingredient.row_version == after_consume + 1
    assert disposed_item.row_version == item_before + 1
    assert disposed_item.consumed_quantity == Decimal("2")
    assert disposed_item.disposed_quantity == Decimal("1")


def test_food_stock_mutations_advance_food_row_version(db: Session) -> None:
    food = db.get(Food, "food-yogurt")
    assert food is not None
    assert food.row_version == 1

    create_food_inventory_batch(
        db,
        family_id="family-version",
        user_id="user-version",
        food=food,
        quantity=Decimal("1"),
        unit="盒",
        expiry_date=date(2026, 7, 20),
        purchase_source="盒马",
        storage_location="冷藏",
        purchase_date=date(2026, 7, 10),
    )
    db.refresh(food)
    assert load_food_stock_summary(db, family_id="family-version", food=food, today=date(2026, 7, 10)).total_quantity == Decimal("3")
    assert food.row_version == 2

    consume_food_inventory(
        db,
        family_id="family-version",
        user_id="user-version",
        food=food,
        quantity=Decimal("1"),
        unit="盒",
        today=date(2026, 7, 10),
    )
    db.refresh(food)
    assert load_food_stock_summary(db, family_id="family-version", food=food, today=date(2026, 7, 10)).total_quantity == Decimal("2")
    assert food.row_version == 3

    dispose_food_inventory_quantity(
        db,
        family_id="family-version",
        user_id="user-version",
        food=food,
        quantity=Decimal("1"),
        unit="盒",
        reason="破损",
        today=date(2026, 7, 10),
    )
    db.refresh(food)
    assert load_food_stock_summary(db, family_id="family-version", food=food, today=date(2026, 7, 10)).total_quantity == Decimal("1")
    assert food.row_version == 4


def test_shopping_edit_advances_shopping_row_version(db: Session) -> None:
    item = db.get(ShoppingListItem, "shopping-tomato")
    assert item is not None
    assert item.row_version == 1
    item.quantity = Decimal("5")
    item.updated_by = "user-version"
    db.flush()
    db.refresh(item)
    assert item.row_version == 2


def test_lock_inventory_targets_orders_and_rejects_missing(db: Session) -> None:
    ingredient = _reload_ingredient(db)
    item = create_inventory_batch(
        db,
        family_id="family-version",
        user_id="user-version",
        ingredient=ingredient,
        quantity=Decimal("3"),
        unit="个",
        status=InventoryStatus.FRESH,
        purchase_date=date(2026, 7, 1),
        expiry_date=None,
        storage_location="冷藏",
    )
    db.flush()

    locked = lock_inventory_targets(
        db,
        family_id="family-version",
        ingredient_ids=[ingredient.id],
        food_ids=["food-yogurt"],
        inventory_item_ids=[item.id],
        shopping_item_ids=["shopping-tomato"],
    )
    assert set(locked.ingredients) == {ingredient.id}
    assert set(locked.foods) == {"food-yogurt"}
    assert set(locked.inventory_items) == {item.id}
    assert set(locked.shopping_items) == {"shopping-tomato"}

    with pytest.raises(InventoryTargetNotFoundError):
        lock_inventory_targets(
            db,
            family_id="family-version",
            inventory_item_ids=[item.id, "inventory-missing"],
        )


def test_lock_inventory_targets_does_not_reselect_locked_parents(db: Session) -> None:
    """Locking InventoryItem rows must reuse already-locked parents without secondary selectinload SELECTs."""
    ingredient = _reload_ingredient(db)
    ingredient_item = create_inventory_batch(
        db,
        family_id="family-version",
        user_id="user-version",
        ingredient=ingredient,
        quantity=Decimal("3"),
        unit="个",
        status=InventoryStatus.FRESH,
        purchase_date=date(2026, 7, 1),
        expiry_date=None,
        storage_location="冷藏",
    )
    food_item = InventoryItem(
        id="inventory-food-lock-check",
        family_id="family-version",
        target_type=InventoryTargetType.FOOD.value,
        ingredient_id=None,
        food_id="food-yogurt",
        quantity=Decimal("4"),
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit="杯",
        entered_quantity=Decimal("4"),
        entered_unit="杯",
        status=InventoryStatus.FRESH,
        purchase_date=date(2026, 7, 1),
        expiry_date=None,
        storage_location="冷藏",
        created_by="user-version",
        updated_by="user-version",
    )
    db.add(food_item)
    db.commit()

    statements: list[str] = []

    def _record_sql(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", _record_sql)
    try:
        locked = lock_inventory_targets(
            db,
            family_id="family-version",
            ingredient_ids=[ingredient.id],
            food_ids=["food-yogurt"],
            inventory_item_ids=[ingredient_item.id, food_item.id],
        )
        assert locked.inventory_items[ingredient_item.id].ingredient is locked.ingredients[ingredient.id]
        assert locked.inventory_items[food_item.id].food is locked.foods["food-yogurt"]
        assert not db.dirty
    finally:
        event.remove(engine, "before_cursor_execute", _record_sql)

    ingredient_selects = [stmt for stmt in statements if "FROM ingredients" in stmt]
    food_selects = [stmt for stmt in statements if "FROM foods" in stmt]
    assert len(ingredient_selects) == 1, ingredient_selects
    assert len(food_selects) == 1, food_selects


def test_lock_inventory_targets_allows_optional_missing_state_and_returns_existing_state(
    db: Session,
) -> None:
    ingredient = _reload_ingredient(db)

    locked_without_state = lock_inventory_targets(
        db,
        family_id="family-version",
        ingredient_ids=[ingredient.id],
        optional_state_ingredient_ids=[ingredient.id],
    )
    assert locked_without_state.states_by_ingredient_id == {}

    with pytest.raises(InventoryTargetNotFoundError):
        lock_inventory_targets(
            db,
            family_id="family-version",
            ingredient_ids=[ingredient.id],
            state_ingredient_ids=[ingredient.id],
        )

    state = IngredientInventoryState(
        id="inventory-state-tomato",
        family_id="family-version",
        ingredient_id=ingredient.id,
        availability_level=InventoryAvailabilityLevel.LOW,
        inventory_status=InventoryStatus.FRESH,
        storage_location="冷藏",
        notes="",
        created_by="user-version",
        updated_by="user-version",
    )
    db.add(state)
    db.flush()

    locked_with_state = lock_inventory_targets(
        db,
        family_id="family-version",
        ingredient_ids=[ingredient.id],
        optional_state_ingredient_ids=[ingredient.id],
    )
    assert locked_with_state.states_by_ingredient_id == {ingredient.id: state}


def test_stale_expected_version_on_locked_item_before_dispose(db: Session) -> None:
    ingredient = _reload_ingredient(db)
    item = create_inventory_batch(
        db,
        family_id="family-version",
        user_id="user-version",
        ingredient=ingredient,
        quantity=Decimal("3"),
        unit="个",
        status=InventoryStatus.FRESH,
        purchase_date=date(2026, 7, 1),
        expiry_date=None,
        storage_location="冷藏",
    )
    db.flush()
    before_ingredient = ingredient.row_version
    before_item = item.row_version

    with pytest.raises(InventoryConflictError) as raised:
        dispose_inventory_quantity(
            db,
            family_id="family-version",
            user_id="user-version",
            item=item,
            quantity=Decimal("1"),
            unit="个",
            reason="测试销毁",
            expected_row_version=before_item + 5,
        )
    assert raised.value.code == "stale_version"
    assert raised.value.conflicts[0]["current_row_version"] == before_item

    # No mutation after failed version check.
    db.refresh(ingredient)
    db.refresh(item)
    assert ingredient.row_version == before_ingredient
    assert item.row_version == before_item
    assert item.disposed_quantity == Decimal("0")


def test_dispose_parent_first_lock_targets(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    ingredient = _reload_ingredient(db)
    item = create_inventory_batch(
        db,
        family_id="family-version",
        user_id="user-version",
        ingredient=ingredient,
        quantity=Decimal("3"),
        unit="个",
        status=InventoryStatus.FRESH,
        purchase_date=date(2026, 7, 1),
        expiry_date=None,
        storage_location="冷藏",
    )
    db.flush()

    from app.services import inventory_operations

    observed: list[tuple[list[str], list[str]]] = []
    original = inventory_operations.lock_inventory_targets

    def tracking_lock(*args, **kwargs):
        observed.append(
            (
                list(kwargs.get("ingredient_ids") or []),
                list(kwargs.get("inventory_item_ids") or []),
            )
        )
        return original(*args, **kwargs)

    monkeypatch.setattr(inventory_operations, "lock_inventory_targets", tracking_lock)

    dispose_inventory_quantity(
        db,
        family_id="family-version",
        user_id="user-version",
        item=item,
        quantity=Decimal("1"),
        unit="个",
        reason="锁顺序",
        expected_row_version=item.row_version,
    )
    dispose_calls = [call for call in observed if call[1]]
    assert dispose_calls
    ingredient_ids, inventory_item_ids = dispose_calls[0]
    assert ingredient_ids == [ingredient.id]
    assert inventory_item_ids == [item.id]
