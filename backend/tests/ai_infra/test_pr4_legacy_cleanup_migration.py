from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType, SimpleNamespace

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "u3c4d5e6f7a8_drop_legacy_ai_recommendations_and_unused_ai_columns.py"
)


def _load_migration() -> ModuleType:
    spec = spec_from_file_location("pr4_legacy_cleanup_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_pre_pr4_sqlite_schema(conn: sa.Connection) -> None:
    conn.exec_driver_sql("PRAGMA foreign_keys = ON")
    conn.execute(
        sa.text("CREATE TABLE families (id VARCHAR(64) PRIMARY KEY, name VARCHAR(120) NOT NULL)")
    )
    conn.execute(sa.text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY)"))
    conn.execute(
        sa.text(
            """
            CREATE TABLE ai_recommendations (
                id VARCHAR(64) NOT NULL,
                family_id VARCHAR(64) NOT NULL,
                title VARCHAR(120) NOT NULL,
                detail TEXT NOT NULL,
                created_at DATETIME NOT NULL,
                PRIMARY KEY (id),
                FOREIGN KEY(family_id) REFERENCES families (id) ON DELETE CASCADE
            )
            """
        )
    )
    conn.execute(
        sa.text("CREATE INDEX ix_ai_recommendations_family_id ON ai_recommendations (family_id)")
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE ai_conversations (
                id VARCHAR(64) NOT NULL,
                family_id VARCHAR(64) NOT NULL,
                owner_user_id VARCHAR(64),
                visibility VARCHAR(7) NOT NULL,
                mode VARCHAR(14) NOT NULL,
                prompt TEXT NOT NULL,
                response TEXT NOT NULL,
                context JSON NOT NULL,
                created_at DATETIME NOT NULL,
                PRIMARY KEY (id),
                FOREIGN KEY(family_id) REFERENCES families (id) ON DELETE CASCADE,
                FOREIGN KEY(owner_user_id) REFERENCES users (id) ON DELETE SET NULL,
                CONSTRAINT aimode CHECK (mode IN ('FOOD_QA', 'INVENTORY_QA', 'RECOMMENDATION', 'RECIPE_DRAFT')),
                CONSTRAINT aiconversationvisibility CHECK (visibility IN ('PRIVATE', 'FAMILY'))
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE ai_messages (
                id VARCHAR(64) NOT NULL,
                conversation_id VARCHAR(64) NOT NULL,
                PRIMARY KEY (id),
                FOREIGN KEY(conversation_id) REFERENCES ai_conversations (id) ON DELETE CASCADE
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE ai_run_events (
                id VARCHAR(64) NOT NULL,
                timeline_event_id VARCHAR(64),
                timeline_sequence BIGINT,
                PRIMARY KEY (id)
            )
            """
        )
    )
    conn.execute(
        sa.text("CREATE INDEX ix_ai_run_events_timeline_event_id ON ai_run_events (timeline_event_id)")
    )
    conn.execute(
        sa.text("CREATE INDEX ix_ai_run_events_timeline_sequence ON ai_run_events (timeline_sequence)")
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE ai_task_drafts (
                id VARCHAR(64) NOT NULL,
                policy_evaluated_at DATETIME,
                expires_at DATETIME,
                PRIMARY KEY (id)
            )
            """
        )
    )
    conn.execute(
        sa.text(
            """
            CREATE TABLE ai_approval_requests (
                id VARCHAR(64) NOT NULL,
                expires_at DATETIME,
                PRIMARY KEY (id)
            )
            """
        )
    )


def test_pr4_migration_sqlite_round_trip_preserves_child_rows_and_fks(tmp_path: Path) -> None:
    migration = _load_migration()
    assert migration.revision == "u3c4d5e6f7a8"
    assert migration.down_revision == "t2b3c4d5e6f7"

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'pr4_migration.db'}")
    try:
        with engine.begin() as conn:
            _create_pre_pr4_sqlite_schema(conn)
            conn.execute(sa.text("INSERT INTO families VALUES ('fam-1', '测试家庭')"))
            conn.execute(sa.text("INSERT INTO users VALUES ('user-1')"))
            conn.execute(
                sa.text(
                    "INSERT INTO ai_recommendations VALUES ('rec-1', 'fam-1', '旧推荐', '详情', '2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO ai_conversations VALUES ('conv-1', 'fam-1', 'user-1', 'PRIVATE', 'FOOD_QA', '你好', '', '{}', '2026-01-01 00:00:00')"
                )
            )
            conn.execute(sa.text("INSERT INTO ai_messages VALUES ('msg-1', 'conv-1')"))
            conn.execute(sa.text("INSERT INTO ai_run_events VALUES ('evt-1', 'tl-1', 10)"))
            conn.execute(
                sa.text(
                    "INSERT INTO ai_task_drafts VALUES ('draft-1', '2026-01-01 00:00:00', '2026-01-02 00:00:00')"
                )
            )
            conn.execute(
                sa.text("INSERT INTO ai_approval_requests VALUES ('appr-1', '2026-01-02 00:00:00')")
            )

        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys = ON")
            ctx = MigrationContext.configure(conn)
            with ctx.begin_transaction():
                with Operations.context(ctx):
                    migration.upgrade()

            inspector = sa.inspect(conn)
            assert "ai_recommendations" not in inspector.get_table_names()
            assert "mode" not in {col["name"] for col in inspector.get_columns("ai_conversations")}
            assert [ck["name"] for ck in inspector.get_check_constraints("ai_conversations")] == [
                "aiconversationvisibility"
            ]
            fks = {
                tuple(fk["constrained_columns"]): fk["options"].get("ondelete")
                for fk in inspector.get_foreign_keys("ai_conversations")
            }
            assert fks[("family_id",)] == "CASCADE"
            assert fks[("owner_user_id",)] == "SET NULL"
            assert "timeline_event_id" not in {col["name"] for col in inspector.get_columns("ai_run_events")}
            assert "timeline_sequence" not in {col["name"] for col in inspector.get_columns("ai_run_events")}
            assert not inspector.get_indexes("ai_run_events")
            assert "policy_evaluated_at" not in {col["name"] for col in inspector.get_columns("ai_task_drafts")}
            assert "expires_at" not in {col["name"] for col in inspector.get_columns("ai_task_drafts")}
            assert "expires_at" not in {col["name"] for col in inspector.get_columns("ai_approval_requests")}
            assert conn.execute(sa.text("SELECT COUNT(*) FROM ai_conversations")).scalar_one() == 1
            assert conn.execute(sa.text("SELECT COUNT(*) FROM ai_messages")).scalar_one() == 1
            assert int(conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one()) == 1

            # Downgrade back to t2b3c4d5e6f7
            with ctx.begin_transaction():
                with Operations.context(ctx):
                    migration.downgrade()

            inspector = sa.inspect(conn)
            assert "ai_recommendations" in inspector.get_table_names()
            assert "mode" in {col["name"] for col in inspector.get_columns("ai_conversations")}
            assert (
                conn.execute(sa.text("SELECT mode FROM ai_conversations WHERE id = 'conv-1'")).scalar_one()
                == "RECOMMENDATION"
            )
            assert {"timeline_event_id", "timeline_sequence"}.issubset(
                {col["name"] for col in inspector.get_columns("ai_run_events")}
            )
            assert {
                "ix_ai_run_events_timeline_event_id",
                "ix_ai_run_events_timeline_sequence",
            }.issubset({idx["name"] for idx in inspector.get_indexes("ai_run_events")})
            assert {"policy_evaluated_at", "expires_at"}.issubset(
                {col["name"] for col in inspector.get_columns("ai_task_drafts")}
            )
            assert "expires_at" in {col["name"] for col in inspector.get_columns("ai_approval_requests")}

            # Re-upgrade idempotently
            with ctx.begin_transaction():
                with Operations.context(ctx):
                    migration.upgrade()
            inspector = sa.inspect(conn)
            assert "ai_recommendations" not in inspector.get_table_names()
            assert "mode" not in {col["name"] for col in inspector.get_columns("ai_conversations")}
            assert conn.execute(sa.text("SELECT COUNT(*) FROM ai_messages")).scalar_one() == 1
    finally:
        engine.dispose()


def test_pr4_migration_mysql_drops_checks_and_indexes_in_safe_order(monkeypatch) -> None:
    migration = _load_migration()
    events: list[tuple[str, str]] = []

    fake_bind = SimpleNamespace(dialect=SimpleNamespace(name="mysql"))

    class _FakeInspector:
        def get_table_names(self) -> list[str]:
            return [
                "ai_recommendations",
                "ai_run_events",
                "ai_task_drafts",
                "ai_approval_requests",
                "ai_conversations",
            ]

        def get_indexes(self, table_name: str) -> list[dict[str, str]]:
            if table_name == "ai_run_events":
                return [
                    {"name": "ix_ai_run_events_timeline_event_id"},
                    {"name": "ix_ai_run_events_timeline_sequence"},
                ]
            return []

        def get_columns(self, table_name: str) -> list[dict[str, str]]:
            mapping = {
                "ai_run_events": ["id", "timeline_event_id", "timeline_sequence"],
                "ai_task_drafts": ["id", "policy_evaluated_at", "expires_at"],
                "ai_approval_requests": ["id", "expires_at"],
                "ai_conversations": ["id", "mode"],
            }
            return [{"name": name} for name in mapping.get(table_name, [])]

        def get_check_constraints(self, table_name: str) -> list[dict[str, str]]:
            if table_name == "ai_conversations":
                return [
                    {"name": "aimode", "sqltext": "(`mode` in (_utf8mb4'FOOD_QA',_utf8mb4'RECOMMENDATION'))"},
                    {"name": "aiconversationvisibility", "sqltext": "(`visibility` in ('PRIVATE','FAMILY'))"},
                ]
            return []

    monkeypatch.setattr(migration.op, "get_bind", lambda: fake_bind)
    monkeypatch.setattr(migration.sa, "inspect", lambda _bind: _FakeInspector())
    monkeypatch.setattr(
        migration.op,
        "drop_table",
        lambda table_name: events.append(("drop_table", table_name)),
    )
    monkeypatch.setattr(
        migration.op,
        "drop_index",
        lambda name, table_name=None: events.append(("drop_index", f"{table_name}.{name}")),
    )
    monkeypatch.setattr(
        migration.op,
        "drop_column",
        lambda table_name, col_name: events.append(("drop_column", f"{table_name}.{col_name}")),
    )
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda stmt: events.append(("execute", str(stmt))),
    )

    migration.upgrade()

    assert ("drop_table", "ai_recommendations") in events
    assert not any(
        kind == "drop_index" and "ai_recommendations" in detail for kind, detail in events
    )
    assert events.index(("drop_index", "ai_run_events.ix_ai_run_events_timeline_event_id")) < events.index(
        ("drop_column", "ai_run_events.timeline_event_id")
    )
    assert events.index(("drop_index", "ai_run_events.ix_ai_run_events_timeline_sequence")) < events.index(
        ("drop_column", "ai_run_events.timeline_sequence")
    )
    assert events.index(("execute", "ALTER TABLE ai_conversations DROP CHECK `aimode`")) < events.index(
        ("drop_column", "ai_conversations.mode")
    )
    assert not any("aiconversationvisibility" in detail for _, detail in events)
