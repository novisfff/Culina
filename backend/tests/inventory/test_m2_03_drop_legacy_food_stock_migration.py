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
from types import SimpleNamespace
from app.services.ai_contracts.draft_validation import (
    normalize_food_profile_draft_for_tools,
)
from app.services.ai_revert.adapters.inventory_operation_ref import (
    InventoryOperationRefAdapter,
)
from app.services.ai_revert.errors import AIRevertAdapterVersionUnsupported
from app.services.ai_revert.types import AIRevertContext
from app.services.food_inventory import load_food_stock_summary
from app.services.inventory_operation_history import (
    InventoryOperationDisplaySummary,
    get_inventory_operation_detail,
    list_inventory_operations,
    record_operation_line,
    revert_inventory_operation,
    start_operation,
)
from app.schemas.inventory_operations import (
    FoodReconciliationRequest,
    InventoryReconciliationRequest,
)
from app.services.inventory_reconciliation import apply_inventory_reconciliation
from app.services.inventory_versions import InventoryConflictError
from app.services.search.documents import build_food_search_document
from app.services.serializers import serialize_food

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
                entered_quantity NUMERIC(10, 2) NULL,
                entered_unit VARCHAR(32) NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'fresh',
                expiry_date DATE NULL,
                storage_location VARCHAR(120) NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                low_stock_threshold NUMERIC(10, 2) NULL,
                row_version INTEGER NOT NULL DEFAULT 1,
                expiry_alert_snoozed_until DATE NULL,
                expiry_reviewed_at DATETIME NULL,
                expiry_reviewed_by VARCHAR(64) NULL,
                last_confirmed_at DATETIME NULL,
                last_confirmed_by VARCHAR(64) NULL REFERENCES users(id) ON DELETE SET NULL,
                last_confirmation_source VARCHAR(32) NULL,
                purchase_date DATE NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL DEFAULT '2026-12-01 00:00:00',
                created_by VARCHAR(64) NULL,
                updated_by VARCHAR(64) NULL
            )
            """
        )
    )


def test_m2_03_migration_upgrade_and_downgrade_roundtrip_sqlite() -> None:
    module = _load_migration_module()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    future_early = (date.today() + timedelta(days=15)).isoformat()
    future_late = (date.today() + timedelta(days=30)).isoformat()

    with engine.begin() as conn:
        _create_j3e4_sqlite_tables(conn)
        conn.execute(sa.text("INSERT INTO users (id, username) VALUES ('u-1', 'owner')"))
        conn.execute(sa.text("INSERT INTO families (id, name) VALUES ('f-1', '测试家')"))
        conn.execute(
            sa.text(
                f"""
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    expiry_date, stock_quantity, stock_unit, storage_location,
                    inventory_last_confirmed_at, inventory_last_confirmed_by, inventory_confirmation_source
                ) VALUES (
                    'food-milk', 'f-1', '有机牛奶', 'packaged', '乳品', '盒', '冷藏',
                    '[{{"unit": "箱", "ratio_to_default": 6}}]',
                    '{future_early}', 8.00, '盒', '冷藏',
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
        # 2 batches: 2 盒 (exp future_early, 冷藏) + 1 箱 (=6 盒, exp future_late, 常温) -> total 8 盒
        conn.execute(
            sa.text(
                f"""
                INSERT INTO inventory_items (
                    id, family_id, target_type, food_id, quantity, consumed_quantity, disposed_quantity,
                    unit, expiry_date, storage_location, last_confirmed_at, last_confirmed_by,
                    last_confirmation_source, purchase_date, created_at
                ) VALUES
                (
                    'inv-milk-1', 'f-1', 'food', 'food-milk', 2.00, 0.00, 0.00,
                    '盒', '{future_early}', '冷藏', '2026-12-01 08:00:00', 'u-1',
                    'manual_reconciliation', '2026-12-01', '2026-12-01 08:00:00'
                ),
                (
                    'inv-milk-2', 'f-1', 'food', 'food-milk', 1.00, 0.00, 0.00,
                    '箱', '{future_late}', '常温', '2026-12-02 09:30:00', 'u-1',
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
        assert str(milk_row["expiry_date"]) == future_early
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

    # Reject legacy inline stock/expiry writes on POST /api/foods (fail-closed)
    rejected_create = client.post(
        "/api/foods",
        json={
            "name": "巴氏鲜奶",
            "type": "packaged",
            "category": "乳品",
            "default_unit": "盒",
            "default_storage": "冷藏",
            "stock_quantity": 5,
            "expiry_date": "2026-12-30",
        },
    )
    assert rejected_create.status_code == 400, rejected_create.text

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
        json={"expected_row_version": body["row_version"], "quantity": 1, "unit": "箱", "expiry_date": "2026-12-25", "storage_location": "冷冻"},
    )
    assert restock.status_code == 200, restock.text
    restocked = restock.json()
    assert restocked["stock_quantity"] == 6.0
    assert restocked["stock_unit"] == "盒"
    assert restocked["expiry_date"] == "2026-12-25"
    assert restocked["storage_location"] == "冷冻"
    assert restocked["default_storage"] == "冷藏"

    # PATCH echoing exact derived stock_quantity/expiry_date succeeds
    echo_patch = client.patch(
        f"/api/foods/{body['id']}",
        json={
            "name": "巴氏鲜奶",
            "type": "packaged",
            "category": "乳品",
            "default_unit": "盒",
            "default_storage": "",
            "stock_quantity": 6.0,
            "expiry_date": "2026-12-25",
            "expected_row_version": restocked["row_version"],
        },
    )
    assert echo_patch.status_code == 200, echo_patch.text
    patched = echo_patch.json()
    # default_storage remains pure "" without leaking live batch location "冷冻"
    assert patched["default_storage"] == ""
    assert patched["storage_location"] == "冷冻"

    # PATCH changing stock_quantity or expiry_date is rejected fail-closed
    bad_stock_patch = client.patch(
        f"/api/foods/{body['id']}",
        json={
            "name": "巴氏鲜奶",
            "type": "packaged",
            "category": "乳品",
            "default_unit": "盒",
            "stock_quantity": 99,
            "expected_row_version": patched["row_version"],
        },
    )
    assert bad_stock_patch.status_code == 400

    # Clearing default_unit while active batches exist is rejected
    clear_unit_patch = client.patch(
        f"/api/foods/{body['id']}",
        json={
            "name": "巴氏鲜奶",
            "type": "packaged",
            "category": "乳品",
            "default_unit": "",
            "expected_row_version": patched["row_version"],
        },
    )
    assert clear_unit_patch.status_code == 400

    # Switching away from stock-managed type while active batch exists is rejected
    bad_type = client.patch(
        f"/api/foods/{body['id']}",
        json={
            "name": "巴氏鲜奶",
            "type": "takeout",
            "category": "乳品",
            "expected_row_version": patched["row_version"],
        },
    )
    assert bad_type.status_code == 400


def test_ai_food_profile_schema_and_validation_reject_legacy_stock_fields(
    m2_03_api_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    SessionLocal, _client, ids = m2_03_api_env
    props = FOOD_PROFILE_DRAFT_SCHEMA["properties"]
    payload_props = props["payload"]["properties"]
    for dropped in ("stock_quantity", "stock_unit", "expiry_date", "storage_location"):
        assert dropped not in props
        assert dropped not in payload_props
    for kept in ("default_unit", "default_storage", "default_low_stock_threshold", "linked_ingredient_id", "unit_conversions"):
        assert kept in payload_props

    valid_draft = {
        "draftType": "food_profile",
        "schemaVersion": "food_profile_operation.v1",
        "action": "create",
        "payload": {
            "name": "燕麦奶",
            "type": "packaged",
            "category": "饮品",
            "default_unit": "盒",
            "default_storage": "冷藏",
            "default_low_stock_threshold": 2,
            "unit_conversions": [{"unit": "箱", "ratio_to_default": 6}],
        },
    }
    validate_json_value(valid_draft, FOOD_PROFILE_DRAFT_SCHEMA, location="food_profile")

    with SessionLocal() as db:
        normalized = normalize_food_profile_draft_for_tools(
            db,
            family_id=ids["family_id"],
            payload=valid_draft,
        )
        assert normalized["payload"]["default_unit"] == "盒"
        assert normalized["payload"]["default_storage"] == "冷藏"
        assert normalized["payload"]["default_low_stock_threshold"] == 2.0

        with pytest.raises(ValueError, match="成品库存数量与到期日请使用库存入库或库存操作处理"):
            normalize_food_profile_draft_for_tools(
                db,
                family_id=ids["family_id"],
                payload={
                    **valid_draft,
                    "payload": {
                        **valid_draft["payload"],
                        "stock_quantity": 3,
                    },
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

        # History list and detail both mark retired legacy FOOD UPDATE op non-revertible
        listed = list_inventory_operations(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            user_role=UserRole.OWNER,
            now=now + timedelta(minutes=5),
        )
        assert len(listed) == 1
        assert listed[0].can_revert is False

        detail = get_inventory_operation_detail(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            user_role=UserRole.OWNER,
            operation_id=op.id,
            now=now + timedelta(minutes=5),
        )
        assert detail.can_revert is False

        # AI revert adapter maps legacy_food_stock_retired to permanent version-unsupported error
        adapter = InventoryOperationRefAdapter()
        with pytest.raises(AIRevertAdapterVersionUnsupported):
            adapter.revert(
                AIRevertContext(
                    db=db,
                    family_id=ids["family_id"],
                    actor_user_id=ids["user_id"],
                    actor_role=UserRole.OWNER,
                    operation=SimpleNamespace(
                        revert_context_json={
                            "schema_version": 1,
                            "inventory_operation_id": op.id,
                        }
                    ),
                    now=now + timedelta(minutes=5),
                )
            )


def test_m2_03_sqlite_fk_enforcement_preserves_children_and_fails_closed_in_caller_tx() -> None:
    module = _load_migration_module()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    @sa.event.listens_for(engine, "connect")
    def _set_sqlite_fk(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    with engine.connect() as conn:
        # Setup tables with ON DELETE CASCADE on inventory_items and ON DELETE SET NULL on shopping_list_items
        conn.execute(sa.text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, username VARCHAR(64) NOT NULL)"))
        conn.execute(sa.text("CREATE TABLE families (id VARCHAR(64) PRIMARY KEY, name VARCHAR(120) NOT NULL)"))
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
                    inventory_last_confirmed_by VARCHAR(64) NULL,
                    inventory_confirmation_source VARCHAR(32) NULL,
                    FOREIGN KEY (inventory_last_confirmed_by) REFERENCES users(id) ON DELETE SET NULL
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
                    food_id VARCHAR(64) NULL REFERENCES foods(id) ON DELETE CASCADE,
                    quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                    consumed_quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                    disposed_quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                    unit VARCHAR(32) NOT NULL DEFAULT '',
                    entered_quantity NUMERIC(10, 2) NULL,
                    entered_unit VARCHAR(32) NULL,
                    status VARCHAR(32) NOT NULL DEFAULT 'fresh',
                    expiry_date DATE NULL,
                    storage_location VARCHAR(120) NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    low_stock_threshold NUMERIC(10, 2) NULL,
                    row_version INTEGER NOT NULL DEFAULT 1,
                    expiry_alert_snoozed_until DATE NULL,
                    expiry_reviewed_at DATETIME NULL,
                    expiry_reviewed_by VARCHAR(64) NULL,
                    last_confirmed_at DATETIME NULL,
                    last_confirmed_by VARCHAR(64) NULL REFERENCES users(id) ON DELETE SET NULL,
                    last_confirmation_source VARCHAR(32) NULL,
                    purchase_date DATE NOT NULL,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL DEFAULT '2026-12-01 00:00:00',
                    created_by VARCHAR(64) NULL,
                    updated_by VARCHAR(64) NULL
                )
                """
            )
        )
        conn.execute(
            sa.text(
                """
                CREATE TABLE shopping_list_items (
                    id VARCHAR(64) PRIMARY KEY,
                    family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                    food_id VARCHAR(64) NULL REFERENCES foods(id) ON DELETE SET NULL
                )
                """
            )
        )
        conn.execute(sa.text("INSERT INTO users (id, username) VALUES ('u-1', 'owner')"))
        conn.execute(sa.text("INSERT INTO families (id, name) VALUES ('f-1', '测试家')"))
        conn.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    expiry_date, stock_quantity, stock_unit, storage_location
                ) VALUES (
                    'food-fk', 'f-1', '酸奶', 'packaged', '乳品', '盒', '冷藏', '[]',
                    '2026-12-20', 3.00, '盒', '冷藏'
                )
                """
            )
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO inventory_items (
                    id, family_id, target_type, food_id, quantity, consumed_quantity, disposed_quantity,
                    unit, expiry_date, storage_location, purchase_date, created_at
                ) VALUES (
                    'inv-fk-1', 'f-1', 'food', 'food-fk', 3.00, 0.00, 0.00,
                    '盒', '2026-12-20', '冷藏', '2026-12-01', '2026-12-01 08:00:00'
                )
                """
            )
        )
        conn.execute(
            sa.text("INSERT INTO shopping_list_items (id, family_id, food_id) VALUES ('shop-fk-1', 'f-1', 'food-fk')")
        )
        conn.commit()

        # Inside an explicit active SQLite transaction with PRAGMA foreign_keys = ON, upgrade fails closed BEFORE DDL
        with conn.begin():
            # Trigger SQLite's actual BEGIN (pysqlite defers BEGIN until first DML)
            conn.execute(sa.text("UPDATE foods SET name = name WHERE id = 'food-fk'"))
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                with pytest.raises(RuntimeError, match="foreign_keys"):
                    module.upgrade()
            # Columns and children are completely untouched
            assert LEGACY_COLUMNS.issubset({col["name"] for col in sa.inspect(conn).get_columns("foods")})
            assert conn.execute(sa.text("SELECT COUNT(*) FROM inventory_items")).scalar_one() == 1
            assert conn.execute(sa.text("SELECT food_id FROM shopping_list_items WHERE id = 'shop-fk-1'")).scalar_one() == "food-fk"

        # Without caller-opened transaction (normal Alembic env.py path), upgrade preserves all child rows and restores PRAGMA foreign_keys = ON
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            module.upgrade()

        assert conn.execute(sa.text("PRAGMA foreign_keys")).scalar_one() == 1
        assert LEGACY_COLUMNS.isdisjoint({col["name"] for col in sa.inspect(conn).get_columns("foods")})
        assert conn.execute(sa.text("SELECT COUNT(*) FROM inventory_items WHERE food_id = 'food-fk'")).scalar_one() == 1
        assert conn.execute(sa.text("SELECT food_id FROM shopping_list_items WHERE id = 'shop-fk-1'")).scalar_one() == "food-fk"


def test_m2_03_migration_catchup_sync_and_downgrade_guards() -> None:
    module = _load_migration_module()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    future_late = (date.today() + timedelta(days=25)).isoformat()
    future_extra = (date.today() + timedelta(days=30)).isoformat()

    with engine.begin() as conn:
        _create_j3e4_sqlite_tables(conn)
        conn.execute(sa.text("INSERT INTO users (id, username) VALUES ('u-1', 'owner'), ('u-2', 'member')"))
        conn.execute(sa.text("INSERT INTO families (id, name) VALUES ('f-1', '测试家'), ('f-2', '邻居家')"))
        # Food with late inline positive stock & zero batches -> catch-up creates batch before column drop
        conn.execute(
            sa.text(
                f"""
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    expiry_date, stock_quantity, stock_unit, storage_location,
                    inventory_last_confirmed_at, inventory_last_confirmed_by, inventory_confirmation_source
                ) VALUES (
                    'food-late', 'f-1', '晚写入酸奶', 'packaged', '乳品', '盒', '冷藏', '[]',
                    '{future_late}', 4.00, '盒', '冷藏',
                    '2026-12-02 10:00:00', 'u-1', 'manual_reconciliation'
                )
                """
            )
        )
        # Food with explicit zero stock (without confirmation timestamp) -> preserved as 0, never lost to NULL
        conn.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    expiry_date, stock_quantity, stock_unit, storage_location
                ) VALUES (
                    'food-explicit-zero', 'f-1', '明确零库存', 'packaged', '乳品', '盒', '冷藏', '[]',
                    NULL, 0.00, '盒', '冷藏'
                )
                """
            )
        )
        # Food whose untouched M2-01 deterministic batch (5) was cleared to NULL -> stale backfill row deleted
        conn.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    expiry_date, stock_quantity, stock_unit, storage_location
                ) VALUES (
                    'food-cleared-null', 'f-1', '已清空库存', 'packaged', '乳品', '盒', '冷藏', '[]',
                    NULL, NULL, '盒', '冷藏'
                )
                """
            )
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO inventory_items (
                    id, family_id, target_type, food_id, quantity, consumed_quantity, disposed_quantity,
                    unit, expiry_date, storage_location, purchase_date, created_at
                ) VALUES (
                    'inv-food-food-cleared-null', 'f-1', 'food', 'food-cleared-null', 5.00, 0.00, 0.00,
                    '盒', NULL, '冷藏', '2026-12-01', '2026-12-01 08:00:00'
                )
                """
            )
        )
        # Food whose confirmation timestamp stayed equal while confirmed_by changed u-1 -> u-2
        conn.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    expiry_date, stock_quantity, stock_unit, storage_location,
                    inventory_last_confirmed_at, inventory_last_confirmed_by, inventory_confirmation_source
                ) VALUES (
                    'food-confirm-by', 'f-1', '确认人变更', 'packaged', '乳品', '盒', '冷藏', '[]',
                    NULL, 2.00, '盒', '冷藏',
                    '2026-12-02 10:00:00', 'u-2', 'manual_reconciliation'
                )
                """
            )
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO inventory_items (
                    id, family_id, target_type, food_id, quantity, consumed_quantity, disposed_quantity,
                    unit, expiry_date, storage_location, last_confirmed_at, last_confirmed_by,
                    last_confirmation_source, purchase_date, created_at
                ) VALUES (
                    'inv-food-food-confirm-by', 'f-1', 'food', 'food-confirm-by', 2.00, 0.00, 0.00,
                    '盒', NULL, '冷藏', '2026-12-02 10:00:00', 'u-1',
                    'manual_reconciliation', '2026-12-01', '2026-12-01 08:00:00'
                )
                """
            )
        )
        # Upgrade runs catch-up sync before dropping columns
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            module.upgrade()

        late_batch = conn.execute(
            sa.text("SELECT quantity, unit, expiry_date, storage_location FROM inventory_items WHERE food_id = 'food-late'")
        ).mappings().one()
        assert Decimal(str(late_batch["quantity"])) == Decimal("4.00")
        assert late_batch["unit"] == "盒"
        assert str(late_batch["expiry_date"]) == future_late

        zero_batch = conn.execute(
            sa.text("SELECT quantity FROM inventory_items WHERE food_id = 'food-explicit-zero'")
        ).mappings().one()
        assert Decimal(str(zero_batch["quantity"])) == Decimal("0.00")

        # Stale deterministic backfill row deleted when legacy stock_quantity was cleared to NULL
        assert conn.execute(
            sa.text("SELECT COUNT(*) FROM inventory_items WHERE food_id = 'food-cleared-null'")
        ).scalar_one() == 0

        # Confirm actor u-1 -> u-2 synced even with identical timestamp
        assert conn.execute(
            sa.text("SELECT last_confirmed_by FROM inventory_items WHERE food_id = 'food-confirm-by'")
        ).scalar_one() == "u-2"

        # Insert an unconvertible unit batch -> downgrade fails closed BEFORE DDL
        conn.execute(
            sa.text(
                f"""
                INSERT INTO inventory_items (
                    id, family_id, target_type, food_id, quantity, consumed_quantity, disposed_quantity,
                    unit, expiry_date, storage_location, purchase_date, created_at
                ) VALUES (
                    'inv-bad-unit', 'f-1', 'food', 'food-late', 2.00, 0.00, 0.00,
                    '瓶', '{future_extra}', '冷藏', '2026-12-02', '2026-12-02 12:00:00'
                )
                """
            )
        )
        with Operations.context(ctx):
            with pytest.raises(RuntimeError, match="cannot convert"):
                module.downgrade()
        assert LEGACY_COLUMNS.isdisjoint({col["name"] for col in sa.inspect(conn).get_columns("foods")})

        # Blank-unit positive batch mixed with canonical unit '盒' -> downgrade fails closed BEFORE DDL
        conn.execute(sa.text("UPDATE inventory_items SET unit = '' WHERE id = 'inv-bad-unit'"))
        with Operations.context(ctx):
            with pytest.raises(RuntimeError, match="blank unit"):
                module.downgrade()
        assert LEGACY_COLUMNS.isdisjoint({col["name"] for col in sa.inspect(conn).get_columns("foods")})

        # Fix unit to '盒' but add cross-family batch -> downgrade fails closed BEFORE DDL
        conn.execute(sa.text("UPDATE inventory_items SET unit = '盒', family_id = 'f-2' WHERE id = 'inv-bad-unit'"))
        with Operations.context(ctx):
            with pytest.raises(RuntimeError, match="cross-family"):
                module.downgrade()
        assert LEGACY_COLUMNS.isdisjoint({col["name"] for col in sa.inspect(conn).get_columns("foods")})

        # Fix family_id to 'f-1' and test expired + usable batch expiry selection parity
        conn.execute(
            sa.text(
                """
                UPDATE inventory_items
                SET family_id = 'f-1', expiry_date = '2020-01-01', quantity = 1.00
                WHERE id = 'inv-bad-unit'
                """
            )
        )
        with Operations.context(ctx):
            module.downgrade()
        downgraded = conn.execute(
            sa.text("SELECT stock_quantity, expiry_date FROM foods WHERE id = 'food-late'")
        ).mappings().one()
        assert Decimal(str(downgraded["stock_quantity"])) == Decimal("5.00")
        # Earliest non-expired usable batch beats expired 2020-01-01
        assert str(downgraded["expiry_date"]) == future_late
        # Explicit 0 round-trips back to 0.00 (not NULL), cleared NULL stays NULL
        assert Decimal(str(conn.execute(sa.text("SELECT stock_quantity FROM foods WHERE id = 'food-explicit-zero'")).scalar_one())) == Decimal("0.00")
        assert conn.execute(sa.text("SELECT stock_quantity FROM foods WHERE id = 'food-cleared-null'")).scalar_one() is None


def test_zero_batch_food_reconciliation_rejected_and_search_indexes_live_batch_location(
    m2_03_api_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    SessionLocal, _client, ids = m2_03_api_env
    now = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)

    with SessionLocal() as db:
        food = Food(
            id="food-recon-empty",
            family_id=ids["family_id"],
            name="零批次酸奶",
            type=FoodType.PACKAGED.value,
            category="乳品",
            default_unit="盒",
            default_storage="",
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(food)
        db.commit()

        # Zero-batch food confirm & set_stock(0) fail closed with 409 scope_changed
        with pytest.raises(InventoryConflictError) as confirm_exc:
            apply_inventory_reconciliation(
                db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                user_role=UserRole.OWNER,
                business_date=date(2026, 12, 3),
                applied_at=now,
                request=InventoryReconciliationRequest(
                    client_request_id="req-empty-confirm",
                    scope="all",
                    groups=[
                        FoodReconciliationRequest(
                            kind="food",
                            food_id=food.id,
                            expected_row_version=food.row_version,
                            action="confirm",
                        )
                    ],
                ),
            )
        assert confirm_exc.value.code == "scope_changed"

        with pytest.raises(InventoryConflictError) as zero_exc:
            apply_inventory_reconciliation(
                db,
                family_id=ids["family_id"],
                user_id=ids["user_id"],
                user_role=UserRole.OWNER,
                business_date=date(2026, 12, 3),
                applied_at=now,
                request=InventoryReconciliationRequest(
                    client_request_id="req-empty-zero",
                    scope="all",
                    groups=[
                        FoodReconciliationRequest(
                            kind="food",
                            food_id=food.id,
                            expected_row_version=food.row_version,
                            action="set_stock",
                            stock_quantity=Decimal("0"),
                        )
                    ],
                ),
            )
        assert zero_exc.value.code == "scope_changed"

        # Add active batch in "冷冻" while food.default_storage stays "" -> serializer keeps default_storage "" and search indexes "冷冻"
        batch = InventoryItem(
            id="inv-live-loc",
            family_id=ids["family_id"],
            target_type=InventoryTargetType.FOOD,
            food_id=food.id,
            quantity=Decimal("2.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="盒",
            storage_location="冷冻",
            status=InventoryStatus.FROZEN,
            purchase_date=date(2026, 12, 3),
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(batch)
        db.commit()

        summary = load_food_stock_summary(db, family_id=ids["family_id"], food=food)
        serialized = serialize_food(food, {}, stock_summary=summary)
        assert serialized["default_storage"] == ""
        assert serialized["storage_location"] == "冷冻"

        doc = build_food_search_document(food, stock_summary=summary)
        assert "冷冻" in doc.keyword_text
        assert "冷冻" in doc.semantic_text
        assert doc.metadata_json["storage_location"] == "冷冻"


def test_ai_food_profile_approval_migrates_legacy_unit_storage_and_populates_before(
    m2_03_api_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    SessionLocal, _client, ids = m2_03_api_env

    with SessionLocal() as db:
        food = Food(
            id="food-before-check",
            family_id=ids["family_id"],
            name="酸奶档案",
            type=FoodType.PACKAGED.value,
            category="乳品",
            default_unit="盒",
            default_storage="冷藏",
            default_low_stock_threshold=Decimal("2.00"),
            linked_ingredient_id=ids["ingredient_id"],
            unit_conversions=[{"unit": "箱", "ratio_to_default": 6}],
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(food)
        db.commit()

        # Approval phase migrates legacy stock_unit/storage_location when stock_quantity/expiry_date are absent
        # and populates before with all profile default fields
        validated = normalize_food_profile_draft_for_tools(
            db,
            family_id=ids["family_id"],
            payload={
                "draftType": "food_profile",
                "schemaVersion": "food_profile_operation.v1",
                "action": "update",
                "targetId": food.id,
                "expectedRowVersion": food.row_version,
                "payload": {
                    "name": "酸奶档案",
                    "type": "packaged",
                    "category": "乳品",
                    "stock_unit": "瓶",
                    "storage_location": " 冷冻 ",
                },
            },
            phase="approval",
        )
        assert validated["payload"]["default_unit"] == "瓶"
        assert validated["payload"]["default_storage"] == "冷冻"
        assert "stock_unit" not in validated["payload"]
        assert "storage_location" not in validated["payload"]
        assert validated["before"]["default_unit"] == "盒"
        assert validated["before"]["default_storage"] == "冷藏"
        assert validated["before"]["linked_ingredient_id"] == ids["ingredient_id"]
        assert validated["before"]["linked_ingredient_name"] == "鲜奶原料"
        assert validated["before"]["default_low_stock_threshold"] == 2.0
        assert validated["before"]["unit_conversions"] == [{"unit": "箱", "ratio_to_default": 6}]


def test_m2_03_r2_sqlite_custom_fk_with_catchup_and_reused_conn_fk_check() -> None:
    module = _load_migration_module()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    @sa.event.listens_for(engine, "connect")
    def _set_sqlite_fk(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    with engine.connect() as conn:
        conn.execute(sa.text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, username VARCHAR(64) NOT NULL)"))
        conn.execute(sa.text("CREATE TABLE families (id VARCHAR(64) PRIMARY KEY, name VARCHAR(120) NOT NULL)"))
        # Custom-named table-level FK on inventory_last_confirmed_by (not LEGACY_CONFIRMED_BY_FK)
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
                    inventory_last_confirmed_by VARCHAR(64) NULL,
                    inventory_confirmation_source VARCHAR(32) NULL,
                    CONSTRAINT fk_custom_confirmed_user FOREIGN KEY (inventory_last_confirmed_by) REFERENCES users(id) ON DELETE SET NULL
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
                    food_id VARCHAR(64) NULL REFERENCES foods(id) ON DELETE CASCADE,
                    quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                    consumed_quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                    disposed_quantity NUMERIC(10, 2) NOT NULL DEFAULT 0,
                    unit VARCHAR(32) NOT NULL DEFAULT '',
                    entered_quantity NUMERIC(10, 2) NULL,
                    entered_unit VARCHAR(32) NULL,
                    status VARCHAR(32) NOT NULL DEFAULT 'fresh',
                    expiry_date DATE NULL,
                    storage_location VARCHAR(120) NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    low_stock_threshold NUMERIC(10, 2) NULL,
                    row_version INTEGER NOT NULL DEFAULT 1,
                    expiry_alert_snoozed_until DATE NULL,
                    expiry_reviewed_at DATETIME NULL,
                    expiry_reviewed_by VARCHAR(64) NULL,
                    last_confirmed_at DATETIME NULL,
                    last_confirmed_by VARCHAR(64) NULL REFERENCES users(id) ON DELETE SET NULL,
                    last_confirmation_source VARCHAR(32) NULL,
                    purchase_date DATE NOT NULL,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL DEFAULT '2026-12-01 00:00:00',
                    created_by VARCHAR(64) NULL,
                    updated_by VARCHAR(64) NULL
                )
                """
            )
        )
        conn.execute(
            sa.text(
                """
                CREATE TABLE shopping_list_items (
                    id VARCHAR(64) PRIMARY KEY,
                    family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                    food_id VARCHAR(64) NULL REFERENCES foods(id) ON DELETE RESTRICT
                )
                """
            )
        )
        conn.execute(sa.text("INSERT INTO users (id, username) VALUES ('u-1', 'owner')"))
        conn.execute(sa.text("INSERT INTO families (id, name) VALUES ('f-1', '测试家')"))
        # Zero batches + legacy stock -> triggers catch-up INSERT during upgrade!
        conn.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    expiry_date, stock_quantity, stock_unit, storage_location
                ) VALUES (
                    'food-custom-fk', 'f-1', '鲜奶', 'packaged', '乳品', '', '冷藏', '[]',
                    NULL, 3.00, '盒', '冷藏'
                )
                """
            )
        )
        conn.commit()

        # Simulate Alembic env.py logical transaction (no prior DML) with PRAGMA foreign_keys = ON
        with conn.begin():
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                module.upgrade()

        # Rebuild succeeded, backfilled default_unit + batch, AND PRAGMA foreign_keys is restored to 1
        assert conn.execute(sa.text("PRAGMA foreign_keys")).scalar_one() == 1
        assert LEGACY_COLUMNS.isdisjoint({col["name"] for col in sa.inspect(conn).get_columns("foods")})
        assert conn.execute(sa.text("SELECT default_unit FROM foods WHERE id = 'food-custom-fk'")).scalar_one() == "盒"
        assert conn.execute(sa.text("SELECT COUNT(*) FROM inventory_items WHERE food_id = 'food-custom-fk'")).scalar_one() == 1
        # Reused connection STILL enforces foreign keys (rejects orphan shopping_list_items row)
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(sa.text("INSERT INTO shopping_list_items (id, family_id, food_id) VALUES ('bad-shop', 'f-1', 'missing-food')"))


def test_m2_03_r2_consume_blank_default_unit_patch_guards_ai_blank_storage_and_freetext_intake(
    m2_03_api_env: tuple[sessionmaker[Session], TestClient, dict[str, str]],
) -> None:
    from app.models.domain import ShoppingListItem
    from app.schemas.inventory_intake import InventoryIntakeItemRequest, InventoryIntakeRequest
    from app.services.ai_operations.foods import execute_food_profile_draft
    from app.services.inventory_intake import apply_inventory_intake

    SessionLocal, client, ids = m2_03_api_env

    # 1. POST /api/foods rejects legacy-only stock_unit/storage_location without default_*
    legacy_create = client.post(
        "/api/foods",
        json={"name": "旧接口酸奶", "type": "packaged", "category": "乳品", "stock_unit": "盒", "storage_location": "冷藏"},
    )
    assert legacy_create.status_code == 400

    # 2. Food with blank default_unit + active batch "5 盒" rejects consume "1 箱"
    with SessionLocal() as db:
        blank_food = Food(
            id="food-blank-unit",
            family_id=ids["family_id"],
            name="无默认单位牛奶",
            type=FoodType.PACKAGED.value,
            category="乳品",
            default_unit="",
            default_storage="冷藏",
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(blank_food)
        db.flush()
        db.add(
            InventoryItem(
                id="inv-blank-unit-1",
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD,
                food_id=blank_food.id,
                quantity=Decimal("5.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="盒",
                storage_location="冷藏",
                status=InventoryStatus.FRESH,
                purchase_date=date(2026, 12, 1),
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
        )
        db.commit()
        rv = blank_food.row_version

    bad_consume = client.post(
        f"/api/foods/{blank_food.id}/stock/consume",
        json={"expected_row_version": rv, "quantity": 1, "unit": "箱"},
    )
    assert bad_consume.status_code == 400

    # 3. PATCH rejects explicit stock_quantity=null clear & stock_unit mismatch
    null_clear_patch = client.patch(
        f"/api/foods/{blank_food.id}",
        json={
            "name": "无默认单位牛奶",
            "type": "packaged",
            "category": "乳品",
            "stock_quantity": None,
            "expected_row_version": rv,
        },
    )
    assert null_clear_patch.status_code == 400

    unit_mismatch_patch = client.patch(
        f"/api/foods/{blank_food.id}",
        json={
            "name": "无默认单位牛奶",
            "type": "packaged",
            "category": "乳品",
            "stock_unit": "箱",
            "expected_row_version": rv,
        },
    )
    assert unit_mismatch_patch.status_code == 400

    # 4. AI update draft clearing default_storage="" persists "" (not silently preserving "冷藏")
    with SessionLocal() as db:
        updated = execute_food_profile_draft(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            payload={
                "draftType": "food_profile",
                "schemaVersion": "food_profile_operation.v1",
                "action": "update",
                "targetId": blank_food.id,
                "expectedRowVersion": rv,
                "payload": {
                    "name": "无默认单位牛奶",
                    "type": "packaged",
                    "category": "乳品",
                    "default_unit": "盒",
                    "default_storage": "",
                },
            },
        )
        db.commit()
        assert updated.default_storage == ""

    # 5. Free-text shopping "2 份" linked to food (default_unit="盒", 1 箱 = 12 盒), actual "1 箱" -> stocked (done=True)
    with SessionLocal() as db:
        box_food = Food(
            id="food-box-12",
            family_id=ids["family_id"],
            name="盒装酸奶",
            type=FoodType.PACKAGED.value,
            category="乳品",
            default_unit="盒",
            default_storage="冷藏",
            unit_conversions=[{"unit": "箱", "ratio_to_default": 12}],
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        shop = ShoppingListItem(
            id="shop-ft-box",
            family_id=ids["family_id"],
            title="盒装酸奶",
            quantity=Decimal("2.0"),
            unit="份",
            done=False,
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add_all([box_food, shop])
        db.commit()

        intake = apply_inventory_intake(
            db,
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            user_role=UserRole.OWNER,
            business_date=date(2026, 12, 3),
            request=InventoryIntakeRequest(
                client_request_id="req-ft-food-case",
                intake_date=date(2026, 12, 3),
                items=[
                    InventoryIntakeItemRequest(
                        line_id="line-1",
                        action="stock_and_fulfill",
                        source_kind="shopping_item",
                        shopping_item_id=shop.id,
                        expected_shopping_item_row_version=shop.row_version,
                        target_kind="food",
                        target_id=box_food.id,
                        expected_food_row_version=box_food.row_version,
                        actual_quantity=Decimal("1"),
                        unit="箱",
                        storage_location="冷藏",
                    )
                ],
            ),
        )
        db.commit()
        assert intake.items[0].result == "stocked"
        db.refresh(shop)
        assert shop.done is True
        assert shop.unit == "盒"

        # 6. Search document orders primary_storage_location first ("冷冻" newer than earlier-expiring "冷藏")
        now_utc = datetime.now(UTC)
        db.add(
            InventoryItem(
                id="inv-search-older-cold",
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD,
                food_id=box_food.id,
                quantity=Decimal("1.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="盒",
                expiry_date=date.today() + timedelta(days=2),
                storage_location="冷藏",
                status=InventoryStatus.FRESH,
                purchase_date=date.today() - timedelta(days=2),
                created_at=now_utc - timedelta(days=2),
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
        )
        db.add(
            InventoryItem(
                id="inv-search-newer-frozen",
                family_id=ids["family_id"],
                target_type=InventoryTargetType.FOOD,
                food_id=box_food.id,
                quantity=Decimal("1.00"),
                consumed_quantity=Decimal("0.00"),
                disposed_quantity=Decimal("0.00"),
                unit="盒",
                expiry_date=date.today() + timedelta(days=30),
                storage_location="冷冻",
                status=InventoryStatus.FROZEN,
                purchase_date=date.today(),
                created_at=now_utc + timedelta(minutes=5),
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
        )
        db.commit()
        summary = load_food_stock_summary(db, family_id=ids["family_id"], food=box_food)
        doc = build_food_search_document(box_food, stock_summary=summary)
        assert doc.metadata_json["storage_location"] == "冷冻"
        assert doc.metadata_json["active_storage_locations"][0] == "冷冻"
        assert "冷藏" in doc.metadata_json["active_storage_locations"]
