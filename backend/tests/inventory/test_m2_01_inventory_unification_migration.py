from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.ai.kitchen.context import load_agent_context
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.inventory import (
    inventory_read_available_items,
    inventory_read_expired_items,
    inventory_read_expiring_items,
    inventory_read_low_stock_items,
    inventory_read_summary,
    read_inventory,
)
from app.services.ai_contracts.draft_validation import normalize_food_profile_draft_for_tools
from app.ai.tools.schemas import FOOD_PROFILE_DRAFT_SCHEMA
from app.ai.tools.validation import validate_json_value
from app.core.deps import get_current_auth
from app.core.enums import (
    Difficulty,
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryConfirmationSource,
    InventoryStatus,
    InventoryTargetType,
    MembershipStatus,
    UserRole,
)
from app.db.session import get_db
from app.main import app as fastapi_app
from app.models.domain import (
    Base,
    Family,
    Food,
    Ingredient,
    InventoryItem,
    Membership,
    Recipe,
    User,
)
from app.schemas.foods import CreateFoodRequest, UpdateFoodRequest
from app.services.ai_operations.foods import execute_food_profile_draft
from app.services.food_writes import FoodWriteValidationError, _resolve_food_threshold, update_food
from app.services.inventory_expiry_actions import correct_inventory_expiry_date
from app.services.inventory_operations import dispose_inventory_quantity
from app.services.inventory_overview import build_inventory_overview


BACKEND_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = (
    BACKEND_ROOT
    / "alembic"
    / "versions"
    / "j3e4f5a6b7c8_expand_unified_inventory_batches.py"
)


def _load_migration_module():
    spec = spec_from_file_location("expand_unified_inventory_batches_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_pre_m2_01_sqlite_tables(conn: sa.Connection) -> None:
    """Create minimal i2d3e4f5a6b7-shaped tables needed to exercise M2-01 upgrade/downgrade on SQLite."""
    conn.execute(sa.text("PRAGMA foreign_keys = ON"))
    conn.execute(
        sa.text(
            """
            CREATE TABLE families (
                id VARCHAR(64) PRIMARY KEY,
                name VARCHAR(120) NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE users (
                id VARCHAR(64) PRIMARY KEY,
                username VARCHAR(64) NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE recipes (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE ingredients (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL,
                name VARCHAR(120) NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE inventory_operations (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE foods (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                name VARCHAR(120) NOT NULL,
                type VARCHAR(32) NOT NULL,
                category VARCHAR(120) NOT NULL DEFAULT '未分类',
                expiry_date DATE NULL,
                stock_quantity NUMERIC(10, 2) NULL,
                stock_unit VARCHAR(32) NOT NULL DEFAULT '',
                storage_location VARCHAR(120) NOT NULL DEFAULT '',
                recipe_id VARCHAR(64) NULL REFERENCES recipes(id) ON DELETE SET NULL,
                row_version INTEGER NOT NULL DEFAULT 1,
                inventory_last_confirmed_at DATETIME NULL,
                inventory_last_confirmed_by VARCHAR(64) NULL REFERENCES users(id) ON DELETE SET NULL,
                inventory_confirmation_source VARCHAR(32) NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                created_by VARCHAR(64) NULL,
                updated_by VARCHAR(64) NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE inventory_items (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                ingredient_id VARCHAR(64) NOT NULL REFERENCES ingredients(id) ON DELETE CASCADE,
                quantity NUMERIC(10, 2) NOT NULL,
                consumed_quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                disposed_quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                unit VARCHAR(32) NOT NULL,
                entered_quantity NUMERIC(10, 2) NULL,
                entered_unit VARCHAR(32) NULL,
                status VARCHAR(32) NOT NULL,
                purchase_date DATE NOT NULL,
                expiry_date DATE NULL,
                storage_location VARCHAR(120) NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                low_stock_threshold NUMERIC(10, 2) NOT NULL DEFAULT 0,
                row_version INTEGER NOT NULL DEFAULT 1,
                expiry_alert_snoozed_until DATE NULL,
                expiry_reviewed_at DATETIME NULL,
                expiry_reviewed_by VARCHAR(64) NULL REFERENCES users(id) ON DELETE SET NULL,
                last_confirmed_at DATETIME NULL,
                last_confirmed_by VARCHAR(64) NULL REFERENCES users(id) ON DELETE SET NULL,
                last_confirmation_source VARCHAR(32) NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                created_by VARCHAR(64) NULL,
                updated_by VARCHAR(64) NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE meal_log_record_operations (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                meal_log_id VARCHAR(64) NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE meal_log_foods (
                id VARCHAR(64) PRIMARY KEY,
                food_id VARCHAR(64) NOT NULL REFERENCES foods(id) ON DELETE CASCADE
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE food_plan_items (
                id VARCHAR(64) PRIMARY KEY,
                food_id VARCHAR(64) NOT NULL REFERENCES foods(id) ON DELETE CASCADE
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE shopping_list_items (
                id VARCHAR(64) PRIMARY KEY,
                food_id VARCHAR(64) NULL REFERENCES foods(id) ON DELETE SET NULL
            )
            """
        )
    )


def test_sqlite_migration_upgrade_backfill_idempotency_conservation_and_downgrade() -> None:
    migration = _load_migration_module()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    long_food_id = "food-" + "x" * 55  # 60 chars; tests deterministic batch id <= 64 chars.
    ts = "2026-07-10 08:30:00+00:00"

    with engine.begin() as conn:
        _create_pre_m2_01_sqlite_tables(conn)
        conn.execute(sa.text("INSERT INTO families (id, name) VALUES ('fam-1', '测试家')"))
        conn.execute(sa.text("INSERT INTO users (id, username) VALUES ('user-1', 'owner')"))
        conn.execute(sa.text("INSERT INTO ingredients (id, family_id, name) VALUES ('ing-1', 'fam-1', '鸡蛋')"))

        # Existing ingredient batch + one legacy invalid row (consumed > quantity) to verify sanitization.
        conn.execute(
            sa.text(
                """
                INSERT INTO inventory_items (
                    id, family_id, ingredient_id, quantity, consumed_quantity, disposed_quantity,
                    unit, status, purchase_date, storage_location, notes, low_stock_threshold,
                    row_version, created_at, updated_at
                ) VALUES
                ('inv-ing-1', 'fam-1', 'ing-1', 6.00, 1.00, 0.00, '个', 'FRESH', '2026-07-01', '冷藏', '', 2.00, 1, :ts, :ts),
                ('inv-ing-dirty', 'fam-1', 'ing-1', 2.00, 3.00, 0.00, '个', 'FRESH', '2026-07-01', '冷藏', '', 0.00, 1, :ts, :ts)
                """
            ),
            {"ts": ts},
        )

        # Seed foods covering packaged (refrigerated + confirmation), instant (frozen), long id,
        # zero stock, sub-cent stock with expiry_date (quantizes to 0.00), and takeout.
        conn.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, expiry_date, stock_quantity, stock_unit, storage_location,
                    inventory_last_confirmed_at, inventory_last_confirmed_by, inventory_confirmation_source,
                    created_at, updated_at, created_by, updated_by
                ) VALUES
                ('food-milk', 'fam-1', '鲜牛奶', 'packaged', '2026-07-20', 2.50, ' 盒 ', ' 冷藏 ', :ts, 'user-1', 'RECONCILIATION', :ts, :ts, 'user-1', 'user-1'),
                ('food-dumpling', 'fam-1', '速冻水饺', 'instant', '2026-09-01', 4.00, '袋', '冷冻', NULL, NULL, NULL, :ts, :ts, 'user-1', 'user-1'),
                (:long_id, 'fam-1', '即食鸡胸', 'readyMade', NULL, 1.00, '', '冷藏', NULL, NULL, NULL, :ts, :ts, 'user-1', 'user-1'),
                ('food-empty', 'fam-1', '空酸奶', 'packaged', NULL, 0.00, '杯', '冷藏', NULL, NULL, NULL, :ts, :ts, 'user-1', 'user-1'),
                ('food-tiny-dust', 'fam-1', '极少量试吃', 'packaged', '2026-08-01', 0.004, '盒', '冷藏', NULL, NULL, NULL, :ts, :ts, 'user-1', 'user-1'),
                ('food-takeout', 'fam-1', '外卖披萨', 'takeout', NULL, 3.00, '份', '', NULL, NULL, NULL, :ts, :ts, 'user-1', 'user-1')
                """
            ),
            {"ts": ts, "long_id": long_food_id},
        )
        # Inbound references to foods with ON DELETE CASCADE / SET NULL must survive SQLite upgrade & downgrade.
        conn.execute(sa.text("INSERT INTO meal_log_foods (id, food_id) VALUES ('mlf-1', 'food-milk')"))
        conn.execute(sa.text("INSERT INTO food_plan_items (id, food_id) VALUES ('fpi-1', 'food-milk')"))
        conn.execute(sa.text("INSERT INTO shopping_list_items (id, food_id) VALUES ('shop-1', 'food-milk')"))

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()

        assert conn.execute(sa.text("SELECT COUNT(*) FROM meal_log_foods WHERE food_id = 'food-milk'")).scalar_one() == 1
        assert conn.execute(sa.text("SELECT COUNT(*) FROM food_plan_items WHERE food_id = 'food-milk'")).scalar_one() == 1
        assert conn.execute(sa.text("SELECT food_id FROM shopping_list_items WHERE id = 'shop-1'")).scalar_one() == "food-milk"

        # Verify schema columns & indexes exist.
        inspector = sa.inspect(conn)
        inv_cols = {col["name"]: col for col in inspector.get_columns("inventory_items")}
        assert "target_type" in inv_cols
        assert "food_id" in inv_cols
        assert inv_cols["ingredient_id"]["nullable"] is True
        inv_indexes = {idx["name"] for idx in inspector.get_indexes("inventory_items")}
        assert {"ix_inventory_items_family_food", "ix_inventory_items_family_target"} <= inv_indexes

        food_cols = {col["name"]: col for col in inspector.get_columns("foods")}
        assert {
            "default_unit",
            "default_storage",
            "linked_ingredient_id",
            "default_low_stock_threshold",
            "unit_conversions",
        } <= set(food_cols)
        assert food_cols["unit_conversions"]["nullable"] is False

        record_op_cols = {col["name"] for col in inspector.get_columns("meal_log_record_operations")}
        assert "inventory_operation_id" in record_op_cols

        # Verify legacy dirty ingredient batch was sanitized before CHECK constraint.
        dirty_qty = conn.execute(
            sa.text("SELECT quantity FROM inventory_items WHERE id = 'inv-ing-dirty'")
        ).scalar_one()
        assert Decimal(str(dirty_qty)) == Decimal("3.00")

        # Verify foods default_unit / default_storage / unit_conversions backfill.
        milk_profile = conn.execute(
            sa.text("SELECT default_unit, default_storage, unit_conversions FROM foods WHERE id = 'food-milk'")
        ).mappings().one()
        assert milk_profile["default_unit"] == "盒"
        assert milk_profile["default_storage"] == "冷藏"
        assert milk_profile["unit_conversions"] == "[]"

        # Verify exact food batches backfilled (only eligible positive stock).
        food_batches = conn.execute(
            sa.text(
                """
                SELECT id, target_type, ingredient_id, food_id, quantity, unit, status,
                       expiry_date, storage_location, last_confirmed_by, last_confirmation_source
                FROM inventory_items
                WHERE target_type = 'food'
                ORDER BY food_id ASC
                """
            )
        ).mappings().all()
        by_food = {row["food_id"]: row for row in food_batches}
        assert set(by_food) == {"food-milk", "food-dumpling", long_food_id}
        assert len(by_food[long_food_id]["id"]) <= 64

        assert by_food["food-milk"]["ingredient_id"] is None
        assert Decimal(str(by_food["food-milk"]["quantity"])) == Decimal("2.50")
        assert by_food["food-milk"]["unit"] == "盒"
        assert by_food["food-milk"]["status"] == "FRESH"
        assert str(by_food["food-milk"]["expiry_date"]) == "2026-07-20"
        assert by_food["food-milk"]["storage_location"] == "冷藏"
        assert by_food["food-milk"]["last_confirmed_by"] == "user-1"
        assert by_food["food-milk"]["last_confirmation_source"] == "RECONCILIATION"

        assert by_food["food-dumpling"]["status"] == "FROZEN"
        assert by_food[long_food_id]["unit"] == "份"

        # Idempotent re-run inserts 0 additional rows and passes conservation.
        rerun = migration.backfill_food_stock_batches(conn)
        assert rerun["inserted_count"] == 0
        assert rerun["eligible_food_count"] == 3
        assert rerun["total_quantity"] == Decimal("7.50")

        # Verify conservation check catches quantity drift.
        conn.execute(
            sa.text("UPDATE inventory_items SET consumed_quantity = 0.50 WHERE food_id = 'food-milk'")
        )
        with pytest.raises(RuntimeError, match="conservation check failed"):
            migration.backfill_food_stock_batches(conn)
        conn.execute(
            sa.text("UPDATE inventory_items SET consumed_quantity = 0.00 WHERE food_id = 'food-milk'")
        )

        # Verify SQLite CHECK constraints actively reject invalid rows after migration.
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO inventory_items (
                            id, family_id, target_type, ingredient_id, food_id,
                            quantity, consumed_quantity, disposed_quantity,
                            unit, status, purchase_date, storage_location, notes, low_stock_threshold,
                            row_version, created_at, updated_at
                        ) VALUES (
                            'bad-xor', 'fam-1', 'food', 'ing-1', 'food-milk',
                            1, 0, 0, '盒', 'FRESH', '2026-07-10', '', '', 0, 1, :ts, :ts
                        )
                        """
                    ),
                    {"ts": ts},
                )

        # Verify foods CHECK and FK constraints are enforced on SQLite after in-place upgrade.
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text("UPDATE foods SET default_low_stock_threshold = -1 WHERE id = 'food-milk'")
                )
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text("UPDATE foods SET linked_ingredient_id = 'missing-ing' WHERE id = 'food-milk'")
                )
        conn.execute(sa.text("UPDATE foods SET linked_ingredient_id = 'ing-1' WHERE id = 'food-milk'"))

        # Verify downgrade cleanly reverses everything WITHOUT cascading inbound references to foods.
        with Operations.context(ctx):
            migration.downgrade()

        assert conn.execute(sa.text("SELECT COUNT(*) FROM meal_log_foods WHERE food_id = 'food-milk'")).scalar_one() == 1
        assert conn.execute(sa.text("SELECT COUNT(*) FROM food_plan_items WHERE food_id = 'food-milk'")).scalar_one() == 1
        assert conn.execute(sa.text("SELECT food_id FROM shopping_list_items WHERE id = 'shop-1'")).scalar_one() == "food-milk"

        inspector_after = sa.inspect(conn)
        inv_cols_after = {col["name"]: col for col in inspector_after.get_columns("inventory_items")}
        assert "target_type" not in inv_cols_after
        assert "food_id" not in inv_cols_after
        assert inv_cols_after["ingredient_id"]["nullable"] is False
        remaining_rows = conn.execute(sa.text("SELECT id FROM inventory_items ORDER BY id")).scalars().all()
        assert remaining_rows == ["inv-ing-1", "inv-ing-dirty"]
        food_cols_after = {col["name"] for col in inspector_after.get_columns("foods")}
        assert "default_unit" not in food_cols_after
        assert "unit_conversions" not in food_cols_after
        record_op_cols_after = {col["name"] for col in inspector_after.get_columns("meal_log_record_operations")}
        assert "inventory_operation_id" not in record_op_cols_after

        # Verify re-upgrade after downgrade also preserves inbound child rows and backfills cleanly.
        with Operations.context(ctx):
            migration.upgrade()
        assert conn.execute(sa.text("SELECT COUNT(*) FROM meal_log_foods WHERE food_id = 'food-milk'")).scalar_one() == 1
        assert conn.execute(sa.text("SELECT COUNT(*) FROM food_plan_items WHERE food_id = 'food-milk'")).scalar_one() == 1
        assert conn.execute(sa.text("SELECT food_id FROM shopping_list_items WHERE id = 'shop-1'")).scalar_one() == "food-milk"


@pytest.fixture()
def m2_01_env() -> Iterator[tuple[sessionmaker[Session], TestClient, dict[str, str]]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    with factory() as db:
        fam_a = Family(id="fam-m2-01", name="一号家庭")
        fam_b = Family(id="fam-m2-01-other", name="二号家庭")
        owner = User(id="user-m2-01", username="m2-owner", display_name="主厨", is_active=True)
        member_a = Membership(
            id="mem-m2-01",
            family_id=fam_a.id,
            user_id=owner.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        ing_a = Ingredient(
            id="ing-m2-01-milk",
            family_id=fam_a.id,
            name="鲜牛奶原料",
            category="乳制品",
            default_unit="盒",
            unit_conversions=[{"unit": "箱", "ratio_to_default": 12.0}],
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.DAYS,
            default_expiry_days=7,
            default_low_stock_threshold=Decimal("2.00"),
            created_by=owner.id,
            updated_by=owner.id,
        )
        ing_b = Ingredient(
            id="ing-m2-01-other",
            family_id=fam_b.id,
            name="他家食材",
            category="乳制品",
            default_unit="盒",
            unit_conversions=[],
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.NONE,
        )
        recipe = Recipe(
            id="recipe-m2-01",
            family_id=fam_a.id,
            title="番茄炒蛋",
            servings=2,
            prep_minutes=10,
            difficulty=Difficulty.EASY,
            tips="",
            scene_tags=[],
            created_by=owner.id,
            updated_by=owner.id,
        )
        self_made_food = Food(
            id="food-m2-01-selfmade",
            family_id=fam_a.id,
            name="番茄炒蛋",
            type=FoodType.SELF_MADE.value,
            category="家常菜",
            recipe_id=recipe.id,
            created_by=owner.id,
            updated_by=owner.id,
        )
        packaged_food = Food(
            id="food-m2-01-packaged",
            family_id=fam_a.id,
            name="巴氏鲜奶",
            type=FoodType.PACKAGED.value,
            category="乳品",
            default_unit="盒",
            default_storage="冷藏",
            created_by=owner.id,
            updated_by=owner.id,
        )
        ing_batch = InventoryItem(
            id="inv-m2-01-ing-batch",
            family_id=fam_a.id,
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ing_a.id,
            food_id=None,
            quantity=Decimal("3.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=date(2026, 12, 1),
            expiry_date=date(2026, 12, 4),
            storage_location="冷藏",
            low_stock_threshold=Decimal("2.00"),
            created_by=owner.id,
            updated_by=owner.id,
        )
        food_batch = InventoryItem(
            id="inv-m2-01-food-batch",
            family_id=fam_a.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=packaged_food.id,
            quantity=Decimal("2.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=date(2026, 12, 1),
            expiry_date=date(2026, 12, 3),
            storage_location="冷藏",
            low_stock_threshold=Decimal("1.00"),
            created_by=owner.id,
            updated_by=owner.id,
        )
        expired_food_batch = InventoryItem(
            id="inv-m2-01-food-expired",
            family_id=fam_a.id,
            target_type=InventoryTargetType.FOOD.value,
            ingredient_id=None,
            food_id=packaged_food.id,
            quantity=Decimal("1.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=date(2026, 11, 20),
            expiry_date=date(2026, 11, 25),
            storage_location="冷藏",
            low_stock_threshold=Decimal("2.00"),
            created_by=owner.id,
            updated_by=owner.id,
        )
        db.add_all(
            [
                fam_a,
                fam_b,
                owner,
                member_a,
                ing_a,
                ing_b,
                recipe,
                self_made_food,
                packaged_food,
                ing_batch,
                food_batch,
                expired_food_batch,
            ]
        )
        db.commit()

    def _override_db() -> Iterator[Session]:
        with factory() as session:
            yield session

    def _override_auth():
        with factory() as session:
            u = session.get(User, "user-m2-01")
            m = session.get(Membership, "mem-m2-01")
            assert u is not None and m is not None
            return u, m

    fastapi_app.dependency_overrides[get_db] = _override_db
    fastapi_app.dependency_overrides[get_current_auth] = _override_auth
    try:
        client = TestClient(fastapi_app)
        yield factory, client, {
            "family_id": "fam-m2-01",
            "user_id": "user-m2-01",
            "ingredient_id": "ing-m2-01-milk",
            "other_ingredient_id": "ing-m2-01-other",
            "self_made_food_id": "food-m2-01-selfmade",
            "packaged_food_id": "food-m2-01-packaged",
            "ing_batch_id": "inv-m2-01-ing-batch",
            "food_batch_id": "inv-m2-01-food-batch",
        }
    finally:
        fastapi_app.dependency_overrides.clear()
        engine.dispose()


def test_orm_check_constraints_enforce_target_xor_and_quantities(
    m2_01_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    factory, _, ids = m2_01_env

    # 1. target_type='ingredient' with ingredient_id=None rejected.
    with factory() as db:
        db.add(
            InventoryItem(
                id="bad-ing-null",
                family_id=ids["family_id"],
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=None,
                food_id=None,
                quantity=Decimal("1"),
                unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=date(2026, 12, 1),
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    # 2. target_type='food' with both ingredient_id and food_id rejected.
    with factory() as db:
        db.add(
            InventoryItem(
                id="bad-both-targets",
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=ids["ingredient_id"],
                food_id=ids["packaged_food_id"],
                quantity=Decimal("1"),
                unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=date(2026, 12, 1),
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    # 3. consumed + disposed > quantity rejected.
    with factory() as db:
        db.add(
            InventoryItem(
                id="bad-over-consumed",
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD.value,
                ingredient_id=None,
                food_id=ids["packaged_food_id"],
                quantity=Decimal("2.00"),
                consumed_quantity=Decimal("1.50"),
                disposed_quantity=Decimal("1.00"),
                unit="盒",
                status=InventoryStatus.FRESH,
                purchase_date=date(2026, 12, 1),
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    # 4. Negative foods.default_low_stock_threshold rejected at DB layer.
    with factory() as db:
        db.add(
            Food(
                id="bad-food-threshold",
                family_id=ids["family_id"],
                name="坏阈值食物",
                type=FoodType.PACKAGED.value,
                default_low_stock_threshold=Decimal("-1.00"),
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    # 5. SQLite binary floating-point edge case: 0.10 + 0.20 <= 0.30 must pass CHECK (not fail as 0.30000000000000004 > 0.3),
    # while 0.10 + 0.21 <= 0.30 must still be rejected.
    with factory() as db:
        decimal_batch = InventoryItem(
            id="inv-decimal-dispose",
            family_id=ids["family_id"],
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ids["ingredient_id"],
            food_id=None,
            quantity=Decimal("0.30"),
            consumed_quantity=Decimal("0.10"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            status=InventoryStatus.FRESH,
            purchase_date=date(2026, 12, 1),
        )
        db.add(decimal_batch)
        db.commit()

        dispose_inventory_quantity(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            item=decimal_batch,
            quantity=Decimal("0.20"),
            unit="盒",
            reason="小数清零验证",
        )
        db.commit()
        db.refresh(decimal_batch)
        assert decimal_batch.disposed_quantity == Decimal("0.20")

        decimal_batch.disposed_quantity = Decimal("0.21")
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    # 6. ORM metadata creates DB-level default for foods.unit_conversions (legacy INSERT omitting column succeeds).
    with factory() as db:
        now_ts = "2026-12-02 08:00:00+00:00"
        db.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, category,
                    flavor_tags, scene_tags, suitable_meal_types,
                    source_name, purchase_source, scene, notes, routine_note,
                    favorite, row_version,
                    created_at, updated_at
                ) VALUES (
                    'food-orm-default-check', :fam_id, '默认换算测试', 'packaged', '零食',
                    '[]', '[]', '[]',
                    '', '', '', '', '',
                    0, 1,
                    :now, :now
                )
                """
            ),
            {"fam_id": ids["family_id"], "now": now_ts},
        )
        db.commit()
        loaded = db.get(Food, "food-orm-default-check")
        assert loaded is not None
        assert loaded.unit_conversions == []


def test_null_ingredient_id_food_batches_are_isolated_from_existing_ingredient_paths(
    m2_01_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    factory, client, ids = m2_01_env

    # 1. GET /api/inventory returns both ingredient and stock-managed food batches cleanly
    # with explicit target_type and nullable ingredient_id without ValidationError.
    resp = client.get("/api/inventory")
    assert resp.status_code == 200
    body = resp.json()
    by_id = {row["id"]: row for row in body}
    assert set(by_id.keys()) == {
        ids["ing_batch_id"],
        ids["food_batch_id"],
        "inv-m2-01-food-expired",
    }
    assert by_id[ids["ing_batch_id"]]["target_type"] == "ingredient"
    assert by_id[ids["ing_batch_id"]]["ingredient_id"] == ids["ingredient_id"]
    assert by_id[ids["food_batch_id"]]["target_type"] == "food"
    assert by_id[ids["food_batch_id"]]["ingredient_id"] is None
    assert by_id[ids["food_batch_id"]]["food_id"] is not None

    # 2. Inventory overview, AI kitchen context, and AI inventory read tools surface unified
    # ingredient + food batches cleanly without misclassifying food batches as ingredients.
    with factory() as db:
        overview = build_inventory_overview(
            db,
            family_id=ids["family_id"],
            scope="all",
            query="",
            today=date(2026, 12, 2),
        )
        ingredient_row_ids = [
            row["inventory_item_id"]
            for row in overview["items"]
            if row["source_type"] == "ingredient"
        ]
        assert ingredient_row_ids == [ids["ing_batch_id"]]
        food_row_ids = {
            row["inventory_item_id"]
            for row in overview["items"]
            if row["source_type"] == "food"
        }
        assert ids["food_batch_id"] in food_row_ids

        agent_ctx = load_agent_context(
            db,
            family_id=ids["family_id"],
            subject={},
            include_inventory=True,
            include_meal_logs=False,
        )
        assert {item.id for item in agent_ctx.inventory_items} == {
            ids["ing_batch_id"],
            ids["food_batch_id"],
            "inv-m2-01-food-expired",
        }

        tool_ctx = ToolContext(
            db=db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            conversation_id="conv-m2-01",
            run_id="run-m2-01",
        )
        assert {item.id for item in read_inventory(tool_ctx)} == {
            ids["ing_batch_id"],
            ids["food_batch_id"],
            "inv-m2-01-food-expired",
        }

        with patch("app.ai.tools.catalog.inventory.today_for_family", return_value=date(2026, 12, 2)):
            avail = inventory_read_available_items(tool_ctx, {"limit": 20})
            expiring = inventory_read_expiring_items(tool_ctx, {"days": 7, "limit": 20})
            expired = inventory_read_expired_items(tool_ctx, {"limit": 20})
            low_stock = inventory_read_low_stock_items(tool_ctx, {"limit": 20})
            summary = inventory_read_summary(tool_ctx, {"days": 7})

        for payload in (avail, expiring, expired, low_stock, summary):
            for rec in payload["items"]:
                if rec["sourceType"] == "ingredient":
                    assert rec["inventoryItemId"] != ids["food_batch_id"]
                    assert rec["ingredientId"] is not None
                elif rec["sourceType"] == "food":
                    assert rec["foodId"] is not None
                    assert rec["ingredientId"] is None

        # 3. Generalized expiry correction supports food batches cleanly, while
        # ingredient-only batch mutations still reject food batch IDs instead of crashing on None ingredient_id.
        corrected_food_batch = correct_inventory_expiry_date(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            actor_display_name="主厨",
            inventory_item_id=ids["food_batch_id"],
            expiry_date=date(2026, 12, 10),
            expected_row_version=1,
        )
        assert corrected_food_batch.expiry_date == date(2026, 12, 10)
        food_batch_obj = db.get(InventoryItem, ids["food_batch_id"])
        assert food_batch_obj is not None
        with pytest.raises(ValueError, match="库存批次不存在或不属于当前家庭"):
            dispose_inventory_quantity(
                db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                item=food_batch_obj,
                quantity=Decimal("1"),
                unit="盒",
                reason="测试拦截",
            )


def test_food_api_supports_new_profile_fields_and_preserves_them_on_legacy_patch(
    m2_01_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    _, client, ids = m2_01_env

    # 1. Create packaged food with all 5 new M2-01 profile fields.
    create_resp = client.post(
        "/api/foods",
        json={
            "name": "有机鲜牛奶",
            "type": "packaged",
            "category": "乳制品",
            "default_unit": "盒",
            "default_storage": "冷藏",
            "linked_ingredient_id": ids["ingredient_id"],
            "default_low_stock_threshold": 2.0,
            "unit_conversions": [{"unit": "箱", "ratio_to_default": 12}],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    assert created["default_unit"] == "盒"
    assert created["stock_unit"] == "盒"
    assert created["default_storage"] == "冷藏"
    assert created["storage_location"] == "冷藏"
    assert created["linked_ingredient_id"] == ids["ingredient_id"]
    assert created["default_low_stock_threshold"] == 2.0
    assert created["unit_conversions"] == [{"unit": "箱", "ratio_to_default": 12.0}]

    # 2. Legacy PATCH (omitting the 5 new fields) preserves linked_ingredient_id, threshold, and conversions.
    legacy_patch_resp = client.patch(
        f"/api/foods/{created['id']}",
        json={
            "name": "有机鲜牛奶",
            "type": "packaged",
            "category": "乳制品",
            "notes": "老客户端只改备注",
            "stock_unit": "盒",
            "storage_location": "冷藏",
            "expected_row_version": created["row_version"],
        },
    )
    assert legacy_patch_resp.status_code == 200, legacy_patch_resp.text
    after_legacy = legacy_patch_resp.json()
    assert after_legacy["notes"] == "老客户端只改备注"
    assert after_legacy["linked_ingredient_id"] == ids["ingredient_id"]
    assert after_legacy["default_low_stock_threshold"] == 2.0
    assert after_legacy["unit_conversions"] == [{"unit": "箱", "ratio_to_default": 12.0}]

    # 3. Changing default_unit to collide with existing unit_conversions is rejected (400).
    collision_resp = client.patch(
        f"/api/foods/{created['id']}",
        json={
            "name": "有机鲜牛奶",
            "type": "packaged",
            "category": "乳制品",
            "default_unit": "箱",
            "default_storage": "冷藏",
            "expected_row_version": after_legacy["row_version"],
        },
    )
    assert collision_resp.status_code == 400

    # 4. Explicit linked_ingredient_id=None unlinks cleanly.
    unlink_resp = client.patch(
        f"/api/foods/{created['id']}",
        json={
            "name": "有机鲜牛奶",
            "type": "packaged",
            "category": "乳制品",
            "default_unit": "盒",
            "linked_ingredient_id": None,
            "default_low_stock_threshold": None,
            "unit_conversions": [],
            "expected_row_version": after_legacy["row_version"],
        },
    )
    assert unlink_resp.status_code == 200, unlink_resp.text
    unlinked = unlink_resp.json()
    assert unlinked["linked_ingredient_id"] is None
    assert unlinked["default_low_stock_threshold"] is None
    assert unlinked["unit_conversions"] == []

    # 5. Cross-family linked_ingredient_id rejected (400); missing food rejected (404).
    cross_family_resp = client.post(
        "/api/foods",
        json={
            "name": "跨家庭测试",
            "type": "packaged",
            "category": "乳制品",
            "linked_ingredient_id": ids["other_ingredient_id"],
        },
    )
    assert cross_family_resp.status_code == 400

    missing_food_resp = client.patch(
        "/api/foods/food-does-not-exist",
        json={
            "name": "不存在",
            "type": "packaged",
            "category": "乳制品",
            "linked_ingredient_id": ids["other_ingredient_id"],
            "expected_row_version": 1,
        },
    )
    assert missing_food_resp.status_code == 404

    # 6. Synced selfMade food rejects setting non-null linked_ingredient_id (400).
    self_made_resp = client.patch(
        f"/api/foods/{ids['self_made_food_id']}",
        json={
            "name": "番茄炒蛋",
            "type": "selfMade",
            "category": "家常菜",
            "recipe_id": "recipe-m2-01",
            "linked_ingredient_id": ids["ingredient_id"],
            "expected_row_version": 1,
        },
    )
    assert self_made_resp.status_code == 400

    # 7. Non-empty unit_conversions without default_unit rejected (400); threshold <= 0 rejected (422).
    no_unit_conv = client.post(
        "/api/foods",
        json={
            "name": "缺主单位换算",
            "type": "packaged",
            "category": "零食",
            "unit_conversions": [{"unit": "箱", "ratio_to_default": 6}],
        },
    )
    assert no_unit_conv.status_code == 400

    bad_threshold = client.post(
        "/api/foods",
        json={
            "name": "零阈值",
            "type": "packaged",
            "category": "零食",
            "default_low_stock_threshold": 0,
        },
    )
    assert bad_threshold.status_code == 422


def test_food_writes_edge_cases_stock_sync_threshold_and_ai_draft_compatibility(
    m2_01_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    sessions, client, ids = m2_01_env

    # 1. Threshold quantization & numeric range guards at schema and service layers.
    for invalid_threshold in (0.001, 1e8, -0.5):
        resp = client.post(
            "/api/foods",
            json={
                "name": "异常阈值食物",
                "type": "packaged",
                "category": "零食",
                "default_low_stock_threshold": invalid_threshold,
            },
        )
        assert resp.status_code == 422, (invalid_threshold, resp.text)

    for non_finite in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            CreateFoodRequest(
                name="非有限阈值",
                type=FoodType.PACKAGED,
                category="零食",
                default_low_stock_threshold=non_finite,
            )
        with pytest.raises(FoodWriteValidationError):
            _resolve_food_threshold(non_finite)

    for bad_service_val in (0.001, 0.0, 1e8):
        with pytest.raises(FoodWriteValidationError):
            _resolve_food_threshold(bad_service_val)

    # 2. Expand-phase stock restock backfills blank default_unit/default_storage so subsequent
    # PATCH adding unit_conversions succeeds without re-sending default_unit.
    created = client.post(
        "/api/foods",
        json={
            "name": "纯牛奶",
            "type": "packaged",
            "category": "乳制品",
        },
    )
    assert created.status_code == 201, created.text
    created_body = created.json()
    food_id = created_body["id"]
    assert created_body["default_unit"] == ""
    assert created_body["default_storage"] == ""

    restocked = client.post(
        f"/api/foods/{food_id}/stock/restock",
        json={
            "quantity": 3,
            "unit": "盒",
            "storage_location": "冷藏",
            "expected_row_version": created_body["row_version"],
        },
    )
    assert restocked.status_code == 200, restocked.text
    restocked_body = restocked.json()
    assert restocked_body["stock_unit"] == "盒"
    assert restocked_body["default_unit"] == "盒"
    assert restocked_body["storage_location"] == "冷藏"
    assert restocked_body["default_storage"] == "冷藏"

    patched_conv = client.patch(
        f"/api/foods/{food_id}",
        json={
            "name": "纯牛奶",
            "type": "packaged",
            "category": "乳制品",
            "unit_conversions": [{"unit": "箱", "ratio_to_default": 6}],
            "expected_row_version": restocked_body["row_version"],
        },
    )
    assert patched_conv.status_code == 200, patched_conv.text
    patched_body = patched_conv.json()
    assert patched_body["default_unit"] == "盒"
    assert patched_body["stock_unit"] == "盒"
    assert patched_body["unit_conversions"] == [{"unit": "箱", "ratio_to_default": 6.0}]

    # 3. preserve_ready_storage_when_blank keeps trimmed default_storage even when default_storage is whitespace.
    with sessions() as db:
        food_row = db.get(Food, food_id)
        assert food_row is not None
        food_row.linked_ingredient_id = ids["ingredient_id"]
        food_row.default_low_stock_threshold = Decimal("2.50")
        db.commit()
        current_version = food_row.row_version

        updated_row = update_food(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            food_id=food_id,
            payload=UpdateFoodRequest(
                name="纯牛奶",
                type=FoodType.PACKAGED,
                category="乳制品",
                default_storage="   ",
                expected_row_version=current_version,
            ),
            preserve_ready_storage_when_blank=True,
        )
        db.commit()
        assert updated_row.default_storage == "冷藏"

        # 4. AI food_profile create & update drafts conform to FOOD_PROFILE_DRAFT_SCHEMA
        # (additionalProperties=False), accept profile default_* fields, and do not wipe omitted M2 fields on update.
        create_draft = normalize_food_profile_draft_for_tools(
            db,
            family_id=ids["family_id"],
            payload={
                "draftType": "food_profile",
                "schemaVersion": "food_profile_operation.v1",
                "action": "create",
                "payload": {
                    "name": "燕麦奶",
                    "type": "readyMade",
                    "category": "饮品",
                    "default_storage": "冷藏",
                },
            },
        )
        validate_json_value(create_draft, FOOD_PROFILE_DRAFT_SCHEMA, location="food_profile.create")
        assert create_draft["payload"]["default_storage"] == "冷藏"
        for omitted_field in (
            "default_unit",
            "linked_ingredient_id",
            "default_low_stock_threshold",
            "unit_conversions",
        ):
            assert omitted_field not in create_draft["payload"]

        update_draft = normalize_food_profile_draft_for_tools(
            db,
            family_id=ids["family_id"],
            payload={
                "draftType": "food_profile",
                "schemaVersion": "food_profile_operation.v1",
                "action": "update",
                "targetId": food_id,
                "expectedRowVersion": updated_row.row_version,
                "payload": {
                    "name": "纯牛奶",
                    "type": "packaged",
                    "category": "乳制品",
                    "notes": "AI 更新备注",
                },
            },
        )
        validate_json_value(update_draft, FOOD_PROFILE_DRAFT_SCHEMA, location="food_profile.update")
        for m2_field in (
            "default_unit",
            "default_storage",
            "linked_ingredient_id",
            "default_low_stock_threshold",
            "unit_conversions",
        ):
            assert m2_field not in update_draft["payload"]

        committed_food = execute_food_profile_draft(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            payload=update_draft,
        )
        db.commit()
        assert committed_food.notes == "AI 更新备注"
        assert committed_food.linked_ingredient_id == ids["ingredient_id"]
        assert committed_food.default_low_stock_threshold == Decimal("2.50")
        assert committed_food.unit_conversions == [{"unit": "箱", "ratio_to_default": 6.0}]
        assert committed_food.default_unit == "盒"
        assert committed_food.default_storage == "冷藏"

    # 5. Pure profile POST/PATCH ignores legacy stock fields without overwriting independent profile defaults
    # or mutating live inventory batches created via /stock/restock.
    dual_resp = client.post(
        "/api/foods",
        json={
            "name": "整箱酸奶",
            "type": "packaged",
            "category": "乳制品",
            "default_unit": "盒",
            "default_storage": "冷藏",
            "unit_conversions": [{"unit": "箱", "ratio_to_default": 12}],
        },
    )
    assert dual_resp.status_code == 201, dual_resp.text
    dual_created = dual_resp.json()
    dual_restock = client.post(
        f"/api/foods/{dual_created['id']}/stock/restock",
        json={
            "expected_row_version": dual_created["row_version"],
            "quantity": 1,
            "unit": "箱",
            "storage_location": "常温",
        },
    )
    assert dual_restock.status_code == 200, dual_restock.text
    dual = dual_restock.json()
    # Initial 1 箱 converts into canonical default_unit 盒 (12 盒) on InventoryItem(target_type='food').
    assert dual["stock_quantity"] == 12
    assert dual["stock_unit"] == "盒"
    assert dual["default_unit"] == "盒"
    assert dual["storage_location"] == "常温"
    assert dual["default_storage"] == "冷藏"
    assert dual["unit_conversions"] == [{"unit": "箱", "ratio_to_default": 12.0}]

    legacy_note_edit = client.patch(
        f"/api/foods/{dual['id']}",
        json={
            "name": "整箱酸奶",
            "type": "packaged",
            "category": "乳制品",
            "stock_quantity": 12,
            "stock_unit": "盒",
            "storage_location": "常温",
            "notes": "仅修改备注",
            "expected_row_version": dual["row_version"],
        },
    )
    assert legacy_note_edit.status_code == 200, legacy_note_edit.text
    edited_dual = legacy_note_edit.json()
    assert edited_dual["notes"] == "仅修改备注"
    assert edited_dual["stock_quantity"] == 12
    assert edited_dual["stock_unit"] == "盒"
    assert edited_dual["default_unit"] == "盒"
    assert edited_dual["storage_location"] == "常温"
    assert edited_dual["default_storage"] == "冷藏"
    assert edited_dual["unit_conversions"] == [{"unit": "箱", "ratio_to_default": 12.0}]

    # Same legacy edit with empty conversions also preserves independent default_unit / default_storage.
    no_conv_dual_resp = client.post(
        "/api/foods",
        json={
            "name": "无换算双字段食物",
            "type": "packaged",
            "category": "零食",
            "stock_unit": "箱",
            "storage_location": "常温",
            "default_unit": "盒",
            "default_storage": "冷藏",
        },
    )
    assert no_conv_dual_resp.status_code == 201, no_conv_dual_resp.text
    no_conv_dual = no_conv_dual_resp.json()
    no_conv_patch = client.patch(
        f"/api/foods/{no_conv_dual['id']}",
        json={
            "name": "无换算双字段食物",
            "type": "packaged",
            "category": "零食",
            "stock_unit": "盒",
            "storage_location": "冷藏",
            "notes": "只改备注不覆盖默认值",
            "expected_row_version": no_conv_dual["row_version"],
        },
    )
    assert no_conv_patch.status_code == 200, no_conv_patch.text
    assert no_conv_patch.json()["default_unit"] == "盒"
    assert no_conv_patch.json()["default_storage"] == "冷藏"


@pytest.mark.mysql
def test_mysql_alembic_m2_01_upgrade_backfill_constraints_and_downgrade() -> None:
    """Exercise full Alembic upgrade -> seed -> M2-01 upgrade/backfill -> checks -> downgrade -> upgrade on MySQL 8.4."""
    url = (os.environ.get("CULINA_TEST_MYSQL_URL") or "").strip()
    if not url:
        pytest.skip("CULINA_TEST_MYSQL_URL is not set")
    database = (urlparse(url).path or "").lstrip("/")
    if not database.endswith("_test"):
        pytest.fail("CULINA_TEST_MYSQL_URL database name must end with _test")

    alembic_cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))

    engine = create_engine(url, poolclass=NullPool, future=True)

    def _drop_all_tables() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 0"))
            try:
                for table_name in sa.inspect(conn).get_table_names():
                    conn.execute(sa.text(f"DROP TABLE IF EXISTS `{table_name}`"))
            finally:
                conn.execute(sa.text("SET FOREIGN_KEY_CHECKS = 1"))

    try:
        _drop_all_tables()
        fake_settings = SimpleNamespace(database_url=url)
        with patch("app.core.config.get_settings", return_value=fake_settings):
            command.upgrade(alembic_cfg, "i2d3e4f5a6b7")

            now = datetime(2026, 7, 10, 8, 30, tzinfo=UTC)
            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO families (
                            id, name, motto, location, food_preferences, food_avoidances, created_at, updated_at
                        )
                        VALUES ('fam-mysql-m201', 'MySQL家庭', '', '', JSON_ARRAY(), JSON_ARRAY(), :now, :now)
                        """
                    ),
                    {"now": now},
                )
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO users (
                            id, username, display_name, avatar_seed, is_active, created_at, updated_at
                        )
                        VALUES ('user-mysql-m201', 'mysql-m201-owner', '主厨', '', 1, :now, :now)
                        """
                    ),
                    {"now": now},
                )
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO ingredients (
                            id, family_id, name, category, default_unit, unit_conversions,
                            quantity_tracking_mode, default_storage, default_expiry_mode,
                            notes, row_version, created_at, updated_at
                        ) VALUES (
                            'ing-mysql-m201', 'fam-mysql-m201', '鲜奶', '乳制品', '盒', JSON_ARRAY(),
                            'TRACK_QUANTITY', '冷藏', 'NONE',
                            '', 1, :now, :now
                        )
                        """
                    ),
                    {"now": now},
                )
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO foods (
                            id, family_id, name, type, category,
                            flavor_tags, scene_tags, suitable_meal_types,
                            source_name, purchase_source, scene, notes, routine_note,
                            expiry_date, stock_quantity, stock_unit, storage_location,
                            favorite, row_version,
                            inventory_last_confirmed_at, inventory_last_confirmed_by, inventory_confirmation_source,
                            created_at, updated_at, created_by, updated_by
                        ) VALUES (
                            'food-mysql-m201', 'fam-mysql-m201', '鲜牛奶', 'packaged', '乳制品',
                            JSON_ARRAY(), JSON_ARRAY(), JSON_ARRAY(),
                            '', '', '', '', '',
                            '2026-07-20', 3.50, '盒', '冷藏',
                            0, 1,
                            :now, 'user-mysql-m201', 'RECONCILIATION',
                            :now, :now, 'user-mysql-m201', 'user-mysql-m201'
                        ),
                        (
                            'food-mysql-m201-frozen', 'fam-mysql-m201', '速冻馄饨', 'instant', '速食',
                            JSON_ARRAY(), JSON_ARRAY(), JSON_ARRAY(),
                            '', '', '', '', '',
                            '2026-10-01', 2.00, '袋', '冷冻',
                            0, 1,
                            NULL, NULL, NULL,
                            :now, :now, 'user-mysql-m201', 'user-mysql-m201'
                        )
                        """
                    ),
                    {"now": now},
                )

            command.upgrade(alembic_cfg, "j3e4f5a6b7c8")

            # Verify no redundant implicit single-column FK index was created on meal_log_record_operations.
            with engine.connect() as conn:
                record_op_indexes = sa.inspect(conn).get_indexes("meal_log_record_operations")
                op_id_indexes = [
                    idx["name"]
                    for idx in record_op_indexes
                    if idx.get("column_names") == ["inventory_operation_id"]
                ]
                assert op_id_indexes == ["ix_meal_log_record_operations_inventory_op"]

                # Rolling-upgrade compatibility: legacy INSERT INTO foods omitting unit_conversions succeeds under strict mode.
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO foods (
                            id, family_id, name, type, category,
                            flavor_tags, scene_tags, suitable_meal_types,
                            source_name, purchase_source, scene, notes, routine_note,
                            stock_unit, storage_location,
                            favorite, row_version,
                            created_at, updated_at
                        ) VALUES (
                            'food-mysql-rolling-legacy', 'fam-mysql-m201', '滚动升级测试', 'packaged', '零食',
                            JSON_ARRAY(), JSON_ARRAY(), JSON_ARRAY(),
                            '', '', '', '', '',
                            '包', '常温',
                            0, 1,
                            :now, :now
                        )
                        """
                    ),
                    {"now": now},
                )
                legacy_conv = conn.execute(
                    sa.text("SELECT unit_conversions FROM foods WHERE id = 'food-mysql-rolling-legacy'")
                ).scalar_one()
                assert legacy_conv in ("[]", [])
                conn.execute(sa.text("DELETE FROM foods WHERE id = 'food-mysql-rolling-legacy'"))
                conn.commit()

            # Verify ORM loads backfilled food batches cleanly with uppercase InventoryStatus & source enums.
            SessionLocal = sessionmaker(bind=engine, future=True)
            with SessionLocal() as db:
                batches = list(
                    db.scalars(
                        select(InventoryItem)
                        .where(
                            InventoryItem.family_id == "fam-mysql-m201",
                            InventoryItem.target_type == InventoryTargetType.FOOD.value,
                        )
                        .order_by(InventoryItem.food_id.asc())
                    )
                )
                assert len(batches) == 2
                by_food = {b.food_id: b for b in batches}
                assert by_food["food-mysql-m201"].status is InventoryStatus.FRESH
                assert by_food["food-mysql-m201"].last_confirmation_source is InventoryConfirmationSource.RECONCILIATION
                assert by_food["food-mysql-m201"].quantity == Decimal("3.50")
                assert by_food["food-mysql-m201-frozen"].status is InventoryStatus.FROZEN

                # Verify MySQL 8.4 enforces all 3 CHECK constraints (PyMySQL maps errno 3819 to OperationalError).
                db.add(
                    InventoryItem(
                        id="bad-mysql-xor",
                        family_id="fam-mysql-m201",
                        target_type=InventoryTargetType.FOOD.value,
                        ingredient_id="ing-mysql-m201",
                        food_id="food-mysql-m201",
                        quantity=Decimal("1.00"),
                        unit="盒",
                        status=InventoryStatus.FRESH,
                        purchase_date=date(2026, 7, 10),
                    )
                )
                with pytest.raises((IntegrityError, OperationalError), match="ck_inventory_items_target_xor"):
                    db.flush()
                db.rollback()

                db.add(
                    InventoryItem(
                        id="bad-mysql-qty",
                        family_id="fam-mysql-m201",
                        target_type=InventoryTargetType.FOOD.value,
                        ingredient_id=None,
                        food_id="food-mysql-m201",
                        quantity=Decimal("2.00"),
                        consumed_quantity=Decimal("3.00"),
                        disposed_quantity=Decimal("0.00"),
                        unit="盒",
                        status=InventoryStatus.FRESH,
                        purchase_date=date(2026, 7, 10),
                    )
                )
                with pytest.raises((IntegrityError, OperationalError), match="ck_inventory_items_quantities_valid"):
                    db.flush()
                db.rollback()

                with pytest.raises(
                    (IntegrityError, OperationalError),
                    match="ck_foods_default_low_stock_threshold_non_negative",
                ):
                    db.execute(
                        sa.text(
                            "UPDATE foods SET default_low_stock_threshold = -1.00 WHERE id = 'food-mysql-m201'"
                        )
                    )
                    db.flush()
                db.rollback()

            # Verify downgrade and re-upgrade round-trip on MySQL 8.4 (including FK-before-index drop order).
            command.downgrade(alembic_cfg, "i2d3e4f5a6b7")
            command.upgrade(alembic_cfg, "j3e4f5a6b7c8")
    finally:
        _drop_all_tables()
        engine.dispose()
