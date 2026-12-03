"""Add M2-05 DB constraints, composite indexes, soft-archive columns, and member columns (PR-M2-05A).

Revision ID: o8d9e0f1a2b3
Revises: p8d9e0f1a2b3
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from typing import Any

from alembic import op
import sqlalchemy as sa


revision = "o8d9e0f1a2b3"
down_revision = "p8d9e0f1a2b3"
branch_labels = None
depends_on = None

UQ_MEMBERSHIPS_FAMILY_USER = "uq_memberships_family_user"
IX_MEMBERSHIPS_FAMILY_STATUS = "ix_memberships_family_status"

OLD_IX_MEAL_LOG_FOODS_LOG_FOOD = "ix_meal_log_foods_log_food"
UQ_MEAL_LOG_FOODS_LOG_FOOD = "uq_meal_log_foods_log_food"
CK_MEAL_LOG_FOODS_SERVINGS_POSITIVE = "ck_meal_log_foods_servings_positive"
CK_MEAL_LOG_FOODS_RATING_RANGE = "ck_meal_log_foods_rating_range"

CK_SHOPPING_QUANTITY_POSITIVE = "ck_shopping_list_items_quantity_positive"
CK_SHOPPING_XOR_TARGET = "ck_shopping_list_items_xor_target"
IX_SHOPPING_XOR_TARGET = "ix_shopping_list_items_xor_target"
IX_SHOPPING_FAMILY_DONE_UPDATED = "ix_shopping_list_items_family_done_updated"

IX_FOOD_PLAN_FAMILY_DATE_STATUS = "ix_food_plan_items_family_date_status"

IX_FOODS_FAMILY_ARCHIVED_AT = "ix_foods_family_archived_at"
IX_INGREDIENTS_FAMILY_ARCHIVED_AT = "ix_ingredients_family_archived_at"
IX_RECIPES_FAMILY_ARCHIVED_AT = "ix_recipes_family_archived_at"

SOFT_ARCHIVE_TABLES: tuple[tuple[str, str], ...] = (
    ("foods", IX_FOODS_FAMILY_ARCHIVED_AT),
    ("ingredients", IX_INGREDIENTS_FAMILY_ARCHIVED_AT),
    ("recipes", IX_RECIPES_FAMILY_ARCHIVED_AT),
)

QUANTITY_QUANTUM = Decimal("0.01")
MAX_MEAL_LOG_SERVINGS = Decimal("99999999.99")
ACTIVITY_ACTION_OLD_LENGTH = 6
ACTIVITY_ACTION_NEW_LENGTH = 32


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _table_columns(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {col["name"] for col in sa.inspect(bind).get_columns(table_name)}


def _table_indexes(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {idx["name"] for idx in sa.inspect(bind).get_indexes(table_name) if idx.get("name")}


def _table_unique_names(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    inspector = sa.inspect(bind)
    names = {uc["name"] for uc in inspector.get_unique_constraints(table_name) if uc.get("name")}
    names.update(
        idx["name"]
        for idx in inspector.get_indexes(table_name)
        if idx.get("unique") and idx.get("name")
    )
    return names


def _table_check_constraints(bind: sa.Connection, table_name: str) -> set[str]:
    if not _table_exists(bind, table_name):
        return set()
    return {
        ck["name"]
        for ck in sa.inspect(bind).get_check_constraints(table_name)
        if ck.get("name")
    }


def _json_array_default(is_sqlite: bool) -> sa.TextClause:
    return sa.text("'[]'") if is_sqlite else sa.text("(JSON_ARRAY())")


def _timestamp_sort_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _is_canonical_empty_json_array(raw: Any) -> bool:
    """Return True strictly when raw represents the canonical empty JSON array []."""
    if isinstance(raw, list):
        return len(raw) == 0
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="ignore")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return False
        return isinstance(parsed, list) and len(parsed) == 0
    return False


def _column_string_length(bind: sa.Connection, table_name: str, column_name: str) -> int | None:
    if not _table_exists(bind, table_name):
        return None
    for col in sa.inspect(bind).get_columns(table_name):
        if col["name"] == column_name:
            return getattr(col.get("type"), "length", None)
    return None


def _parse_positive_decimal(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    try:
        parsed = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not parsed.is_finite() or parsed <= 0:
        return None
    return parsed


def _parse_valid_rating(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    try:
        parsed = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not parsed.is_finite():
        return None
    if Decimal("0.5") <= parsed <= Decimal("5.0"):
        return parsed
    return None


def _sanitize_memberships(bind: sa.Connection) -> None:
    if not _table_exists(bind, "memberships"):
        return
    dup_pairs = bind.execute(
        sa.text(
            "SELECT family_id, user_id FROM memberships "
            "GROUP BY family_id, user_id HAVING COUNT(*) > 1"
        )
    ).fetchall()
    for family_id, user_id in dup_pairs:
        rows = bind.execute(
            sa.text(
                "SELECT id, role, status, updated_at, created_at FROM memberships "
                "WHERE family_id = :family_id AND user_id = :user_id"
            ),
            {"family_id": family_id, "user_id": user_id},
        ).mappings().all()
        if len(rows) <= 1:
            continue
        # Rank higher priority first: active > Owner > newest updated_at > newest created_at > lowest id
        best_role_status = min(
            (
                0 if str(row["status"] or "").lower() == "active" else 1,
                0 if str(row["role"] or "").lower() == "owner" else 1,
            )
            for row in rows
        )
        top_tier = [
            row
            for row in rows
            if (
                0 if str(row["status"] or "").lower() == "active" else 1,
                0 if str(row["role"] or "").lower() == "owner" else 1,
            )
            == best_role_status
        ]
        top_tier.sort(
            key=lambda row: (
                _timestamp_sort_value(row["updated_at"]),
                _timestamp_sort_value(row["created_at"]),
            ),
            reverse=True,
        )
        best_ts = (
            _timestamp_sort_value(top_tier[0]["updated_at"]),
            _timestamp_sort_value(top_tier[0]["created_at"]),
        )
        tied_best = [
            row
            for row in top_tier
            if (
                _timestamp_sort_value(row["updated_at"]),
                _timestamp_sort_value(row["created_at"]),
            )
            == best_ts
        ]
        keeper_id = sorted(str(row["id"]) for row in tied_best)[0]
        loser_ids = [str(row["id"]) for row in rows if str(row["id"]) != keeper_id]
        for loser_id in loser_ids:
            bind.execute(
                sa.text("DELETE FROM memberships WHERE id = :id"),
                {"id": loser_id},
            )


def _preflight_meal_log_foods_merges(bind: sa.Connection) -> list[tuple[str, str, list[Any], Decimal, Decimal | None, str]]:
    """Compute all duplicate (meal_log_id, food_id) merges before mutating any row.

    Fails closed with a descriptive error if any merged servings total would exceed
    DECIMAL(10, 2) max (99999999.99) instead of failing mid-upgrade with MySQL 1264.
    """
    if not _table_exists(bind, "meal_log_foods"):
        return []
    dup_pairs = bind.execute(
        sa.text(
            "SELECT meal_log_id, food_id FROM meal_log_foods "
            "GROUP BY meal_log_id, food_id HAVING COUNT(*) > 1 "
            "ORDER BY meal_log_id ASC, food_id ASC"
        )
    ).fetchall()
    merge_plan: list[tuple[str, str, list[Any], Decimal, Decimal | None, str]] = []
    for meal_log_id, food_id in dup_pairs:
        rows = bind.execute(
            sa.text(
                "SELECT id, servings, rating, note, created_at FROM meal_log_foods "
                "WHERE meal_log_id = :meal_log_id AND food_id = :food_id"
            ),
            {"meal_log_id": meal_log_id, "food_id": food_id},
        ).mappings().all()
        if len(rows) <= 1:
            continue
        ordered = sorted(
            rows,
            key=lambda row: (_timestamp_sort_value(row["created_at"]), str(row["id"])),
        )
        total_servings = Decimal("0.00")
        ratings: list[Decimal] = []
        notes: list[str] = []
        for row in ordered:
            parsed_servings = _parse_positive_decimal(row["servings"])
            # Rows with non-numeric / NULL / <= 0 servings are sanitized to 1.00 before merge.
            total_servings += parsed_servings if parsed_servings is not None else Decimal("1.00")
            parsed_rating = _parse_valid_rating(row["rating"])
            if parsed_rating is not None:
                ratings.append(parsed_rating)
            raw_note = str(row["note"] or "").strip()
            if raw_note and raw_note not in notes:
                notes.append(raw_note)
        merged_servings = max(total_servings, Decimal("0.01")).quantize(
            QUANTITY_QUANTUM,
            rounding=ROUND_HALF_UP,
        )
        if merged_servings > MAX_MEAL_LOG_SERVINGS:
            raise RuntimeError(
                f"Cannot upgrade o8d9e0f1a2b3: duplicate meal_log_foods rows for "
                f"meal_log_id={meal_log_id!r}, food_id={food_id!r} sum to {merged_servings}, "
                f"which exceeds DECIMAL(10, 2) limit {MAX_MEAL_LOG_SERVINGS}. "
                "Resolve these rows before retrying migration."
            )
        merged_rating = max(ratings) if ratings else None
        merged_note = "；".join(notes)[:255]
        merge_plan.append(
            (str(meal_log_id), str(food_id), ordered, merged_servings, merged_rating, merged_note)
        )
    return merge_plan


def _sanitize_meal_log_foods(bind: sa.Connection, *, is_sqlite: bool) -> None:
    if not _table_exists(bind, "meal_log_foods"):
        return
    # Preflight duplicate sums before mutating any row so overflow fails closed cleanly.
    merge_plan = _preflight_meal_log_foods_merges(bind)

    if is_sqlite:
        bind.execute(
            sa.text(
                "UPDATE meal_log_foods SET servings = 1.00 "
                "WHERE servings IS NULL OR typeof(servings) NOT IN ('integer', 'real') OR servings <= 0"
            )
        )
        bind.execute(
            sa.text(
                "UPDATE meal_log_foods SET rating = NULL "
                "WHERE rating IS NOT NULL AND ("
                "typeof(rating) NOT IN ('integer', 'real') OR rating < 0.5 OR rating > 5.0"
                ")"
            )
        )
    else:
        bind.execute(
            sa.text("UPDATE meal_log_foods SET servings = 1.00 WHERE servings IS NULL OR servings <= 0")
        )
        bind.execute(
            sa.text(
                "UPDATE meal_log_foods SET rating = NULL "
                "WHERE rating IS NOT NULL AND (rating < 0.5 OR rating > 5.0)"
            )
        )

    for _meal_log_id, _food_id, ordered, merged_servings, merged_rating, merged_note in merge_plan:
        keeper = ordered[0]
        bind.execute(
            sa.text(
                "UPDATE meal_log_foods "
                "SET servings = :servings, rating = :rating, note = :note "
                "WHERE id = :id"
            ).bindparams(
                sa.bindparam("servings", type_=sa.Numeric(10, 2)),
                sa.bindparam("rating", type_=sa.Numeric(3, 1)),
            ),
            {
                "servings": merged_servings,
                "rating": merged_rating,
                "note": merged_note,
                "id": str(keeper["id"]),
            },
        )
        for duplicate in ordered[1:]:
            bind.execute(
                sa.text("DELETE FROM meal_log_foods WHERE id = :id"),
                {"id": str(duplicate["id"])},
            )


def _sanitize_shopping_list_items(bind: sa.Connection, *, is_sqlite: bool) -> None:
    if not _table_exists(bind, "shopping_list_items"):
        return
    if is_sqlite:
        bind.execute(
            sa.text(
                "UPDATE shopping_list_items SET quantity = 1.00 "
                "WHERE quantity IS NULL OR typeof(quantity) NOT IN ('integer', 'real') OR quantity <= 0"
            )
        )
    else:
        bind.execute(
            sa.text("UPDATE shopping_list_items SET quantity = 1.00 WHERE quantity IS NULL OR quantity <= 0")
        )
    bind.execute(
        sa.text(
            "UPDATE shopping_list_items SET food_id = NULL "
            "WHERE ingredient_id IS NOT NULL AND food_id IS NOT NULL"
        )
    )


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    # 1. Preflight fail-closed merge overflow BEFORE any mutation, then sanitize dirty legacy rows.
    _preflight_meal_log_foods_merges(bind)
    _sanitize_memberships(bind)
    _sanitize_meal_log_foods(bind, is_sqlite=is_sqlite)
    _sanitize_shopping_list_items(bind, is_sqlite=is_sqlite)

    # 1b. activity_logs: widen action column from VARCHAR(6) -> VARCHAR(32) so 'ARCHIVE' (7 chars) fits on MySQL 8.4.
    if _table_exists(bind, "activity_logs") and "action" in _table_columns(bind, "activity_logs"):
        current_action_len = _column_string_length(bind, "activity_logs", "action")
        if current_action_len is None or current_action_len < ACTIVITY_ACTION_NEW_LENGTH:
            if is_sqlite:
                with op.batch_alter_table("activity_logs") as batch_op:
                    batch_op.alter_column(
                        "action",
                        existing_type=sa.String(length=current_action_len or ACTIVITY_ACTION_OLD_LENGTH),
                        type_=sa.String(length=ACTIVITY_ACTION_NEW_LENGTH),
                        existing_nullable=False,
                    )
            else:
                op.alter_column(
                    "activity_logs",
                    "action",
                    existing_type=sa.String(length=current_action_len or ACTIVITY_ACTION_OLD_LENGTH),
                    type_=sa.String(length=ACTIVITY_ACTION_NEW_LENGTH),
                    existing_nullable=False,
                )

    # 2. users: must_change_password (pre-reserved for PR-M2-05B)
    if _table_exists(bind, "users"):
        user_cols = _table_columns(bind, "users")
        if "must_change_password" not in user_cols:
            op.add_column(
                "users",
                sa.Column(
                    "must_change_password",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                ),
            )

    # 3. memberships: food_avoidances, food_preferences, unique(family_id, user_id), ix(family_id, status)
    if _table_exists(bind, "memberships"):
        member_cols = _table_columns(bind, "memberships")
        member_uniques = _table_unique_names(bind, "memberships")
        member_idxs = _table_indexes(bind, "memberships")
        json_default = _json_array_default(is_sqlite)

        if is_sqlite:
            with op.batch_alter_table("memberships") as batch_op:
                if "food_avoidances" not in member_cols:
                    batch_op.add_column(
                        sa.Column(
                            "food_avoidances",
                            sa.JSON(),
                            nullable=False,
                            server_default=json_default,
                        )
                    )
                if "food_preferences" not in member_cols:
                    batch_op.add_column(
                        sa.Column(
                            "food_preferences",
                            sa.JSON(),
                            nullable=False,
                            server_default=json_default,
                        )
                    )
                if UQ_MEMBERSHIPS_FAMILY_USER not in member_uniques:
                    batch_op.create_unique_constraint(
                        UQ_MEMBERSHIPS_FAMILY_USER,
                        ["family_id", "user_id"],
                    )
            refreshed_idxs = _table_indexes(bind, "memberships")
            if IX_MEMBERSHIPS_FAMILY_STATUS not in refreshed_idxs:
                op.create_index(
                    IX_MEMBERSHIPS_FAMILY_STATUS,
                    "memberships",
                    ["family_id", "status"],
                )
        else:
            if "food_avoidances" not in member_cols:
                op.add_column(
                    "memberships",
                    sa.Column(
                        "food_avoidances",
                        sa.JSON(),
                        nullable=False,
                        server_default=json_default,
                    ),
                )
            if "food_preferences" not in member_cols:
                op.add_column(
                    "memberships",
                    sa.Column(
                        "food_preferences",
                        sa.JSON(),
                        nullable=False,
                        server_default=json_default,
                    ),
                )
            if UQ_MEMBERSHIPS_FAMILY_USER not in member_uniques:
                op.create_unique_constraint(
                    UQ_MEMBERSHIPS_FAMILY_USER,
                    "memberships",
                    ["family_id", "user_id"],
                )
            if IX_MEMBERSHIPS_FAMILY_STATUS not in member_idxs:
                op.create_index(
                    IX_MEMBERSHIPS_FAMILY_STATUS,
                    "memberships",
                    ["family_id", "status"],
                )

    # 4. meal_log_foods: upgrade non-unique index -> unique(meal_log_id, food_id) + check constraints
    if _table_exists(bind, "meal_log_foods"):
        mlf_idxs = _table_indexes(bind, "meal_log_foods")
        mlf_uniques = _table_unique_names(bind, "meal_log_foods")
        mlf_checks = _table_check_constraints(bind, "meal_log_foods")

        if is_sqlite:
            if OLD_IX_MEAL_LOG_FOODS_LOG_FOOD in mlf_idxs:
                op.drop_index(OLD_IX_MEAL_LOG_FOODS_LOG_FOOD, table_name="meal_log_foods")
            with op.batch_alter_table("meal_log_foods") as batch_op:
                if UQ_MEAL_LOG_FOODS_LOG_FOOD not in mlf_uniques:
                    batch_op.create_unique_constraint(
                        UQ_MEAL_LOG_FOODS_LOG_FOOD,
                        ["meal_log_id", "food_id"],
                    )
                if CK_MEAL_LOG_FOODS_SERVINGS_POSITIVE not in mlf_checks:
                    batch_op.create_check_constraint(
                        CK_MEAL_LOG_FOODS_SERVINGS_POSITIVE,
                        "typeof(servings) IN ('integer', 'real') AND servings > 0",
                    )
                if CK_MEAL_LOG_FOODS_RATING_RANGE not in mlf_checks:
                    batch_op.create_check_constraint(
                        CK_MEAL_LOG_FOODS_RATING_RANGE,
                        "rating IS NULL OR (typeof(rating) IN ('integer', 'real') AND rating >= 0.5 AND rating <= 5.0)",
                    )
        else:
            # Create unique constraint BEFORE dropping old non-unique index so MySQL FKs stay backed.
            if UQ_MEAL_LOG_FOODS_LOG_FOOD not in mlf_uniques:
                op.create_unique_constraint(
                    UQ_MEAL_LOG_FOODS_LOG_FOOD,
                    "meal_log_foods",
                    ["meal_log_id", "food_id"],
                )
            if OLD_IX_MEAL_LOG_FOODS_LOG_FOOD in mlf_idxs:
                op.drop_index(OLD_IX_MEAL_LOG_FOODS_LOG_FOOD, table_name="meal_log_foods")
            if CK_MEAL_LOG_FOODS_SERVINGS_POSITIVE not in mlf_checks:
                op.create_check_constraint(
                    CK_MEAL_LOG_FOODS_SERVINGS_POSITIVE,
                    "meal_log_foods",
                    "servings > 0",
                )
            if CK_MEAL_LOG_FOODS_RATING_RANGE not in mlf_checks:
                op.create_check_constraint(
                    CK_MEAL_LOG_FOODS_RATING_RANGE,
                    "meal_log_foods",
                    "rating IS NULL OR (rating >= 0.5 AND rating <= 5.0)",
                )

    # 5. shopping_list_items: check constraints + composite index (family_id, done, updated_at)
    if _table_exists(bind, "shopping_list_items"):
        shop_checks = _table_check_constraints(bind, "shopping_list_items")
        shop_idxs = _table_indexes(bind, "shopping_list_items")

        if is_sqlite:
            with op.batch_alter_table("shopping_list_items") as batch_op:
                if CK_SHOPPING_QUANTITY_POSITIVE not in shop_checks:
                    batch_op.create_check_constraint(
                        CK_SHOPPING_QUANTITY_POSITIVE,
                        "typeof(quantity) IN ('integer', 'real') AND quantity > 0",
                    )
                if CK_SHOPPING_XOR_TARGET not in shop_checks:
                    batch_op.create_check_constraint(
                        CK_SHOPPING_XOR_TARGET,
                        "NOT (ingredient_id IS NOT NULL AND food_id IS NOT NULL)",
                    )
            refreshed_shop_idxs = _table_indexes(bind, "shopping_list_items")
            if IX_SHOPPING_FAMILY_DONE_UPDATED not in refreshed_shop_idxs:
                op.create_index(
                    IX_SHOPPING_FAMILY_DONE_UPDATED,
                    "shopping_list_items",
                    ["family_id", "done", "updated_at"],
                )
        else:
            if CK_SHOPPING_QUANTITY_POSITIVE not in shop_checks:
                op.create_check_constraint(
                    CK_SHOPPING_QUANTITY_POSITIVE,
                    "shopping_list_items",
                    "quantity > 0",
                )
            # MySQL 8.4 rejects CHECK constraints on ON DELETE SET NULL FK columns (Error 3823)
            # and blocks CREATE TRIGGER for non-SUPER users with binary logging (Error 1419).
            # A functional index raising DOUBLE overflow on both-non-NULL enforces XOR natively
            # while preserving both ON DELETE SET NULL foreign keys without SUPER privileges.
            if IX_SHOPPING_XOR_TARGET not in shop_idxs:
                bind.execute(
                    sa.text(
                        f"ALTER TABLE shopping_list_items ADD INDEX {IX_SHOPPING_XOR_TARGET} "
                        "((CASE WHEN ingredient_id IS NOT NULL AND food_id IS NOT NULL "
                        "THEN EXP(1000) ELSE NULL END))"
                    )
                )
            if IX_SHOPPING_FAMILY_DONE_UPDATED not in shop_idxs:
                op.create_index(
                    IX_SHOPPING_FAMILY_DONE_UPDATED,
                    "shopping_list_items",
                    ["family_id", "done", "updated_at"],
                )

    # 6. food_plan_items: composite index (family_id, plan_date, status)
    if _table_exists(bind, "food_plan_items"):
        plan_idxs = _table_indexes(bind, "food_plan_items")
        if IX_FOOD_PLAN_FAMILY_DATE_STATUS not in plan_idxs:
            op.create_index(
                IX_FOOD_PLAN_FAMILY_DATE_STATUS,
                "food_plan_items",
                ["family_id", "plan_date", "status"],
            )

    # 7. foods / ingredients / recipes: archived_at + composite index (family_id, archived_at)
    for table_name, index_name in SOFT_ARCHIVE_TABLES:
        if not _table_exists(bind, table_name):
            continue
        cols = _table_columns(bind, table_name)
        idxs = _table_indexes(bind, table_name)
        if "archived_at" not in cols:
            op.add_column(
                table_name,
                sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
            )
        if index_name not in idxs:
            op.create_index(index_name, table_name, ["family_id", "archived_at"])


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    # Fail closed before any DDL if rows rely on M2-05 soft-archive, dietary, password reset,
    # or ActivityAction values that pre-M2-05 code cannot safely represent.
    for table_name, _ in SOFT_ARCHIVE_TABLES:
        if _table_exists(bind, table_name) and "archived_at" in _table_columns(bind, table_name):
            archived_count = bind.execute(
                sa.text(f"SELECT COUNT(*) FROM {table_name} WHERE archived_at IS NOT NULL")
            ).scalar_one()
            if int(archived_count or 0) > 0:
                raise RuntimeError(
                    f"Cannot downgrade o8d9e0f1a2b3: {table_name} has archived rows and dropping "
                    "archived_at would resurrect archived records."
                )

    if _table_exists(bind, "users") and "must_change_password" in _table_columns(bind, "users"):
        pw_predicate = "must_change_password IS NOT 0" if is_sqlite else "must_change_password <> 0"
        forced_pw_count = bind.execute(
            sa.text(f"SELECT COUNT(*) FROM users WHERE {pw_predicate}")
        ).scalar_one()
        if int(forced_pw_count or 0) > 0:
            raise RuntimeError(
                "Cannot downgrade o8d9e0f1a2b3: users has rows with must_change_password=TRUE."
            )

    if _table_exists(bind, "memberships"):
        member_cols = _table_columns(bind, "memberships")
        if "food_avoidances" in member_cols or "food_preferences" in member_cols:
            select_cols = [c for c in ("food_avoidances", "food_preferences") if c in member_cols]
            rows = bind.execute(
                sa.text(f"SELECT {', '.join(select_cols)} FROM memberships")
            ).mappings().all()
            for row in rows:
                for col in select_cols:
                    if not _is_canonical_empty_json_array(row[col]):
                        raise RuntimeError(
                            f"Cannot downgrade o8d9e0f1a2b3: memberships.{col} contains non-empty dietary data."
                        )

    if _table_exists(bind, "activity_logs") and "action" in _table_columns(bind, "activity_logs"):
        new_action_count = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM activity_logs "
                "WHERE LOWER(action) IN ('delete', 'archive') OR LENGTH(action) > 6"
            )
        ).scalar_one()
        if int(new_action_count or 0) > 0:
            raise RuntimeError(
                "Cannot downgrade o8d9e0f1a2b3: activity_logs contains delete/archive actions "
                "that pre-M2-05 code cannot deserialize."
            )

    # Reverse step 7: foods / ingredients / recipes
    for table_name, index_name in reversed(SOFT_ARCHIVE_TABLES):
        if not _table_exists(bind, table_name):
            continue
        idxs = _table_indexes(bind, table_name)
        cols = _table_columns(bind, table_name)
        if index_name in idxs:
            op.drop_index(index_name, table_name=table_name)
        if "archived_at" in cols:
            op.drop_column(table_name, "archived_at")

    # Reverse step 6: food_plan_items index
    if _table_exists(bind, "food_plan_items"):
        if IX_FOOD_PLAN_FAMILY_DATE_STATUS in _table_indexes(bind, "food_plan_items"):
            op.drop_index(IX_FOOD_PLAN_FAMILY_DATE_STATUS, table_name="food_plan_items")

    # Reverse step 5: shopping_list_items
    if _table_exists(bind, "shopping_list_items"):
        shop_idxs = _table_indexes(bind, "shopping_list_items")
        shop_checks = _table_check_constraints(bind, "shopping_list_items")
        if IX_SHOPPING_FAMILY_DONE_UPDATED in shop_idxs:
            op.drop_index(IX_SHOPPING_FAMILY_DONE_UPDATED, table_name="shopping_list_items")
        if is_sqlite:
            with op.batch_alter_table("shopping_list_items") as batch_op:
                if CK_SHOPPING_XOR_TARGET in shop_checks:
                    batch_op.drop_constraint(CK_SHOPPING_XOR_TARGET, type_="check")
                if CK_SHOPPING_QUANTITY_POSITIVE in shop_checks:
                    batch_op.drop_constraint(CK_SHOPPING_QUANTITY_POSITIVE, type_="check")
        else:
            if IX_SHOPPING_XOR_TARGET in shop_idxs:
                op.drop_index(IX_SHOPPING_XOR_TARGET, table_name="shopping_list_items")
            if CK_SHOPPING_XOR_TARGET in shop_checks:
                op.drop_constraint(CK_SHOPPING_XOR_TARGET, "shopping_list_items", type_="check")
            if CK_SHOPPING_QUANTITY_POSITIVE in shop_checks:
                op.drop_constraint(CK_SHOPPING_QUANTITY_POSITIVE, "shopping_list_items", type_="check")

    # Reverse step 4: meal_log_foods
    if _table_exists(bind, "meal_log_foods"):
        mlf_idxs = _table_indexes(bind, "meal_log_foods")
        mlf_uniques = _table_unique_names(bind, "meal_log_foods")
        mlf_checks = _table_check_constraints(bind, "meal_log_foods")
        if is_sqlite:
            with op.batch_alter_table("meal_log_foods") as batch_op:
                if CK_MEAL_LOG_FOODS_RATING_RANGE in mlf_checks:
                    batch_op.drop_constraint(CK_MEAL_LOG_FOODS_RATING_RANGE, type_="check")
                if CK_MEAL_LOG_FOODS_SERVINGS_POSITIVE in mlf_checks:
                    batch_op.drop_constraint(CK_MEAL_LOG_FOODS_SERVINGS_POSITIVE, type_="check")
                if UQ_MEAL_LOG_FOODS_LOG_FOOD in mlf_uniques:
                    batch_op.drop_constraint(UQ_MEAL_LOG_FOODS_LOG_FOOD, type_="unique")
            if OLD_IX_MEAL_LOG_FOODS_LOG_FOOD not in _table_indexes(bind, "meal_log_foods"):
                op.create_index(
                    OLD_IX_MEAL_LOG_FOODS_LOG_FOOD,
                    "meal_log_foods",
                    ["meal_log_id", "food_id"],
                )
        else:
            if CK_MEAL_LOG_FOODS_RATING_RANGE in mlf_checks:
                op.drop_constraint(CK_MEAL_LOG_FOODS_RATING_RANGE, "meal_log_foods", type_="check")
            if CK_MEAL_LOG_FOODS_SERVINGS_POSITIVE in mlf_checks:
                op.drop_constraint(CK_MEAL_LOG_FOODS_SERVINGS_POSITIVE, "meal_log_foods", type_="check")
            if OLD_IX_MEAL_LOG_FOODS_LOG_FOOD not in mlf_idxs:
                op.create_index(
                    OLD_IX_MEAL_LOG_FOODS_LOG_FOOD,
                    "meal_log_foods",
                    ["meal_log_id", "food_id"],
                )
            if UQ_MEAL_LOG_FOODS_LOG_FOOD in mlf_uniques:
                op.drop_constraint(UQ_MEAL_LOG_FOODS_LOG_FOOD, "meal_log_foods", type_="unique")

    # Reverse step 3: memberships
    if _table_exists(bind, "memberships"):
        member_idxs = _table_indexes(bind, "memberships")
        member_uniques = _table_unique_names(bind, "memberships")
        member_cols = _table_columns(bind, "memberships")
        if IX_MEMBERSHIPS_FAMILY_STATUS in member_idxs:
            op.drop_index(IX_MEMBERSHIPS_FAMILY_STATUS, table_name="memberships")
        if is_sqlite:
            with op.batch_alter_table("memberships") as batch_op:
                if UQ_MEMBERSHIPS_FAMILY_USER in member_uniques:
                    batch_op.drop_constraint(UQ_MEMBERSHIPS_FAMILY_USER, type_="unique")
                if "food_preferences" in member_cols:
                    batch_op.drop_column("food_preferences")
                if "food_avoidances" in member_cols:
                    batch_op.drop_column("food_avoidances")
        else:
            if UQ_MEMBERSHIPS_FAMILY_USER in member_uniques:
                op.drop_constraint(UQ_MEMBERSHIPS_FAMILY_USER, "memberships", type_="unique")
            if "food_preferences" in member_cols:
                op.drop_column("memberships", "food_preferences")
            if "food_avoidances" in member_cols:
                op.drop_column("memberships", "food_avoidances")

    # Reverse step 2: users
    if _table_exists(bind, "users") and "must_change_password" in _table_columns(bind, "users"):
        op.drop_column("users", "must_change_password")

    # Reverse step 1b: activity_logs.action width back to VARCHAR(6)
    if _table_exists(bind, "activity_logs") and "action" in _table_columns(bind, "activity_logs"):
        current_action_len = _column_string_length(bind, "activity_logs", "action")
        if current_action_len is None or current_action_len > ACTIVITY_ACTION_OLD_LENGTH:
            if is_sqlite:
                with op.batch_alter_table("activity_logs") as batch_op:
                    batch_op.alter_column(
                        "action",
                        existing_type=sa.String(length=current_action_len or ACTIVITY_ACTION_NEW_LENGTH),
                        type_=sa.String(length=ACTIVITY_ACTION_OLD_LENGTH),
                        existing_nullable=False,
                    )
            else:
                op.alter_column(
                    "activity_logs",
                    "action",
                    existing_type=sa.String(length=current_action_len or ACTIVITY_ACTION_NEW_LENGTH),
                    type_=sa.String(length=ACTIVITY_ACTION_OLD_LENGTH),
                    existing_nullable=False,
                )
