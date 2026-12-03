"""drop ai graph checkpoints and writes tables after LangGraph removal

Revision ID: m6b7c8d9e0f1
Revises: l5a6b7c8d9e0
Create Date: 2026-12-03 09:40:00.000000
"""

from __future__ import annotations

from datetime import datetime, timezone
import json

from alembic import op
import sqlalchemy as sa


revision = "m6b7c8d9e0f1"
down_revision = "l5a6b7c8d9e0"
branch_labels = None
depends_on = None

_UPGRADE_CANCEL_REASON = "引擎已升级，请重新发起"


def _parse_json_dict(raw: object) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, (str, bytes, bytearray)):
        try:
            parsed = json.loads(raw)
        except Exception:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def _parse_json_list(raw: object) -> list:
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, (str, bytes, bytearray)):
        try:
            parsed = json.loads(raw)
        except Exception:
            return []
        return list(parsed) if isinstance(parsed, list) else []
    return []


def _has_native_workflow_state(raw_state: object) -> bool:
    parsed = _parse_json_dict(raw_state)
    return isinstance(parsed.get("workflowState"), dict)


def _ensure_index(inspector: sa.Inspector, table_name: str, index_name: str, columns: list[str]) -> None:
    existing = {idx.get("name") for idx in inspector.get_indexes(table_name)}
    if index_name not in existing:
        op.create_index(index_name, table_name, columns, unique=False)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    now = datetime.now(timezone.utc)

    legacy_ids: list[str] = []
    affected_conversation_ids: set[str] = set()

    if "ai_agent_runs" in tables:
        run_cols = {column["name"] for column in inspector.get_columns("ai_agent_runs")}
        if "execution_state" in run_cols and "status" in run_cols:
            has_conv_id = "conversation_id" in run_cols
            has_ctx_summary = "context_summary" in run_cols
            select_cols = ["id", "execution_state"]
            if has_conv_id:
                select_cols.append("conversation_id")
            if has_ctx_summary:
                select_cols.append("context_summary")
            rows = bind.execute(
                sa.text(
                    f"SELECT {', '.join(select_cols)} FROM ai_agent_runs "
                    "WHERE status IN ('waiting_approval', 'waiting_input')"
                )
            ).fetchall()
            legacy_ctx_updates: list[tuple[str, dict]] = []
            for row in rows:
                if _has_native_workflow_state(row[1]):
                    continue
                run_id = str(row[0])
                legacy_ids.append(run_id)
                idx = 2
                if has_conv_id:
                    if row[idx]:
                        affected_conversation_ids.add(str(row[idx]))
                    idx += 1
                if has_ctx_summary:
                    ctx_summary = _parse_json_dict(row[idx])
                    if "pendingHumanInput" in ctx_summary:
                        ctx_summary.pop("pendingHumanInput", None)
                        legacy_ctx_updates.append((run_id, ctx_summary))

            if legacy_ids:
                runs_table = sa.table(
                    "ai_agent_runs",
                    sa.column("id", sa.String),
                    sa.column("status", sa.String),
                    sa.column("error", sa.Text),
                    sa.column("context_summary", sa.JSON),
                    sa.column("updated_at", sa.DateTime(timezone=True)),
                )
                values: dict[str, object] = {
                    "status": "failed",
                    "error": _UPGRADE_CANCEL_REASON,
                }
                if "updated_at" in run_cols:
                    values["updated_at"] = now
                bind.execute(
                    sa.update(runs_table)
                    .where(runs_table.c.id.in_(legacy_ids))
                    .values(**values)
                )
                for run_id, ctx_summary in legacy_ctx_updates:
                    bind.execute(
                        sa.update(runs_table)
                        .where(runs_table.c.id == run_id)
                        .values(context_summary=ctx_summary)
                    )

    if legacy_ids and "ai_approval_requests" in tables:
        approval_cols = {c["name"] for c in inspector.get_columns("ai_approval_requests")}
        if {"id", "run_id", "status"}.issubset(approval_cols):
            has_draft_id = "draft_id" in approval_cols
            draft_ids: list[str] = []
            if has_draft_id:
                draft_rows = bind.execute(
                    sa.select(sa.column("draft_id"))
                    .select_from(sa.table("ai_approval_requests"))
                    .where(
                        sa.column("run_id").in_(legacy_ids),
                        sa.column("status") == "pending",
                    )
                ).fetchall()
                draft_ids = [str(r[0]) for r in draft_rows if r[0]]
            approvals_table = sa.table(
                "ai_approval_requests",
                sa.column("run_id", sa.String),
                sa.column("status", sa.String),
                sa.column("comment", sa.Text),
                sa.column("resolved_at", sa.DateTime(timezone=True)),
                sa.column("updated_at", sa.DateTime(timezone=True)),
            )
            approval_vals: dict[str, object] = {"status": "cancelled"}
            if "comment" in approval_cols:
                approval_vals["comment"] = _UPGRADE_CANCEL_REASON
            if "resolved_at" in approval_cols:
                approval_vals["resolved_at"] = now
            if "updated_at" in approval_cols:
                approval_vals["updated_at"] = now
            bind.execute(
                sa.update(approvals_table)
                .where(
                    approvals_table.c.run_id.in_(legacy_ids),
                    approvals_table.c.status == "pending",
                )
                .values(**approval_vals)
            )
            if draft_ids and "ai_task_drafts" in tables:
                draft_cols = {c["name"] for c in inspector.get_columns("ai_task_drafts")}
                if {"id", "status"}.issubset(draft_cols):
                    drafts_table = sa.table(
                        "ai_task_drafts",
                        sa.column("id", sa.String),
                        sa.column("status", sa.String),
                        sa.column("updated_at", sa.DateTime(timezone=True)),
                    )
                    draft_vals: dict[str, object] = {"status": "cancelled"}
                    if "updated_at" in draft_cols:
                        draft_vals["updated_at"] = now
                    bind.execute(
                        sa.update(drafts_table)
                        .where(
                            drafts_table.c.id.in_(draft_ids),
                            drafts_table.c.status.in_(
                                ["draft", "pending_confirmation", "pending", "pending_retry"]
                            ),
                        )
                        .values(**draft_vals)
                    )

    if legacy_ids and "ai_messages" in tables:
        msg_cols = {c["name"] for c in inspector.get_columns("ai_messages")}
        if {"id", "run_id", "status"}.issubset(msg_cols):
            has_parts = "parts" in msg_cols
            msg_table = sa.table(
                "ai_messages",
                sa.column("id", sa.String),
                sa.column("run_id", sa.String),
                sa.column("status", sa.String),
                sa.column("parts", sa.JSON),
                sa.column("updated_at", sa.DateTime(timezone=True)),
            )
            msg_select_cols = [msg_table.c.id, msg_table.c.status]
            if has_parts:
                msg_select_cols.append(msg_table.c.parts)
            msg_rows = bind.execute(
                sa.select(*msg_select_cols).where(
                    msg_table.c.run_id.in_(legacy_ids),
                    msg_table.c.status.in_(["waiting_approval", "waiting_input"]),
                )
            ).fetchall()
            for row in msg_rows:
                msg_id = str(row[0])
                msg_vals: dict[str, object] = {"status": "failed"}
                if has_parts:
                    parts = _parse_json_list(row[2])
                    parts_changed = False
                    updated_parts: list[object] = []
                    for part in parts:
                        if not isinstance(part, dict):
                            updated_parts.append(part)
                            continue
                        next_part = dict(part)
                        if (
                            next_part.get("type") == "approval_request"
                            and isinstance(next_part.get("approval"), dict)
                            and str(next_part["approval"].get("status") or "").lower() == "pending"
                        ):
                            next_approval = dict(next_part["approval"])
                            next_approval["status"] = "cancelled"
                            next_part["approval"] = next_approval
                            parts_changed = True
                        elif (
                            next_part.get("type") == "human_input_request"
                            and str(next_part.get("status") or "pending").lower() == "pending"
                        ):
                            next_part["status"] = "cancelled"
                            parts_changed = True
                        updated_parts.append(next_part)
                    if parts_changed:
                        msg_vals["parts"] = updated_parts
                if "updated_at" in msg_cols:
                    msg_vals["updated_at"] = now
                bind.execute(
                    sa.update(msg_table)
                    .where(msg_table.c.id == msg_id)
                    .values(**msg_vals)
                )

    if affected_conversation_ids and "ai_conversations" in tables:
        conv_cols = {c["name"] for c in inspector.get_columns("ai_conversations")}
        if {"id", "context"}.issubset(conv_cols):
            has_last_status = "last_run_status" in conv_cols
            conv_table = sa.table(
                "ai_conversations",
                sa.column("id", sa.String),
                sa.column("context", sa.JSON),
                sa.column("last_run_status", sa.String),
                sa.column("updated_at", sa.DateTime(timezone=True)),
            )
            conv_select_cols = [conv_table.c.id, conv_table.c.context]
            if has_last_status:
                conv_select_cols.append(conv_table.c.last_run_status)
            conv_rows = bind.execute(
                sa.select(*conv_select_cols).where(conv_table.c.id.in_(sorted(affected_conversation_ids)))
            ).fetchall()
            legacy_id_set = set(legacy_ids)
            for row in conv_rows:
                conv_id = str(row[0])
                ctx = _parse_json_dict(row[1])
                changed = False
                if str(ctx.get("activeRunId") or "") in legacy_id_set:
                    ctx.pop("activeRunId", None)
                    changed = True
                task_state = ctx.get("taskState")
                if isinstance(task_state, dict) and "pendingHumanInput" in task_state:
                    next_task_state = dict(task_state)
                    next_task_state.pop("pendingHumanInput", None)
                    ctx["taskState"] = next_task_state
                    changed = True
                conv_vals: dict[str, object] = {}
                if changed:
                    conv_vals["context"] = ctx
                if has_last_status and str(row[2] or "") in {"waiting_approval", "waiting_input"}:
                    conv_vals["last_run_status"] = "failed"
                if conv_vals:
                    if "updated_at" in conv_cols:
                        conv_vals["updated_at"] = now
                    bind.execute(
                        sa.update(conv_table)
                        .where(conv_table.c.id == conv_id)
                        .values(**conv_vals)
                    )

    if "ai_graph_writes" in tables:
        op.drop_table("ai_graph_writes")
    if "ai_graph_checkpoints" in tables:
        op.drop_table("ai_graph_checkpoints")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "ai_graph_checkpoints" not in tables:
        op.create_table(
            "ai_graph_checkpoints",
            sa.Column("id", sa.String(length=191), nullable=False),
            sa.Column("thread_id", sa.String(length=191), nullable=False),
            sa.Column("checkpoint_ns", sa.String(length=191), nullable=False, server_default=""),
            sa.Column("checkpoint_id", sa.String(length=191), nullable=False),
            sa.Column("parent_checkpoint_id", sa.String(length=191), nullable=True),
            sa.Column("checkpoint_type", sa.String(length=64), nullable=False),
            sa.Column("checkpoint_blob", sa.LargeBinary(length=(2**32) - 1), nullable=False),
            sa.Column("metadata_type", sa.String(length=64), nullable=False),
            sa.Column("metadata_blob", sa.LargeBinary(length=(2**32) - 1), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("thread_id", "checkpoint_ns", "checkpoint_id", name="uq_ai_graph_checkpoint"),
        )
    inspector = sa.inspect(bind)
    _ensure_index(inspector, "ai_graph_checkpoints", op.f("ix_ai_graph_checkpoints_thread_id"), ["thread_id"])
    _ensure_index(inspector, "ai_graph_checkpoints", op.f("ix_ai_graph_checkpoints_checkpoint_ns"), ["checkpoint_ns"])
    _ensure_index(inspector, "ai_graph_checkpoints", op.f("ix_ai_graph_checkpoints_checkpoint_id"), ["checkpoint_id"])

    if "ai_graph_writes" not in tables:
        op.create_table(
            "ai_graph_writes",
            sa.Column("id", sa.String(length=191), nullable=False),
            sa.Column("thread_id", sa.String(length=191), nullable=False),
            sa.Column("checkpoint_ns", sa.String(length=191), nullable=False, server_default=""),
            sa.Column("checkpoint_id", sa.String(length=191), nullable=False),
            sa.Column("task_id", sa.String(length=191), nullable=False),
            sa.Column("task_path", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("write_idx", sa.Integer(), nullable=False),
            sa.Column("channel", sa.String(length=191), nullable=False),
            sa.Column("value_type", sa.String(length=64), nullable=False),
            sa.Column("value_blob", sa.LargeBinary(length=(2**32) - 1), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "thread_id",
                "checkpoint_ns",
                "checkpoint_id",
                "task_id",
                "write_idx",
                name="uq_ai_graph_write",
            ),
        )
    inspector = sa.inspect(bind)
    _ensure_index(inspector, "ai_graph_writes", op.f("ix_ai_graph_writes_thread_id"), ["thread_id"])
    _ensure_index(inspector, "ai_graph_writes", op.f("ix_ai_graph_writes_checkpoint_ns"), ["checkpoint_ns"])
    _ensure_index(inspector, "ai_graph_writes", op.f("ix_ai_graph_writes_checkpoint_id"), ["checkpoint_id"])
