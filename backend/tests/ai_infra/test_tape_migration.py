from __future__ import annotations

from datetime import UTC, datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError


def test_alembic_single_head_includes_tape_migration() -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1
    revisions = {rev.revision for rev in script.walk_revisions(base="base", head=heads[0])}
    assert "l5a6b7c8d9e0" in revisions


def test_tape_migration_roundtrip_constraints_and_defaults() -> None:
    path = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/l5a6b7c8d9e0_add_ai_run_tape_entries_and_run_state.py"
    )
    spec = spec_from_file_location("tape_migration", path)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)

    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE families (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE ai_conversations (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE ai_agent_runs (id VARCHAR(64) PRIMARY KEY)"))
            conn.execute(text("INSERT INTO families (id) VALUES ('fam-1')"))
            conn.execute(text("INSERT INTO ai_conversations (id) VALUES ('conv-1')"))
            conn.execute(text("INSERT INTO ai_agent_runs (id) VALUES ('run-1')"))

            module.op = Operations(MigrationContext.configure(conn))
            module.upgrade()

            inspector = inspect(conn)
            run_cols = {c["name"] for c in inspector.get_columns("ai_agent_runs")}
            assert {"execution_state", "next_tape_seq"}.issubset(run_cols)
            row = conn.execute(
                text("SELECT execution_state, next_tape_seq FROM ai_agent_runs WHERE id = 'run-1'")
            ).one()
            assert row[0] == "{}"
            assert row[1] == 0

            tape_cols = {c["name"] for c in inspector.get_columns("ai_run_tape_entries")}
            assert tape_cols == {
                "id",
                "family_id",
                "run_id",
                "conversation_id",
                "seq",
                "step_index",
                "entry_type",
                "role",
                "tool_call_id",
                "tool_name",
                "content_json",
                "summary_text",
                "token_estimate",
                "is_offloadable",
                "created_at",
            }
            tape_indexes = {idx["name"] for idx in inspector.get_indexes("ai_run_tape_entries")}
            assert {
                "ix_ai_run_tape_entries_family_run_step",
                "ix_ai_run_tape_entries_conversation_created",
            }.issubset(tape_indexes)

            now_iso = datetime.now(UTC).isoformat()
            # Multiple NULL tool_call_id rows are allowed in the same run
            conn.execute(
                text(
                    "INSERT INTO ai_run_tape_entries "
                    "(id, family_id, run_id, conversation_id, seq, step_index, entry_type, role, tool_call_id, content_json, created_at) "
                    "VALUES ('t1', 'fam-1', 'run-1', 'conv-1', 1, 1, 'assistant_turn', 'assistant', NULL, '{}', :ts)"
                ),
                {"ts": now_iso},
            )
            conn.execute(
                text(
                    "INSERT INTO ai_run_tape_entries "
                    "(id, family_id, run_id, conversation_id, seq, step_index, entry_type, role, tool_call_id, content_json, created_at) "
                    "VALUES ('t2', 'fam-1', 'run-1', 'conv-1', 2, 2, 'assistant_turn', 'assistant', NULL, '{}', :ts)"
                ),
                {"ts": now_iso},
            )
            # Non-null tool_call_id is unique per run
            conn.execute(
                text(
                    "INSERT INTO ai_run_tape_entries "
                    "(id, family_id, run_id, conversation_id, seq, step_index, entry_type, role, tool_call_id, content_json, created_at) "
                    "VALUES ('t3', 'fam-1', 'run-1', 'conv-1', 3, 2, 'tool_result', 'tool', 'call-1', '{}', :ts)"
                ),
                {"ts": now_iso},
            )
            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        text(
                            "INSERT INTO ai_run_tape_entries "
                            "(id, family_id, run_id, conversation_id, seq, step_index, entry_type, role, tool_call_id, content_json, created_at) "
                            "VALUES ('t4', 'fam-1', 'run-1', 'conv-1', 4, 2, 'tool_result', 'tool', 'call-1', '{}', :ts)"
                        ),
                        {"ts": now_iso},
                    )
            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        text(
                            "INSERT INTO ai_run_tape_entries "
                            "(id, family_id, run_id, conversation_id, seq, step_index, entry_type, role, tool_call_id, content_json, created_at) "
                            "VALUES ('t5', 'fam-1', 'run-1', 'conv-1', 1, 2, 'tool_result', 'tool', 'call-2', '{}', :ts)"
                        ),
                        {"ts": now_iso},
                    )

            # Downgrade & re-upgrade cleanly
            module.downgrade()
            assert "ai_run_tape_entries" not in inspect(conn).get_table_names()
            run_cols_after_down = {c["name"] for c in inspect(conn).get_columns("ai_agent_runs")}
            assert "execution_state" not in run_cols_after_down
            assert "next_tape_seq" not in run_cols_after_down

            module.upgrade()
            assert "ai_run_tape_entries" in inspect(conn).get_table_names()
            run_cols_after_reup = {c["name"] for c in inspect(conn).get_columns("ai_agent_runs")}
            assert {"execution_state", "next_tape_seq"}.issubset(run_cols_after_reup)
    finally:
        engine.dispose()


def test_tape_tool_call_id_uses_case_sensitive_binary_collation_on_mysql() -> None:
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable
    from app.models.domain import AIRunTapeEntry

    ddl = str(CreateTable(AIRunTapeEntry.__table__).compile(dialect=mysql.dialect()))
    assert "utf8mb4_bin" in ddl
    assert "DATETIME(6)" in ddl
