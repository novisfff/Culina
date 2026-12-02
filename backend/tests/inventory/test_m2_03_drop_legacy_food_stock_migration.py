from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.tools.schemas import FOOD_PROFILE_DRAFT_SCHEMA
from app.ai.tools.validation import validate_json_value
from app.core.deps import get_current_auth
from app.core.enums import (
    FoodType,
    InventoryConfirmationSource,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationType,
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
    User,
)
from app.services.ai_contracts.draft_validation import normalize_food_profile_draft_for_tools
from app.services.inventory_operation_history import (
    InventoryOperationDisplaySummary,
    record_operation_line,
    revert_inventory_operation,
    start_operation,
)
from app.services.inventory_versions import InventoryConflictError

BACKEND_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = (
    BACKEND_ROOT
    / "alembic"
    / "versions"
    / "k4f5a6b7c8d9_drop_legacy_food_stock_columns.py"
)

LEGACY_COLUMNS = {
    "stock_quantity",
    "stock_unit",
    "expiry_date",
    "storage_location",
    "inventory_last_confirmed_at",
    "inventory_last_confirmed_by",
    "inventory_confirmation_source",
}


def _load_migration_module():
    spec = spec_from_file_location("drop_legacy_food_stock_columns_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_j3e4_sqlite_tables(conn: sa.Connection) -> None:
    """Create minimal j3e4f5a6b7c8-shaped tables (with legacy foods columns + unified inventory_items)."""
    conn.execute(sa.text("PRAGMA foreign_keys = ON"))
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
            CREATE TABLE foods (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                name VARCHAR(120) NOT NULL,
                type VARCHAR(32) NOT NULL,
                category VARCHAR(120) NOT NULL DEFAULT '',
                default_unit VARCHAR(32) NOT NULL DEFAULT '',
                default_storage VARCHAR(120) NOT NULL DEFAULT '',
                unit_conversions JSON NOT NULL DEFAULT '[]',
                expiry_date DATE NULL,
                stock_quantity NUMERIC(10, 2) NULL,
                stock_unit VARCHAR(32) NOT NULL DEFAULT '',
                storage_location VARCHAR(120) NOT NULL DEFAULT '',
                inventory_last_confirmed_at DATETIME NULL,
                inventory_last_confirmed_by VARCHAR(64) NULL
                    CONSTRAINT fk_foods_inventory_last_confirmed_by_users REFERENCES users(id) ON DELETE SET NULL,
                inventory_confirmation_source VARCHAR(32) NULL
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
                target_type VARCHAR(32) NOT NULL DEFAULT 'ingredient',
                ingredient_id VARCHAR(64) NULL,
                food_id VARCHAR(64) NULL REFERENCES foods(id) ON DELETE RESTRICT,
                quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                consumed_quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                disposed_quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                unit VARCHAR(32) NOT NULL DEFAULT '',
                expiry_date DATE NULL,
                storage_location VARCHAR(120) NOT NULL DEFAULT '',
                last_confirmed_at DATETIME NULL,
                last_confirmed_by VARCHAR(64) NULL REFERENCES users(id) ON DELETE SET NULL,
                last_confirmation_source VARCHAR(32) NULL,
                purchase_date DATE NOT NULL,
                created_at DATETIME NOT NULL
            )
            """
        )
    )


def test_m2_03_migration_upgrade_and_downgrade_roundtrip_sqlite() -> None:
    module = _load_migration_module()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    with engine.begin() as conn:
        _create_j3e4_sqlite_tables(conn)
        conn.execute(sa.text("INSERT INTO users (id, username) VALUES ('u-1', 'owner')"))
        conn.execute(sa.text("INSERT INTO families (id, name) VALUES ('f-1', '测试家')"))
        conn.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    expiry_date, stock_quantity, stock_unit, storage_location,
                    inventory_last_confirmed_at, inventory_last_confirmed_by, inventory_confirmation_source
                ) VALUES (
                    'food-milk', 'f-1', '有机牛奶', 'packaged', '乳品', '盒', '冷藏',
                    '[{"unit": "箱", "ratio_to_default": 6}]',
                    '2026-12-10', 8.00, '盒', '冷藏',
                    '2026-12-01 08:00:00', 'u-1', 'manual_reconciliation'
                )
                """
            )
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    expiry_date, stock_quantity, stock_unit, storage_location
                ) VALUES (
                    'food-empty', 'f-1', '速食面', 'instant', '速食', '袋', '常温', '[]',
                    NULL, NULL, '袋', '常温'
                )
                """
            )
        )
        # 2 batches: 2 盒 (exp 2026-12-10, 冷藏) + 1 箱 (=6 盒, exp 2026-12-20, 常温) -> total 8 盒
        conn.execute(
            sa.text(
                """
                INSERT INTO inventory_items (
                    id, family_id, target_type, food_id, quantity, consumed_quantity, disposed_quantity,
                    unit, expiry_date, storage_location, last_confirmed_at, last_confirmed_by,
                    last_confirmation_source, purchase_date, created_at
                ) VALUES
                (
                    'inv-milk-1', 'f-1', 'food', 'food-milk', 2.00, 0.00, 0.00,
                    '盒', '2026-12-10', '冷藏', '2026-12-01 08:00:00', 'u-1',
                    'manual_reconciliation', '2026-12-01', '2026-12-01 08:00:00'
                ),
                (
                    'inv-milk-2', 'f-1', 'food', 'food-milk', 1.00, 0.00, 0.00,
                    '箱', '2026-12-20', '常温', '2026-12-02 09:30:00', 'u-1',
                    'shopping_intake', '2026-12-02', '2026-12-02 09:30:00'
                )
                """
            )
        )

        # Upgrade: drops all 7 legacy columns and confirmed_by FK
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            module.upgrade()

        cols_after_upgrade = {col["name"] for col in sa.inspect(conn).get_columns("foods")}
        assert LEGACY_COLUMNS.isdisjoint(cols_after_upgrade)
        assert {"default_unit", "default_storage", "unit_conversions"}.issubset(cols_after_upgrade)
        fks_after_upgrade = sa.inspect(conn).get_foreign_keys("foods")
        assert not any("inventory_last_confirmed_by" in (fk.get("constrained_columns") or []) for fk in fks_after_upgrade)

        # Upgrade is idempotent when called again
        with Operations.context(ctx):
            module.upgrade()

        # Downgrade: restores all 7 columns + FK + backfills unit-converted quantities & latest confirmation
        with Operations.context(ctx):
            module.downgrade()

        cols_after_downgrade = {col["name"] for col in sa.inspect(conn).get_columns("foods")}
        assert LEGACY_COLUMNS.issubset(cols_after_downgrade)
        fks_after_downgrade = sa.inspect(conn).get_foreign_keys("foods")
        assert any("inventory_last_confirmed_by" in (fk.get("constrained_columns") or []) for fk in fks_after_downgrade)

        milk_row = conn.execute(
            sa.text(
                """
                SELECT stock_quantity, stock_unit, expiry_date, storage_location,
                       inventory_last_confirmed_at, inventory_last_confirmed_by, inventory_confirmation_source
                FROM foods WHERE id = 'food-milk'
                """
            )
        ).mappings().one()
        assert Decimal(str(milk_row["stock_quantity"])) == Decimal("8.00")
        assert milk_row["stock_unit"] == "盒"
        assert str(milk_row["expiry_date"]) == "2026-12-10"
        assert milk_row["storage_location"] == "常温"
        assert milk_row["inventory_last_confirmed_at"] is not None
        assert milk_row["inventory_last_confirmed_by"] == "u-1"
        assert milk_row["inventory_confirmation_source"] == "shopping_intake"

        empty_row = conn.execute(
            sa.text("SELECT stock_quantity, stock_unit, storage_location FROM foods WHERE id = 'food-empty'")
        ).mappings().one()
        assert empty_row["stock_quantity"] is None
        assert empty_row["stock_unit"] == "袋"
        assert empty_row["storage_location"] == "常温"

        # Re-upgrade cleanly drops columns again
        with Operations.context(ctx):
            module.upgrade()
        cols_final = {col["name"] for col in sa.inspect(conn).get_columns("foods")}
        assert LEGACY_COLUMNS.isdisjoint(cols_final)


@pytest.fixture()
def m2_03_api_env() -> Iterator[tuple[sessionmaker[Session], TestClient, dict[str, str]]]:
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
    with SessionLocal() as db:
        family = Family(id="fam-m2-03", name="M2-03 家庭", motto="", location="")
        user = User(id="user-m2-03", username="owner03", display_name="家长", avatar_seed="", is_active=True)
        membership = Membership(
            id="mem-m2-03",
            family_id=family.id,
            user_id=user.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        ingredient = Ingredient(
            id="ing-m2-03",
            family_id=family.id,
            name="鲜奶原料",
            category="乳品",
            default_unit="盒",
            default_storage="冷藏",
            notes="",
            created_by=user.id,
            updated_by=user.id,
        )
        db.add_all([family, user, membership, ingredient])
        db.commit()

    def _override_db() -> Iterator[Session]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def _override_auth():
        with SessionLocal() as db:
            user_row = db.get(User, "user-m2-03")
            mem_row = db.get(Membership, "mem-m2-03")
            assert user_row is not None and mem_row is not None
            return user_row, mem_row

    fastapi_app.dependency_overrides[get_db] = _override_db
    fastapi_app.dependency_overrides[get_current_auth] = _override_auth
    try:
        yield SessionLocal, TestClient(fastapi_app), {"family_id": "fam-m2-03", "user_id": "user-m2-03", "ingredient_id": "ing-m2-03"}
    finally:
        fastapi_app.dependency_overrides.clear()


def test_food_api_contract_pure_profile_writes_and_derived_read_fields(
    m2_03_api_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    SessionLocal, client, ids = m2_03_api_env

    # Create pure profile with default_unit/default_storage/default_low_stock_threshold/unit_conversions
    create_resp = client.post(
        "/api/foods",
        json={
            "name": "巴氏鲜奶",
            "type": "packaged",
            "category": "乳品",
            "default_unit": "盒",
            "default_storage": "冷藏",
            "default_low_stock_threshold": 2,
            "linked_ingredient_id": ids["ingredient_id"],
            "unit_conversions": [{"unit": "箱", "ratio_to_default": 6}],
            # Legacy inline stock keys are ignored by profile schema (never materialize batches)
            "stock_quantity": 5,
            "expiry_date": "2026-12-30",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    body = create_resp.json()
    assert body["default_unit"] == "盒"
    assert body["default_storage"] == "冷藏"
    assert body["default_low_stock_threshold"] == 2.0
    assert body["linked_ingredient_id"] == ids["ingredient_id"]
    assert body["stock_quantity"] is None
    assert body["stock_unit"] == "盒"
    assert body["storage_location"] == "冷藏"
    assert body["expiry_date"] is None

    with SessionLocal() as db:
        assert list(db.scalars(select(InventoryItem).where(InventoryItem.food_id == body["id"]))) == []

    # Restock via batch endpoint updates derived read-only fields on FoodOut
    restock = client.post(
        f"/api/foods/{body['id']}/stock/restock",
        json={"expected_row_version": body["row_version"], "quantity": 1, "unit": "箱", "expiry_date": "2026-12-25", "storage_location": "冷藏"},
    )
    assert restock.status_code == 200, restock.text
    restocked = restock.json()
    assert restocked["stock_quantity"] == 6.0
    assert restocked["stock_unit"] == "盒"
    assert restocked["expiry_date"] == "2026-12-25"

    # Switching away from stock-managed type while active batch exists is rejected
    bad_type = client.patch(
        f"/api/foods/{body['id']}",
        json={
            "name": "巴氏鲜奶",
            "type": "takeout",
            "category": "乳品",
            "expected_row_version": restocked["row_version"],
        },
    )
    assert bad_type.status_code == 400


def test_ai_food_profile_schema_and_validation_reject_legacy_stock_fields(
    m2_03_api_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    SessionLocal, _client, ids = m2_03_api_env
    props = FOOD_PROFILE_DRAFT_SCHEMA["properties"]
    for dropped in ("stock_quantity", "stock_unit", "expiry_date", "storage_location"):
        assert dropped not in props
    for kept in ("default_unit", "default_storage", "default_low_stock_threshold", "linked_ingredient_id", "unit_conversions"):
        assert kept in props

    valid_draft = {
        "draftType": "food_profile",
        "schemaVersion": "food_profile.v1",
        "name": "燕麦奶",
        "type": "packaged",
        "category": "饮品",
        "default_unit": "盒",
        "default_storage": "冷藏",
        "default_low_stock_threshold": 2,
        "unit_conversions": [{"unit": "箱", "ratio_to_default": 6}],
    }
    validate_json_value(valid_draft, FOOD_PROFILE_DRAFT_SCHEMA, location="food_profile")

    with SessionLocal() as db:
        normalized = normalize_food_profile_draft_for_tools(
            db,
            family_id=ids["family_id"],
            payload=valid_draft,
        )
        assert normalized["default_unit"] == "盒"
        assert normalized["default_storage"] == "冷藏"
        assert normalized["default_low_stock_threshold"] == 2.0

        with pytest.raises(ValueError, match="成品库存数量与到期日请使用库存入库或库存操作处理"):
            normalize_food_profile_draft_for_tools(
                db,
                family_id=ids["family_id"],
                payload={
                    **valid_draft,
                    "stock_quantity": 3,
                },
            )


def test_legacy_non_guard_food_operation_returns_operation_not_revertible(
    m2_03_api_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    SessionLocal, _client, ids = m2_03_api_env
    now = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)

    with SessionLocal() as db:
        food = Food(
            id="food-legacy-op",
            family_id=ids["family_id"],
            name="旧台账酸奶",
            type=FoodType.PACKAGED.value,
            category="乳品",
            default_unit="盒",
            default_storage="冷藏",
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(food)
        db.flush()
        op = start_operation(
            db,
            family_id=ids["family_id"],
            actor_id=ids["user_id"],
            operation_type=InventoryOperationType.CONSUME,
            client_request_id="legacy-food-op-1",
            request_hash="hash-legacy-food-op-1",
            summary=InventoryOperationDisplaySummary(title="旧版成品扣减", description="1 盒"),
        )
        op.applied_at = now
        op.revertible_until = now + timedelta(hours=1)
        db.flush()
        record_operation_line(
            db,
            operation=op,
            sequence=1,
            entity_type=InventoryOperationEntityType.FOOD,
            entity_id=food.id,
            change_type=InventoryOperationChangeType.UPDATE,
            before_snapshot={"id": food.id, "stock_quantity": "2.00", "stock_unit": "盒"},
            after_snapshot={"id": food.id, "stock_quantity": "1.00", "stock_unit": "盒"},
            before_row_version=1,
            after_row_version=1,
            change_metadata={"action": "consume"},
        )
        db.commit()

        with pytest.raises(InventoryConflictError) as exc_info:
            revert_inventory_operation(
                db,
                family_id=ids["family_id"],
                operation_id=op.id,
                user_id=ids["user_id"],
                user_role=UserRole.OWNER,
                now=now + timedelta(minutes=5),
            )
        assert exc_info.value.code == "operation_not_revertible"
