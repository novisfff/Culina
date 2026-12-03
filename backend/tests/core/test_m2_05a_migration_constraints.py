from __future__ import annotations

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
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.pool import NullPool, StaticPool


BACKEND_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = (
    BACKEND_ROOT
    / "alembic"
    / "versions"
    / "o8d9e0f1a2b3_add_m2_05_constraints_soft_archive_and_member_columns.py"
)


def _load_migration_module():
    spec = spec_from_file_location("m2_05a_constraints_soft_archive_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_m6b7_sqlite_tables(conn: sa.Connection) -> None:
    """Create minimal m6b7c8d9e0f1-shaped tables (pre-PR-M2-05A) for SQLite upgrade/downgrade verification."""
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
                username VARCHAR(64) NOT NULL,
                display_name VARCHAR(120) NOT NULL DEFAULT ''
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE memberships (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                user_id VARCHAR(64) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                role VARCHAR(32) NOT NULL DEFAULT 'MEMBER',
                status VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE ingredients (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                name VARCHAR(120) NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE recipes (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                title VARCHAR(160) NOT NULL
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
                name VARCHAR(120) NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE meal_logs (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                date DATE NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE meal_log_foods (
                id VARCHAR(64) PRIMARY KEY,
                meal_log_id VARCHAR(64) NOT NULL REFERENCES meal_logs(id) ON DELETE CASCADE,
                food_id VARCHAR(64) NOT NULL REFERENCES foods(id) ON DELETE CASCADE,
                servings NUMERIC(8, 2) NOT NULL DEFAULT 1.00,
                rating NUMERIC(3, 1) NULL,
                note VARCHAR(255) NOT NULL DEFAULT '',
                created_at DATETIME NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "CREATE INDEX ix_meal_log_foods_log_food ON meal_log_foods (meal_log_id, food_id)"
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE shopping_list_items (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                ingredient_id VARCHAR(64) NULL REFERENCES ingredients(id) ON DELETE SET NULL,
                food_id VARCHAR(64) NULL REFERENCES foods(id) ON DELETE SET NULL,
                title VARCHAR(120) NOT NULL,
                quantity NUMERIC(10, 2) NOT NULL,
                unit VARCHAR(32) NOT NULL DEFAULT '份',
                done BOOLEAN NOT NULL DEFAULT 0,
                updated_at DATETIME NOT NULL
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE food_plan_items (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                food_id VARCHAR(64) NOT NULL REFERENCES foods(id) ON DELETE CASCADE,
                plan_date DATE NOT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'PLANNED'
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE activity_logs (
                id VARCHAR(64) PRIMARY KEY,
                family_id VARCHAR(64) NOT NULL REFERENCES families(id) ON DELETE CASCADE,
                action VARCHAR(32) NOT NULL
            )
            """
        )
    )


def _seed_dirty_pre_m2_05a_rows(conn: sa.Connection, *, mysql_mode: bool = False) -> None:
    """Seed duplicate/invalid historical rows shared by SQLite and MySQL migration tests."""
    now_early = datetime(2026, 7, 1, 8, 0, tzinfo=UTC)
    now_late = datetime(2026, 7, 2, 12, 0, tzinfo=UTC)
    if mysql_mode:
        conn.execute(
            sa.text(
                """
                INSERT INTO families (
                    id, name, motto, location, food_preferences, food_avoidances, created_at, updated_at
                ) VALUES ('fam-m205a', '约束测试家庭', '', '', JSON_ARRAY(), JSON_ARRAY(), :t1, :t1)
                """
            ),
            {"t1": now_early},
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO users (
                    id, username, display_name, avatar_seed, is_active, created_at, updated_at
                ) VALUES
                    ('user-dup-1', 'dup_u1', '成员一', '', 1, :t1, :t1),
                    ('user-dup-2', 'dup_u2', '成员二', '', 1, :t1, :t1)
                """
            ),
            {"t1": now_early},
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO memberships (id, family_id, user_id, role, status, created_at, updated_at) VALUES
                    ('mem-invited-owner', 'fam-m205a', 'user-dup-1', 'OWNER', 'INVITED', :t2, :t2),
                    ('mem-active-member', 'fam-m205a', 'user-dup-1', 'MEMBER', 'ACTIVE', :t1, :t1),
                    ('mem-active-member2', 'fam-m205a', 'user-dup-2', 'MEMBER', 'ACTIVE', :t2, :t2),
                    ('mem-active-owner2', 'fam-m205a', 'user-dup-2', 'OWNER', 'ACTIVE', :t1, :t1)
                """
            ),
            {"t1": now_early, "t2": now_late},
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO ingredients (
                    id, family_id, name, category, default_unit, unit_conversions,
                    quantity_tracking_mode, default_storage, default_expiry_mode,
                    notes, row_version, created_at, updated_at
                ) VALUES (
                    'ing-m205a', 'fam-m205a', '土豆', '蔬菜', '个', JSON_ARRAY(),
                    'TRACK_QUANTITY', '常温', 'NONE', '', 1, :t1, :t1
                )
                """
            ),
            {"t1": now_early},
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO foods (
                    id, family_id, name, type, category, default_unit, default_storage, unit_conversions,
                    flavor_tags, scene_tags, suitable_meal_types,
                    source_name, purchase_source, scene, notes, routine_note,
                    favorite, row_version, created_at, updated_at
                ) VALUES (
                    'food-m205a', 'fam-m205a', '酸辣土豆丝', 'takeout', '热菜', '份', '常温', JSON_ARRAY(),
                    JSON_ARRAY(), JSON_ARRAY(), JSON_ARRAY(),
                    '', '', '', '', '',
                    0, 1, :t1, :t1
                )
                """
            ),
            {"t1": now_early},
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO recipes (
                    id, family_id, title, servings, prep_minutes, difficulty,
                    tips, scene_tags, row_version, created_at, updated_at
                ) VALUES (
                    'rec-m205a', 'fam-m205a', '清炒土豆丝', 2, 10, '简单',
                    '', JSON_ARRAY(), 1, :t1, :t1
                )
                """
            ),
            {"t1": now_early},
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO meal_logs (
                    id, family_id, date, meal_type, participant_user_ids, mood, notes,
                    row_version, created_at, updated_at
                ) VALUES (
                    'meal-m205a', 'fam-m205a', :d, 'DINNER', JSON_ARRAY(), '', '',
                    1, :t1, :t1
                )
                """
            ),
            {"d": date(2026, 7, 2), "t1": now_early},
        )
    else:
        conn.execute(sa.text("INSERT INTO families (id, name) VALUES ('fam-m205a', '约束测试家庭')"))
        conn.execute(
            sa.text(
                "INSERT INTO users (id, username, display_name) VALUES "
                "('user-dup-1', 'dup_u1', '成员一'), ('user-dup-2', 'dup_u2', '成员二')"
            )
        )
        conn.execute(
            sa.text(
                """
                INSERT INTO memberships (id, family_id, user_id, role, status, created_at, updated_at) VALUES
                    ('mem-invited-owner', 'fam-m205a', 'user-dup-1', 'OWNER', 'INVITED', :t2, :t2),
                    ('mem-active-member', 'fam-m205a', 'user-dup-1', 'MEMBER', 'ACTIVE', :t1, :t1),
                    ('mem-active-member2', 'fam-m205a', 'user-dup-2', 'MEMBER', 'ACTIVE', :t2, :t2),
                    ('mem-active-owner2', 'fam-m205a', 'user-dup-2', 'OWNER', 'ACTIVE', :t1, :t1)
                """
            ),
            {"t1": now_early, "t2": now_late},
        )
        conn.execute(
            sa.text("INSERT INTO ingredients (id, family_id, name) VALUES ('ing-m205a', 'fam-m205a', '土豆')")
        )
        conn.execute(
            sa.text("INSERT INTO foods (id, family_id, name) VALUES ('food-m205a', 'fam-m205a', '酸辣土豆丝')")
        )
        conn.execute(
            sa.text("INSERT INTO recipes (id, family_id, title) VALUES ('rec-m205a', 'fam-m205a', '清炒土豆丝')")
        )
        conn.execute(
            sa.text("INSERT INTO meal_logs (id, family_id, date) VALUES ('meal-m205a', 'fam-m205a', :d)"),
            {"d": date(2026, 7, 2)},
        )

    # Duplicate meal_log_foods with invalid rating (9.0) & zero servings (0.00)
    conn.execute(
        sa.text(
            """
            INSERT INTO meal_log_foods (id, meal_log_id, food_id, servings, rating, note, created_at) VALUES
                ('mlf-1', 'meal-m205a', 'food-m205a', 0.00, 9.0, '微辣', :t1),
                ('mlf-2', 'meal-m205a', 'food-m205a', 1.50, 4.5, '多醋', :t2)
            """
        ),
        {"t1": now_early, "t2": now_late},
    )

    # Invalid shopping_list_items: both targets set & non-positive quantity
    if mysql_mode:
        conn.execute(
            sa.text(
                """
                INSERT INTO shopping_list_items (
                    id, family_id, ingredient_id, food_id, title, quantity, unit,
                    quantity_mode, reason, done, row_version, created_at, updated_at
                ) VALUES (
                    'shop-dirty', 'fam-m205a', 'ing-m205a', 'food-m205a', '脏数据项', 0.00, '个',
                    'TRACK_QUANTITY', '', 0, 1, :t1, :t1
                )
                """
            ),
            {"t1": now_early},
        )
    else:
        conn.execute(
            sa.text(
                """
                INSERT INTO shopping_list_items (
                    id, family_id, ingredient_id, food_id, title, quantity, unit, done, updated_at
                ) VALUES (
                    'shop-dirty', 'fam-m205a', 'ing-m205a', 'food-m205a', '脏数据项', 0.00, '个', 0, :t1
                )
                """
            ),
            {"t1": now_early},
        )


def test_sqlite_m2_05a_upgrade_sanitizes_enforces_constraints_and_fails_closed_downgrade() -> None:
    migration = _load_migration_module()
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    with engine.begin() as conn:
        _create_m6b7_sqlite_tables(conn)
        _seed_dirty_pre_m2_05a_rows(conn, mysql_mode=False)

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()

        # Verify pre-DDL deduplication and sanitization results
        kept_memberships = {
            row["user_id"]: row["id"]
            for row in conn.execute(
                sa.text("SELECT id, user_id, role, status, food_avoidances, food_preferences FROM memberships")
            ).mappings().all()
        }
        # ACTIVE member must beat REMOVED owner; ACTIVE owner must beat ACTIVE member
        assert kept_memberships == {
            "user-dup-1": "mem-active-member",
            "user-dup-2": "mem-active-owner2",
        }

        mlf_rows = conn.execute(
            sa.text("SELECT id, servings, rating, note FROM meal_log_foods")
        ).mappings().all()
        assert len(mlf_rows) == 1
        assert mlf_rows[0]["id"] == "mlf-1"
        # mlf-1 had 0 -> sanitized to 1.00, plus mlf-2 1.50 = 2.50
        assert Decimal(str(mlf_rows[0]["servings"])) == Decimal("2.50")
        assert Decimal(str(mlf_rows[0]["rating"])) == Decimal("4.5")
        assert mlf_rows[0]["note"] == "微辣；多醋"

        shop_row = conn.execute(
            sa.text("SELECT ingredient_id, food_id, quantity FROM shopping_list_items WHERE id = 'shop-dirty'")
        ).mappings().one()
        assert shop_row["ingredient_id"] == "ing-m205a"
        assert shop_row["food_id"] is None
        assert Decimal(str(shop_row["quantity"])) == Decimal("1.00")

        # Verify new columns and indexes
        insp = sa.inspect(conn)
        assert "must_change_password" in {c["name"] for c in insp.get_columns("users")}
        assert {"food_avoidances", "food_preferences"} <= {c["name"] for c in insp.get_columns("memberships")}
        for table_name in ("foods", "ingredients", "recipes"):
            assert "archived_at" in {c["name"] for c in insp.get_columns(table_name)}
            assert f"ix_{table_name}_family_archived_at" in {
                idx["name"] for idx in insp.get_indexes(table_name)
            }
        assert "ix_memberships_family_status" in {idx["name"] for idx in insp.get_indexes("memberships")}
        assert "ix_shopping_list_items_family_done_updated" in {
            idx["name"] for idx in insp.get_indexes("shopping_list_items")
        }
        assert "ix_food_plan_items_family_date_status" in {
            idx["name"] for idx in insp.get_indexes("food_plan_items")
        }

    # Verify DB-level constraint enforcement
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO memberships (id, family_id, user_id, role, status, created_at, updated_at)
                        VALUES ('mem-dup-fail', 'fam-m205a', 'user-dup-1', 'MEMBER', 'ACTIVE', '2026-07-03', '2026-07-03')
                        """
                    )
                )

        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO meal_log_foods (id, meal_log_id, food_id, servings, rating, note, created_at)
                        VALUES ('mlf-dup-fail', 'meal-m205a', 'food-m205a', 1.00, 4.0, '', '2026-07-03')
                        """
                    )
                )

        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text("UPDATE meal_log_foods SET servings = 0 WHERE id = 'mlf-1'")
                )

        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text("UPDATE meal_log_foods SET rating = 5.5 WHERE id = 'mlf-1'")
                )

        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text("UPDATE shopping_list_items SET quantity = 0 WHERE id = 'shop-dirty'")
                )

        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text("UPDATE meal_log_foods SET servings = 'not-a-number' WHERE id = 'mlf-1'")
                )

        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text("UPDATE shopping_list_items SET quantity = 'not-a-number' WHERE id = 'shop-dirty'")
                )

        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    sa.text(
                        "UPDATE shopping_list_items SET ingredient_id = 'ing-m205a', food_id = 'food-m205a' "
                        "WHERE id = 'shop-dirty'"
                    )
                )

    # Verify fail-closed downgrade guards
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            conn.execute(sa.text("UPDATE foods SET archived_at = '2026-07-03 10:00:00' WHERE id = 'food-m205a'"))
            with pytest.raises(RuntimeError, match="foods has archived rows"):
                migration.downgrade()
            conn.execute(sa.text("UPDATE foods SET archived_at = NULL WHERE id = 'food-m205a'"))

            conn.execute(sa.text("UPDATE users SET must_change_password = 1 WHERE id = 'user-dup-1'"))
            with pytest.raises(RuntimeError, match="must_change_password=TRUE"):
                migration.downgrade()
            conn.execute(sa.text("UPDATE users SET must_change_password = 2 WHERE id = 'user-dup-1'"))
            with pytest.raises(RuntimeError, match="must_change_password=TRUE"):
                migration.downgrade()
            conn.execute(sa.text("UPDATE users SET must_change_password = 0 WHERE id = 'user-dup-1'"))

            conn.execute(
                sa.text("UPDATE memberships SET food_avoidances = '[\"香菜\"]' WHERE id = 'mem-active-member'")
            )
            with pytest.raises(RuntimeError, match="memberships.food_avoidances"):
                migration.downgrade()
            conn.execute(
                sa.text(
                    "UPDATE memberships SET food_avoidances = '{\"allergens\":[\"peanuts\"]}' "
                    "WHERE id = 'mem-active-member'"
                )
            )
            with pytest.raises(RuntimeError, match="memberships.food_avoidances"):
                migration.downgrade()
            conn.execute(
                sa.text("UPDATE memberships SET food_avoidances = '[]' WHERE id = 'mem-active-member'")
            )

            conn.execute(
                sa.text("INSERT INTO activity_logs (id, family_id, action) VALUES ('act-del', 'fam-m205a', 'delete')")
            )
            with pytest.raises(RuntimeError, match="activity_logs contains delete/archive"):
                migration.downgrade()
            conn.execute(sa.text("DELETE FROM activity_logs WHERE id = 'act-del'"))

            # Clean downgrade succeeds and restores pre-M2-05A schema
            migration.downgrade()

        insp = sa.inspect(conn)
        assert "must_change_password" not in {c["name"] for c in insp.get_columns("users")}
        assert "food_avoidances" not in {c["name"] for c in insp.get_columns("memberships")}
        for table_name in ("foods", "ingredients", "recipes"):
            assert "archived_at" not in {c["name"] for c in insp.get_columns(table_name)}
        assert "ix_meal_log_foods_log_food" in {idx["name"] for idx in insp.get_indexes("meal_log_foods")}


def test_sqlite_m2_05a_sanitizes_nonnumeric_text_and_preflights_servings_overflow() -> None:
    migration = _load_migration_module()

    # Part A: non-numeric text in SQLite servings & shopping quantity is sanitized cleanly
    engine_text = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    with engine_text.begin() as conn:
        _create_m6b7_sqlite_tables(conn)
        now = datetime(2026, 7, 1, 8, 0, tzinfo=UTC)
        conn.execute(sa.text("INSERT INTO families (id, name) VALUES ('fam-txt', '家庭')"))
        conn.execute(sa.text("INSERT INTO foods (id, family_id, name) VALUES ('food-txt', 'fam-txt', '菜')"))
        conn.execute(sa.text("INSERT INTO meal_logs (id, family_id, date) VALUES ('meal-txt', 'fam-txt', :d)"), {"d": date(2026, 7, 1)})
        conn.execute(
            sa.text(
                "INSERT INTO meal_log_foods (id, meal_log_id, food_id, servings, rating, note, created_at) VALUES "
                "('mlf-t1', 'meal-txt', 'food-txt', 'not-a-number', 'bad-rating', '', :t), "
                "('mlf-t2', 'meal-txt', 'food-txt', 1.50, 4.0, '', :t)"
            ),
            {"t": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO shopping_list_items (id, family_id, ingredient_id, food_id, title, quantity, unit, done, updated_at) "
                "VALUES ('shop-txt', 'fam-txt', NULL, NULL, '纸巾', 'not-a-number', '包', 0, :t)"
            ),
            {"t": now},
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()
        mlf_row = conn.execute(sa.text("SELECT servings, rating FROM meal_log_foods WHERE id = 'mlf-t1'")).mappings().one()
        assert Decimal(str(mlf_row["servings"])) == Decimal("2.50")
        assert Decimal(str(mlf_row["rating"])) == Decimal("4.0")
        shop_qty = conn.execute(sa.text("SELECT quantity FROM shopping_list_items WHERE id = 'shop-txt'")).scalar_one()
        assert Decimal(str(shop_qty)) == Decimal("1.00")

    # Part B: duplicate meal_log_foods whose merged servings exceed DECIMAL(10,2) fail closed before any mutation
    engine_overflow = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    with engine_overflow.begin() as conn:
        _create_m6b7_sqlite_tables(conn)
        now = datetime(2026, 7, 1, 8, 0, tzinfo=UTC)
        conn.execute(sa.text("INSERT INTO families (id, name) VALUES ('fam-ovf', '家庭')"))
        conn.execute(sa.text("INSERT INTO foods (id, family_id, name) VALUES ('food-ovf', 'fam-ovf', '菜')"))
        conn.execute(sa.text("INSERT INTO meal_logs (id, family_id, date) VALUES ('meal-ovf', 'fam-ovf', :d)"), {"d": date(2026, 7, 1)})
        conn.execute(
            sa.text(
                "INSERT INTO meal_log_foods (id, meal_log_id, food_id, servings, rating, note, created_at) VALUES "
                "('mlf-o1', 'meal-ovf', 'food-ovf', 60000000.00, NULL, '', :t), "
                "('mlf-o2', 'meal-ovf', 'food-ovf', 60000000.00, NULL, '', :t)"
            ),
            {"t": now},
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            with pytest.raises(RuntimeError, match="meal-ovf.*food-ovf.*DECIMAL"):
                migration.upgrade()
        count = conn.execute(sa.text("SELECT COUNT(*) FROM meal_log_foods")).scalar_one()
        assert count == 2


@pytest.mark.mysql
def test_mysql_alembic_m2_05a_upgrade_dedup_constraints_and_downgrade() -> None:
    """Exercise full Alembic m6b7 -> dirty seed -> n7c8 upgrade -> constraint checks -> fail-closed & clean downgrade on MySQL 8.4."""
    url = (os.environ.get("CULINA_TEST_MYSQL_URL") or "").strip()
    if not url:
        pytest.skip("CULINA_TEST_MYSQL_URL is not set")
    database = (urlparse(url).path or "").lstrip("/")
    if not database.endswith("_test"):
        pytest.fail("CULINA_TEST_MYSQL_URL database name must end with _test")

    alembic_cfg = Config()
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
            command.upgrade(alembic_cfg, "n7c8d9e0f1a2")

            with engine.begin() as conn:
                _seed_dirty_pre_m2_05a_rows(conn, mysql_mode=True)

            command.upgrade(alembic_cfg, "o8d9e0f1a2b3")

            with engine.begin() as conn:
                kept = {
                    row["user_id"]: row["id"]
                    for row in conn.execute(
                        sa.text("SELECT id, user_id FROM memberships WHERE family_id = 'fam-m205a'")
                    ).mappings().all()
                }
                assert kept == {
                    "user-dup-1": "mem-active-member",
                    "user-dup-2": "mem-active-owner2",
                }
                mlf = conn.execute(
                    sa.text("SELECT id, servings, rating, note FROM meal_log_foods WHERE meal_log_id = 'meal-m205a'")
                ).mappings().all()
                assert len(mlf) == 1
                assert Decimal(str(mlf[0]["servings"])) == Decimal("2.50")
                assert Decimal(str(mlf[0]["rating"])) == Decimal("4.5")

                shop = conn.execute(
                    sa.text("SELECT ingredient_id, food_id, quantity FROM shopping_list_items WHERE id = 'shop-dirty'")
                ).mappings().one()
                assert shop["ingredient_id"] == "ing-m205a"
                assert shop["food_id"] is None
                assert Decimal(str(shop["quantity"])) == Decimal("1.00")

                # Enforce MySQL 8.4 CHECK, functional XOR index & UNIQUE constraints
                with pytest.raises((IntegrityError, OperationalError)):
                    with conn.begin_nested():
                        conn.execute(
                            sa.text(
                                "UPDATE shopping_list_items SET food_id = 'food-m205a' WHERE id = 'shop-dirty'"
                            )
                        )
                with pytest.raises((IntegrityError, OperationalError)):
                    with conn.begin_nested():
                        conn.execute(
                            sa.text("UPDATE meal_log_foods SET servings = 0 WHERE id = 'mlf-1'")
                        )
                with pytest.raises((IntegrityError, OperationalError)):
                    with conn.begin_nested():
                        conn.execute(
                            sa.text("UPDATE meal_log_foods SET rating = 0.0 WHERE id = 'mlf-1'")
                        )

                # Verify activity_logs.action accepts 7-char 'ARCHIVE' and 6-char 'DELETE' on MySQL 8.4
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO activity_logs (
                            id, family_id, actor_id, action, entity_type, entity_id, summary, created_at
                        ) VALUES
                            ('act-arch-1', 'fam-m205a', 'user-dup-1', 'ARCHIVE', 'Food', 'food-m205a', '归档食物', NOW()),
                            ('act-del-1', 'fam-m205a', 'user-dup-1', 'DELETE', 'Food', 'food-m205a', '删除食物', NOW())
                        """
                    )
                )
                # Verify ON DELETE SET NULL on shopping_list_items still works with XOR functional index
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO ingredients (
                            id, family_id, name, category, default_unit, unit_conversions,
                            quantity_tracking_mode, default_storage, default_expiry_mode,
                            notes, row_version, created_at, updated_at
                        ) VALUES (
                            'ing-setnull', 'fam-m205a', '临时葱', '蔬菜', '根', JSON_ARRAY(),
                            'TRACK_QUANTITY', '常温', 'NONE', '', 1, NOW(), NOW()
                        )
                        """
                    )
                )
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO shopping_list_items (
                            id, family_id, ingredient_id, food_id, title, quantity, unit,
                            quantity_mode, reason, done, row_version, created_at, updated_at
                        ) VALUES (
                            'shop-setnull', 'fam-m205a', 'ing-setnull', NULL, '临时葱', 2.00, '根',
                            'TRACK_QUANTITY', '', 0, 1, NOW(), NOW()
                        )
                        """
                    )
                )
                conn.execute(sa.text("DELETE FROM ingredients WHERE id = 'ing-setnull'"))
                null_check = conn.execute(
                    sa.text("SELECT ingredient_id FROM shopping_list_items WHERE id = 'shop-setnull'")
                ).scalar_one()
                assert null_check is None

                # Fail-closed downgrade check with ARCHIVE/DELETE activity logs
            with pytest.raises(RuntimeError, match="activity_logs contains delete/archive"):
                command.downgrade(alembic_cfg, "n7c8d9e0f1a2")

            with engine.begin() as conn:
                conn.execute(sa.text("DELETE FROM activity_logs WHERE id IN ('act-arch-1', 'act-del-1')"))
                # Fail-closed downgrade check with archived row
                conn.execute(
                    sa.text("UPDATE foods SET archived_at = NOW() WHERE id = 'food-m205a'")
                )

            with pytest.raises(RuntimeError, match="foods has archived rows"):
                command.downgrade(alembic_cfg, "n7c8d9e0f1a2")

            with engine.begin() as conn:
                conn.execute(sa.text("UPDATE foods SET archived_at = NULL WHERE id = 'food-m205a'"))

            # Clean downgrade & re-upgrade to head
            command.downgrade(alembic_cfg, "n7c8d9e0f1a2")
            command.upgrade(alembic_cfg, "head")
    finally:
        _drop_all_tables()
        engine.dispose()
