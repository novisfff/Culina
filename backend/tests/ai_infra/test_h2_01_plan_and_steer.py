"""PR-H2-01 tests: migration p8d9e0f1a2b3, verifiable progress, plan.update, and mid-run steering queue."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.ai.harness.engine import AgentLoopEngine
from app.ai.runtime.single_turn import (
    ModelStreamEvent,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
)
from app.ai.tools.progress_facts import verifiable_tool_progress_message
from app.ai.tools.registry import build_workspace_tool_registry
from app.core.enums import AIConversationVisibility, MembershipStatus, UserRole
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIMessage,
    AIRunEvent,
    AIRunSteerMessage,
    AIRunTapeEntry,
    Family,
    Membership,
    User,
)
from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data
from app.services.ai_operations.execution_lease import claim_execution, release_execution
from app.services.ai_operations.observability_retention import prune_expired_ai_observability
from app.services.ai_operations.run_steer import drop_unconsumed_steers_for_run, enqueue_run_steer

from ._support import AIAgentInfraTestCase, patch_ai_workspace_provider


class _ScriptedSingleTurn(SingleTurnModelProvider):
    def __init__(self, turns: list[list[ModelStreamEvent]]) -> None:
        super().__init__(model_name="h2-01-steer-model")
        self._turns = turns
        self.calls: list[SingleTurnRequest] = []

    def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
        idx = len(self.calls)
        self.calls.append(request)
        if idx >= len(self._turns):
            yield ModelStreamEvent(kind="text_delta", text="已按调整完成。")
            yield ModelStreamEvent(
                kind="turn_completed",
                result=SingleTurnResult(text="已按调整完成。", reported_model=self.model_name),
            )
            return
        yield from self._turns[idx]


def _tool_turn(*calls: tuple[str, str, dict[str, Any]]) -> list[ModelStreamEvent]:
    return [
        ModelStreamEvent(
            kind="turn_completed",
            result=SingleTurnResult(
                text="",
                tool_calls=[
                    SingleTurnToolCall(id=cid, name=name, model_name=name.replace(".", "__"), args=args)
                    for cid, name, args in calls
                ],
                reported_model="h2-01-steer-model",
            ),
        )
    ]


def _text_turn(text: str) -> list[ModelStreamEvent]:
    return [
        ModelStreamEvent(kind="text_delta", text=text),
        ModelStreamEvent(
            kind="turn_completed",
            result=SingleTurnResult(text=text, reported_model="h2-01-steer-model"),
        ),
    ]


class PRH201PlanAndSteerTestCase(AIAgentInfraTestCase):
    def test_migration_p8d9e0f1a2b3_roundtrip_constraints_cleanup_and_retention(self) -> None:
        migration_path = (
            Path(__file__).resolve().parents[2]
            / "alembic/versions/p8d9e0f1a2b3_add_conversation_summary_and_steer_messages.py"
        )
        spec = spec_from_file_location("h2_01_migration", migration_path)
        assert spec is not None and spec.loader is not None
        module = module_from_spec(spec)
        spec.loader.exec_module(module)

        engine = create_engine("sqlite://")
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE families (id VARCHAR(64) PRIMARY KEY)"))
                conn.execute(text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY)"))
                conn.execute(text("CREATE TABLE ai_conversations (id VARCHAR(64) PRIMARY KEY)"))
                conn.execute(text("CREATE TABLE ai_agent_runs (id VARCHAR(64) PRIMARY KEY)"))
                conn.execute(text("CREATE TABLE ai_messages (id VARCHAR(64) PRIMARY KEY)"))
                conn.execute(text("INSERT INTO families (id) VALUES ('f1')"))
                conn.execute(text("INSERT INTO users (id) VALUES ('u1')"))
                conn.execute(text("INSERT INTO ai_conversations (id) VALUES ('c1')"))
                conn.execute(text("INSERT INTO ai_agent_runs (id) VALUES ('r1')"))
                conn.execute(text("INSERT INTO ai_messages (id) VALUES ('m1')"))

                module.op = Operations(MigrationContext.configure(conn))
                module.upgrade()

                insp = inspect(conn)
                conv_cols = {c["name"] for c in insp.get_columns("ai_conversations")}
                self.assertIn("compacted_summary_json", conv_cols)
                steer_cols = {c["name"] for c in insp.get_columns("ai_run_steer_messages")}
                self.assertEqual(
                    steer_cols,
                    {
                        "id",
                        "family_id",
                        "run_id",
                        "conversation_id",
                        "user_id",
                        "client_message_id",
                        "content",
                        "status",
                        "consumed_at_step",
                        "consumed_tape_seq",
                        "timeline_message_id",
                        "created_at",
                    },
                )
                steer_indexes = {idx["name"] for idx in insp.get_indexes("ai_run_steer_messages")}
                self.assertIn("ix_ai_run_steer_messages_run_status_created", steer_indexes)

                now_iso = datetime.now(UTC).isoformat()
                conn.execute(
                    text(
                        "INSERT INTO ai_run_steer_messages "
                        "(id, family_id, run_id, conversation_id, user_id, client_message_id, content, status, created_at) "
                        "VALUES ('s1', 'f1', 'r1', 'c1', 'u1', 'cm-1', '周三改两人份', 'queued', :ts)"
                    ),
                    {"ts": now_iso},
                )
                with self.assertRaises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                "INSERT INTO ai_run_steer_messages "
                                "(id, family_id, run_id, conversation_id, user_id, client_message_id, content, status, created_at) "
                                "VALUES ('s2', 'f1', 'r1', 'c1', 'u1', 'cm-1', '重复提交', 'queued', :ts)"
                            ),
                            {"ts": now_iso},
                        )

                module.downgrade()
                insp_down = inspect(conn)
                self.assertNotIn("ai_run_steer_messages", insp_down.get_table_names())
                self.assertNotIn(
                    "compacted_summary_json",
                    {c["name"] for c in insp_down.get_columns("ai_conversations")},
                )

                module.upgrade()
                self.assertIn("ai_run_steer_messages", inspect(conn).get_table_names())
        finally:
            engine.dispose()

        # Verify cleanup & retention prune terminal steers while preserving active-run steers.
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-steer-ret",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                prompt="retention",
                response="",
                compacted_summary_json={"summaryText": "x", "audienceVisibility": "private", "lastCompactedTimelinePosition": 1},
                created_by=self.user.id,
            )
            done_run = AIAgentRun(
                id="run-steer-done",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="meal_plan",
                status="completed",
                model="m",
                created_by=self.user.id,
            )
            live_run = AIAgentRun(
                id="run-steer-live",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="meal_plan",
                status="running",
                model="m",
                created_by=self.user.id,
            )
            old_ts = datetime.now(UTC) - timedelta(days=45)
            s_done = AIRunSteerMessage(
                id="steer-old-done",
                family_id=self.family.id,
                run_id=done_run.id,
                conversation_id=conv.id,
                user_id=self.user.id,
                client_message_id="cm-ret-1",
                content="expired done",
                status="consumed",
                created_at=old_ts,
            )
            s_live = AIRunSteerMessage(
                id="steer-old-live",
                family_id=self.family.id,
                run_id=live_run.id,
                conversation_id=conv.id,
                user_id=self.user.id,
                client_message_id="cm-ret-2",
                content="active run keep",
                status="queued",
                created_at=old_ts,
            )
            db.add_all([conv, done_run, live_run, s_done, s_live])
            db.commit()

            pruned = prune_expired_ai_observability(db, tape_retention_days=14, trace_retention_days=0)
            self.assertEqual(pruned["steer_messages"], 1)
            self.assertIsNone(db.get(AIRunSteerMessage, "steer-old-done"))
            self.assertIsNotNone(db.get(AIRunSteerMessage, "steer-old-live"))

            purge_ai_conversation_user_data(db, family_id=self.family.id, conversation_id=conv.id)
            db.commit()
            self.assertIsNone(db.get(AIRunSteerMessage, "steer-old-live"))

    def test_plan_update_replaces_single_part_in_place_and_emits_verifiable_progress(self) -> None:
        self.assertEqual(
            verifiable_tool_progress_message(
                tool_name="kitchen.read_planning_snapshot",
                display_name="家庭规划快照",
                side_effect="read",
                status="completed",
                output={
                    "inventory": {"availableCount": 5, "expiringCount": 2, "availableHighlights": [{"id": "1"}]},
                    "pendingShopping": {"pendingCount": 3, "items": [{"id": "s1"}]},
                },
            ),
            "已读取家庭规划快照（可用库存 5 项、临期 2 项、待买 3 项）",
        )
        self.assertEqual(
            verifiable_tool_progress_message(
                tool_name="recipe.batch_preview_cook",
                display_name="批量试算菜谱",
                side_effect="read",
                status="completed",
                output={
                    "items": [
                        {"recipeId": "r1", "shortageCount": 2, "shortages": [{"name": "葱"}]},
                        {"recipeId": "r2", "shortageCount": 0, "shortages": []},
                    ],
                    "count": 2,
                    "totalShortageCount": 2,
                },
            ),
            "已核对 2 道菜谱，1 道存在缺料",
        )
        self.assertEqual(
            verifiable_tool_progress_message(
                tool_name="recipe.batch_preview_cook",
                display_name="批量试算菜谱",
                side_effect="read",
                status="completed",
                output={
                    "items": [
                        {"recipeId": "r1", "shortageCount": 0, "shortages": [], "conversionError": "缺少单位换算"},
                    ],
                    "count": 1,
                    "totalShortageCount": 0,
                },
            ),
            "已核对 1 道菜谱，0 道存在缺料，1 道换算受阻",
        )
        self.assertEqual(
            verifiable_tool_progress_message(
                tool_name="shopping.read",
                display_name="购物清单",
                side_effect="read",
                status="completed",
                output={"items": [{"id": "s1"}, {"id": "s2"}], "count": 2, "hasMore": False},
            ),
            "已读取购物清单 2 项",
        )
        self.assertEqual(
            verifiable_tool_progress_message(
                tool_name="catalog.resolve",
                display_name="批量解析食材",
                side_effect="read",
                status="completed",
                output={
                    "results": [
                        {"name": "番茄", "status": "exact", "candidates": [{"id": "i1"}]},
                        {"name": "未知料", "status": "missing", "candidates": []},
                    ],
                    "exactCount": 1,
                },
            ),
            "已解析 2 个名称（匹配 1 项）",
        )
        # Verify plan_update deduplicates colliding step IDs (e.g. duplicate `step-2`)
        from app.ai.tools.base import ToolContext
        from app.ai.tools.catalog.intent import plan_update

        with self.SessionLocal() as db:
            deduped = plan_update(
                ToolContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-dedup",
                    run_id="run-dedup",
                ),
                {
                    "title": "去重测试",
                    "steps": [
                        {"id": "step-2", "label": "第一步", "status": "completed"},
                        {"id": "step-2", "label": "第二步", "status": "in_progress"},
                        {"id": "step-2", "label": "第三步", "status": "pending"},
                    ],
                },
            )
            step_ids = [s["id"] for s in deduped["plan"]["steps"]]
            self.assertEqual(len(step_ids), len(set(step_ids)))

        provider = _ScriptedSingleTurn(
            [
                _tool_turn(
                    (
                        "fc_" + "A" * 48,
                        "plan.update",
                        {
                            "title": "五天晚餐规划",
                            "steps": [
                                {"id": "s1", "label": "查看家庭库存与临期", "status": "in_progress"},
                                {"id": "s2", "label": "编排周一至周五晚餐", "status": "pending"},
                            ],
                        },
                    ),
                ),
                _tool_turn(
                    ("call_snap_1", "kitchen.read_planning_snapshot", {}),
                ),
                _tool_turn(
                    (
                        "fc_" + "a" * 48,
                        "plan.update",
                        {
                            "title": "五天晚餐规划",
                            "steps": [
                                {"id": "s1", "label": "查看家庭库存与临期", "status": "completed"},
                                {"id": "s2", "label": "编排周一至周五晚餐", "status": "completed", "detail": "已完成 5 顿建议"},
                            ],
                        },
                    ),
                ),
                _text_turn("已按家庭库存整理好五天晚餐思路。"),
            ]
        )

        long_client_run_id = "r" * 64
        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={"message": "帮我规划五天晚餐思路", "client_run_id": long_client_run_id},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            data = resp.json()

        run_id = data["run"]["id"]
        self.assertEqual(run_id, long_client_run_id)
        parts = data["message"]["parts"]
        plan_parts = [p for p in parts if p.get("type") == "plan_progress"]
        # Updated in-place: exactly ONE plan_progress part with id = f"plan:{run_id}",
        # and BOTH case-distinct long tool_call_ids persisted <= 64-char event IDs!
        self.assertEqual(len(plan_parts), 1)
        self.assertEqual(plan_parts[0]["id"], f"plan:{run_id}")
        self.assertEqual(plan_parts[0]["plan"]["completedCount"], 2)
        self.assertEqual(plan_parts[0]["plan"]["totalCount"], 2)

        from app.models.domain import AIConversationEvent

        with self.SessionLocal() as db:
            plan_events = list(
                db.scalars(
                    select(AIConversationEvent).where(
                        AIConversationEvent.run_id == run_id,
                        AIConversationEvent.part_id == f"plan:{run_id}",
                    )
                )
            )
            self.assertEqual(len(plan_events), 2)
            self.assertTrue(all(len(ev.id) <= 64 for ev in plan_events))
            self.assertEqual(len({ev.id.lower() for ev in plan_events}), 2)

        # Verifiable tool progress messages recorded in events
        event_messages = [e["user_message"] for e in data["events"]]
        self.assertTrue(any("已读取家庭规划快照" in m for m in event_messages), event_messages)
        self.assertTrue(any("已更新任务进度（已完成 2/2 步）" in m for m in event_messages), event_messages)

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            self.assertEqual((run.execution_state or {}).get("planState", {}).get("completedCount"), 2)

    def test_steer_api_permissions_idempotency_conflict_and_engine_mid_run_and_late_consumption(self) -> None:
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-steer-api",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                prompt="排五天晚餐",
                response="",
                created_by=self.user.id,
            )
            running_run = AIAgentRun(
                id="run-steer-api",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="meal_plan",
                status="running",
                model="h2-01-steer-model",
                execution_state={},
                created_by=self.user.id,
            )
            done_run = AIAgentRun(
                id="run-steer-done-api",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="meal_plan",
                status="completed",
                model="h2-01-steer-model",
                execution_state={},
                created_by=self.user.id,
            )
            # Other member in same family cannot steer PRIVATE conversation
            other_member_user = User(
                id="user-steer-other",
                username="steer_other",
                display_name="家庭成员乙",
                avatar_seed="",
                is_active=True,
            )
            other_membership = Membership(
                id="mem-steer-other",
                family_id=self.family.id,
                user_id=other_member_user.id,
                role=UserRole.MEMBER,
                status=MembershipStatus.ACTIVE,
            )
            db.add_all([conv, running_run, done_run, other_member_user, other_membership])
            db.commit()

        # 1. Queue steer on running run -> 202 Accepted
        r1 = self.client.post(
            "/api/ai/runs/run-steer-api/steer",
            json={"content": "把周三改成两人份", "clientMessageId": "steer-cm-1"},
        )
        self.assertEqual(r1.status_code, 202, r1.text)
        d1 = r1.json()
        self.assertEqual(d1["outcome"], "queued")
        self.assertEqual(d1["steer"]["status"], "queued")
        self.assertIsNotNone(d1["steer"]["timeline_message_id"])

        # 2. Idempotent replay -> 200 OK already_queued
        r2 = self.client.post(
            "/api/ai/runs/run-steer-api/steer",
            json={"content": "把周三改成两人份", "client_message_id": "steer-cm-1"},
        )
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()["outcome"], "already_queued")
        self.assertEqual(r2.json()["steer"]["id"], d1["steer"]["id"])

        # 2b. Reusing same client_message_id with DIFFERENT content -> 409 Conflict!
        r_diff = self.client.post(
            "/api/ai/runs/run-steer-api/steer",
            json={"content": "改口成别的菜", "client_message_id": "steer-cm-1"},
        )
        self.assertEqual(r_diff.status_code, 409)

        # 2c. Reusing a steer client_message_id on normal /api/ai/chat -> 409 Conflict!
        r_chat_hijack = self.client.post(
            "/api/ai/chat",
            json={"message": "复用 steer id", "client_message_id": "steer-cm-1"},
        )
        self.assertEqual(r_chat_hijack.status_code, 409)

        # 2d. build_orchestrator_conversation(..., exclude_steer_run_id=...) excludes current run's steer messages!
        from app.ai.workflows.timeline import build_orchestrator_conversation

        with self.SessionLocal() as db:
            filtered = build_orchestrator_conversation(
                db,
                family_id=self.family.id,
                conversation_id="conv-steer-api",
                exclude_steer_run_id="run-steer-api",
            )
            self.assertFalse(any("把周三改成两人份" in str(m.get("content") or "") for m in filtered))

        # 3. Reusing same client_message_id on another run -> 409 Conflict
        r_dup = self.client.post(
            "/api/ai/runs/run-steer-done-api/steer",
            json={"content": "冲突测试", "client_message_id": "steer-cm-1"},
        )
        self.assertEqual(r_dup.status_code, 409)

        # 4. Steering a completed run -> 409 run_not_steerable
        r_done = self.client.post(
            "/api/ai/runs/run-steer-done-api/steer",
            json={"content": "太晚了", "client_message_id": "steer-cm-done"},
        )
        self.assertEqual(r_done.status_code, 409)
        self.assertEqual(r_done.json()["detail"]["code"], "run_not_steerable")

        # 5. Another member cannot steer a PRIVATE conversation -> 404
        with self.SessionLocal() as db:
            with self.assertRaises(LookupError):
                enqueue_run_steer(
                    db,
                    family_id=self.family.id,
                    user_id="user-steer-other",
                    run_id="run-steer-api",
                    content="越权改口",
                    client_message_id="steer-cm-unauth",
                )

        # 6. End-to-end AgentLoopEngine consumption:
        #    - Steer #1 (`steer-cm-1`) already queued -> consumed at step 1 Tx A!
        #    - Steer #2 arrives DURING step 2's final (no-tool) model turn -> Tx B sees pending steer and loops step 3!
        with self.SessionLocal() as db:
            lease = claim_execution(db, family_id=self.family.id, run_id="run-steer-api")
            db.commit()

        inv_def = build_workspace_tool_registry().get("inventory.read")
        injected_late_steer = {"done": False}
        consumed_events: list[tuple[int, list[dict[str, Any]]]] = []

        class _LateSteerProvider(_ScriptedSingleTurn):
            def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
                idx = len(self.calls)
                if idx == 1 and not injected_late_steer["done"]:
                    injected_late_steer["done"] = True
                    # Simulate a user posting a late steer WHILE the model is producing its final text turn!
                    with self_outer.SessionLocal() as sdb:
                        res = enqueue_run_steer(
                            sdb,
                            family_id=self_outer.family.id,
                            user_id=self_outer.user.id,
                            run_id="run-steer-api",
                            content="周五也别放辣椒",
                            client_message_id="steer-cm-late",
                        )
                        assert res["outcome"] == "queued"
                        sdb.commit()
                yield from super().stream_turn(request)

        self_outer = self
        provider = _LateSteerProvider(
            [
                _tool_turn(("call_st_1", "inventory.read", {"view": "available"})),
                _text_turn("初步安排好了周三两人份方案。"),
                _text_turn("已补充调整：周三两人份，且周五不放辣椒。"),
            ]
        )
        engine = AgentLoopEngine(
            session_factory=self.SessionLocal,
            provider=provider,
            lease=lease,
            family_id=self.family.id,
            run_id="run-steer-api",
            conversation_id="conv-steer-api",
            system_prompt_builder=lambda _s: "sys",
            user_input_builder=lambda _s: "排五天晚餐",
            tools_provider=lambda _s: [inv_def],
            tool_handler=lambda _name, _args, _pid=None, _cid=None: {"items": []},
            on_steer_consumed=lambda step, items: consumed_events.append((step, items)),
        )
        try:
            result = engine.run()
        finally:
            with self.SessionLocal() as db:
                release_execution(db, lease)
                db.commit()

        self.assertEqual(result.status, "completed")
        # 3 provider turns: step 1 consumed steer-cm-1, step 2 finished text while steer-cm-late arrived -> step 3 consumed steer-cm-late!
        self.assertEqual(len(provider.calls), 3)
        self.assertEqual([step for step, _ in consumed_events], [1, 3])
        self.assertTrue(
            any("把周三改成两人份" in str(m.get("content") or "") for m in provider.calls[0].messages)
        )
        self.assertTrue(
            any("周五也别放辣椒" in str(m.get("content") or "") for m in provider.calls[2].messages)
        )

        # Replay of consumed steer returns 200 already_consumed
        r_after = self.client.post(
            "/api/ai/runs/run-steer-api/steer",
            json={"content": "把周三改成两人份", "client_message_id": "steer-cm-1"},
        )
        self.assertEqual(r_after.status_code, 200, r_after.text)
        self.assertEqual(r_after.json()["outcome"], "already_consumed")

        with self.SessionLocal() as db:
            steers = list(
                db.scalars(
                    select(AIRunSteerMessage)
                    .where(AIRunSteerMessage.run_id == "run-steer-api")
                    .order_by(AIRunSteerMessage.created_at.asc())
                )
            )
            self.assertEqual([(s.client_message_id, s.status, s.consumed_at_step) for s in steers], [
                ("steer-cm-1", "consumed", 1),
                ("steer-cm-late", "consumed", 3),
            ])
            self.assertTrue(all(s.consumed_tape_seq is not None for s in steers))
            tape_steers = list(
                db.scalars(
                    select(AIRunTapeEntry).where(
                        AIRunTapeEntry.run_id == "run-steer-api",
                        AIRunTapeEntry.entry_type == "steer_input",
                    )
                )
            )
            self.assertEqual(len(tape_steers), 2)

            # Drop unconsumed steers on terminal transition
            extra = AIRunSteerMessage(
                id="steer-leftover",
                family_id=self.family.id,
                run_id="run-steer-api",
                conversation_id="conv-steer-api",
                user_id=self.user.id,
                client_message_id="steer-cm-drop",
                content="未消费的遗留",
                status="queued",
            )
            db.add(extra)
            db.commit()
            dropped_count = drop_unconsumed_steers_for_run(
                db,
                family_id=self.family.id,
                run_id="run-steer-api",
            )
            db.commit()
            self.assertEqual(dropped_count, 1)
            refreshed_extra = db.get(AIRunSteerMessage, "steer-leftover")
            assert refreshed_extra is not None
            self.assertEqual(refreshed_extra.status, "dropped")
            # Tx B marked steerClosed=True when finishing without pending steers
            finished_run = db.get(AIAgentRun, "run-steer-api")
            assert finished_run is not None
            self.assertTrue(bool((finished_run.execution_state or {}).get("steerClosed")))

        # Replay of dropped steer returns 200 already_dropped (NOT already_queued!)
        r_dropped = self.client.post(
            "/api/ai/runs/run-steer-api/steer",
            json={"content": "未消费的遗留", "client_message_id": "steer-cm-drop"},
        )
        self.assertEqual(r_dropped.status_code, 200, r_dropped.text)
        self.assertEqual(r_dropped.json()["outcome"], "already_dropped")

        # Late steer after Tx B set steerClosed=True is rejected even while run.status is still running!
        r_closed = self.client.post(
            "/api/ai/runs/run-steer-api/steer",
            json={"content": "收尾后改口", "client_message_id": "steer-cm-after-close"},
        )
        self.assertEqual(r_closed.status_code, 409)
        self.assertEqual(r_closed.json()["detail"]["code"], "run_not_steerable")

    def test_plan_progress_guidance_in_prompts_and_tool_definitions(self) -> None:
        from app.ai.runtime.tooling import chat_tool_definition_to_model_tool
        from app.ai.skills.base import SkillContext
        from app.ai.skills.registry import build_workspace_skill_registry
        from app.ai.tools.base import ToolContext
        from app.ai.tools.executor import ToolExecutor
        from app.ai.workflows.orchestrator.context_assembler import ContextAssembler
        from app.ai.workflows.orchestrator.profiles import COOKING_ASSISTANT_PROFILE, MAIN_WORKSPACE_PROFILE
        from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager

        registry = build_workspace_tool_registry()
        plan_tool = registry.get("plan.update")
        submit_tool = registry.get("changeset.submit")
        self.assertIn("changeset.submit", plan_tool.description)
        self.assertIn("completed", plan_tool.description)
        self.assertIn("in_progress", plan_tool.description)
        step_props = plan_tool.input_schema["properties"]["steps"]["items"]["properties"]
        self.assertIn("in_progress", step_props["status"]["description"])
        self.assertIn("plan.update", submit_tool.description)
        self.assertIn("$ref", submit_tool.description)
        self.assertTrue(chat_tool_definition_to_model_tool(plan_tool, strict=True)["function"].get("strict"))
        self.assertTrue(chat_tool_definition_to_model_tool(submit_tool, strict=True)["function"].get("strict"))

        assembler = ContextAssembler(SkillInjectionManager(build_workspace_skill_registry()))
        with self.SessionLocal() as db:
            executor = ToolExecutor(
                registry,
                ToolContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-prompt-check",
                    run_id="run-prompt-check",
                ),
            )
            main_context = SkillContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-prompt-check",
                run_id="run-prompt-check",
                conversation=[],
                current_message="帮我规划并建档",
                tool_executor=executor,
                orchestrator_profile=MAIN_WORKSPACE_PROFILE.to_state(),
            )
            main_prompt = assembler.system_prompt(main_context, [])
            main_metadata = assembler.prompt_contract_metadata(main_context, [])
            self.assertNotIn("Prompt contract metadata:", main_prompt)
            self.assertTrue(main_metadata["includePlanProgressContract"])
            self.assertIn("调用 changeset.submit", main_prompt)
            self.assertIn("绝不将未获用户批准的正式写入标为 completed", main_prompt)

            cook_context = SkillContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-prompt-check",
                run_id="run-prompt-check",
                conversation=[],
                current_message="这一步火候怎么看",
                tool_executor=executor,
                quick_task="cooking_assistant",
                orchestrator_profile=COOKING_ASSISTANT_PROFILE.to_state(),
            )
            cook_prompt = assembler.system_prompt(cook_context, ["cooking_assistant"])
            cook_metadata = assembler.prompt_contract_metadata(cook_context, ["cooking_assistant"])
            self.assertNotIn("Prompt contract metadata:", cook_prompt)
            self.assertFalse(cook_metadata["includePlanProgressContract"])
            self.assertNotIn("绝不将未获用户批准的正式写入标为 completed", cook_prompt)

    def test_plan_progress_reminder_on_staging_changeset_and_same_turn_submit(self) -> None:
        import json as _json

        provider = _ScriptedSingleTurn(
            [
                _tool_turn(
                    (
                        "call_plan_init",
                        "plan.update",
                        {
                            "title": "新建白味噌并加入待买",
                            "steps": [
                                {"id": "s1", "label": "核查现有食材与待买清单", "status": "in_progress"},
                                {"id": "s2", "label": "起草并暂存食材与待买草稿", "status": "pending"},
                                {"id": "s3", "label": "提交组合方案单待你确认执行", "status": "pending"},
                            ],
                        },
                    ),
                    (
                        "call_inject_skills",
                        "skill.inject",
                        {"skills": ["ingredient_profile"]},
                    ),
                ),
                _tool_turn(
                    (
                        "call_stage_ing",
                        "ingredient_profile.create_draft",
                        {
                            "stageInChangeset": True,
                            "tempRefKey": "ing_white_miso",
                            "draft": {
                                "draftType": "ingredient_profile",
                                "schemaVersion": "ingredient_profile_operation.v1",
                                "operations": [
                                    {
                                        "operationId": "op-white-miso",
                                        "action": "create",
                                        "payload": {
                                            "name": "白味噌",
                                            "category": "调味",
                                            "default_unit": "g",
                                            "quantity_tracking_mode": "track_quantity",
                                            "default_storage": "冷藏",
                                            "default_expiry_mode": "none",
                                        },
                                    }
                                ],
                            },
                        },
                    ),
                ),
                _tool_turn(
                    (
                        "call_plan_before_submit",
                        "plan.update",
                        {
                            "title": "新建白味噌并加入待买",
                            "steps": [
                                {"id": "s1", "label": "核查现有食材与待买清单", "status": "completed"},
                                {
                                    "id": "s2",
                                    "label": "起草并暂存食材与待买草稿",
                                    "status": "completed",
                                    "detail": "已暂存待确认",
                                },
                                {
                                    "id": "s3",
                                    "label": "提交组合方案单待你确认执行",
                                    "status": "in_progress",
                                    "detail": "等待你确认执行",
                                },
                            ],
                        },
                    ),
                    (
                        "call_submit_cs",
                        "changeset.submit",
                        {"title": "白味噌建档方案"},
                    ),
                ),
            ]
        )

        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={"message": "帮我建一个白味噌食材档案，按组合方案单提交确认"},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            data = resp.json()

        self.assertEqual(data["run"]["status"], "waiting_approval")
        run_id = data["run"]["id"]

        # Turn 3 received the staged draft tool output containing planReminder.
        self.assertGreaterEqual(len(provider.calls), 3)
        turn3_tool_messages = [
            msg for msg in provider.calls[2].messages if msg.get("role") == "tool" and msg.get("tool_call_id") == "call_stage_ing"
        ]
        self.assertEqual(len(turn3_tool_messages), 1)
        staged_output = _json.loads(str(turn3_tool_messages[0]["content"]))
        self.assertTrue(staged_output.get("staged"))
        self.assertIn("已完成 0/3 步", str(staged_output.get("planReminder") or ""))
        self.assertIn("changeset.submit", str(staged_output.get("planReminder") or ""))

        # Same-turn [plan.update, changeset.submit] persisted BOTH the updated plan_progress part and execution_state.
        plan_parts = [p for p in data["message"]["parts"] if p.get("type") == "plan_progress"]
        self.assertEqual(len(plan_parts), 1)
        self.assertEqual(plan_parts[0]["plan"]["completedCount"], 2)
        self.assertEqual(plan_parts[0]["plan"]["totalCount"], 3)
        self.assertEqual(plan_parts[0]["plan"]["steps"][2]["status"], "in_progress")

        with self.SessionLocal() as db:
            run = db.get(AIAgentRun, run_id)
            assert run is not None
            self.assertEqual((run.execution_state or {}).get("planState", {}).get("completedCount"), 2)
            # Because planReminder was already attached to the staged receipt, no duplicate system_note was emitted.
            plan_notes = list(
                db.scalars(
                    select(AIRunTapeEntry).where(
                        AIRunTapeEntry.run_id == run_id,
                        AIRunTapeEntry.entry_type == "system_note",
                    )
                )
            )
            self.assertFalse(
                any((entry.content_json or {}).get("code") == "plan_progress_reminder" for entry in plan_notes)
            )

        # Without an active plan, staging a draft must NOT emit planReminder.
        no_plan_provider = _ScriptedSingleTurn(
            [
                _tool_turn(("call_inj_2", "skill.inject", {"skills": ["ingredient_profile"]})),
                _tool_turn(
                    (
                        "call_stage_no_plan",
                        "ingredient_profile.create_draft",
                        {
                            "stageInChangeset": True,
                            "tempRefKey": "ing_red_miso",
                            "draft": {
                                "draftType": "ingredient_profile",
                                "schemaVersion": "ingredient_profile.v1",
                                "action": "create",
                                "payload": {
                                    "name": "红味噌",
                                    "category": "调味",
                                    "default_unit": "g",
                                    "quantity_tracking_mode": "track_quantity",
                                    "default_storage": "冷藏",
                                    "default_expiry_mode": "none",
                                },
                            },
                        },
                    ),
                ),
                _tool_turn(("call_submit_no_plan", "changeset.submit", {"title": "红味噌建档"})),
            ]
        )
        with patch_ai_workspace_provider(no_plan_provider):
            resp2 = self.client.post(
                "/api/ai/chat",
                json={"message": "帮我建一个红味噌食材档案"},
            )
            self.assertEqual(resp2.status_code, 200, resp2.text)
        no_plan_tool_msgs = [
            msg
            for msg in no_plan_provider.calls[2].messages
            if msg.get("role") == "tool" and msg.get("tool_call_id") == "call_stage_no_plan"
        ]
        self.assertEqual(len(no_plan_tool_msgs), 1)
        self.assertNotIn("planReminder", _json.loads(str(no_plan_tool_msgs[0]["content"])))

    def test_stale_plan_emits_single_system_note_after_consecutive_progress_steps(self) -> None:
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-plan-stale",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                prompt="帮我做五天晚餐分析",
                response="",
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="run-plan-stale",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="meal_plan",
                status="running",
                model="h2-01-steer-model",
                execution_state={},
                created_by=self.user.id,
            )
            db.add_all([conv, run])
            db.commit()
            lease = claim_execution(
                db,
                family_id=self.family.id,
                run_id=run.id,
            )
            db.commit()

        from app.ai.tools.base import ToolDefinition

        fake_read_tool = ToolDefinition(
            name="kitchen.read_planning_snapshot",
            display_name="家庭规划快照",
            description="读取快照",
            permission="ai:read",
            side_effect="read",
            input_schema={"type": "object", "properties": {"tag": {"type": "string"}}},
            output_schema={"type": "object"},
            handler=lambda _ctx, _payload: {},
        )
        plan_tool = build_workspace_tool_registry().get("plan.update")

        provider = _ScriptedSingleTurn(
            [
                # Step 1: start plan (0/2)
                _tool_turn(
                    (
                        "c1",
                        "plan.update",
                        {
                            "title": "五天分析",
                            "steps": [
                                {"id": "s1", "label": "核查库存", "status": "in_progress"},
                                {"id": "s2", "label": "输出建议", "status": "pending"},
                            ],
                        },
                    ),
                ),
                # Step 2: first novel read -> planStaleSteps becomes 1 (no reminder yet)
                _tool_turn(("c2", "kitchen.read_planning_snapshot", {"tag": "a"})),
                # Step 3: failed tool call -> no progress, must NOT increment planStaleSteps
                _tool_turn(("c3", "kitchen.read_planning_snapshot", {"tag": "fail"})),
                # Step 4: second novel read -> planStaleSteps hits 2 -> emits plan_progress_reminder system_note
                _tool_turn(("c4", "kitchen.read_planning_snapshot", {"tag": "b"})),
                # Step 5: model receives reminder and finishes plan.update (2/2)
                _tool_turn(
                    (
                        "c5",
                        "plan.update",
                        {
                            "title": "五天分析",
                            "steps": [
                                {"id": "s1", "label": "核查库存", "status": "completed"},
                                {"id": "s2", "label": "输出建议", "status": "completed"},
                            ],
                        },
                    ),
                ),
                # Step 6: final text
                _text_turn("已完成五天晚餐分析。"),
            ]
        )

        def _tool_handler(name: str, args: dict[str, Any], _call_id: str | None = None) -> dict[str, Any]:
            if name == "plan.update":
                steps = list(args["steps"])
                completed = sum(1 for s in steps if s["status"] == "completed")
                return {
                    "partId": "plan:run-plan-stale",
                    "plan": {
                        "title": args.get("title") or "",
                        "steps": steps,
                        "completedCount": completed,
                        "totalCount": len(steps),
                        "updatedAt": datetime.now(UTC).isoformat(),
                    },
                }
            if args.get("tag") == "fail":
                return {"error": "temporary_failure"}
            return {"ok": True, "tag": args.get("tag")}

        engine = AgentLoopEngine(
            session_factory=self.SessionLocal,
            provider=provider,
            lease=lease,
            family_id=self.family.id,
            run_id="run-plan-stale",
            conversation_id="conv-plan-stale",
            system_prompt_builder=lambda _state: "system",
            user_input_builder=lambda _state: "帮我做五天晚餐分析",
            tools_provider=lambda _state: [plan_tool, fake_read_tool],
            tool_handler=_tool_handler,
            soft_step_limit=10,
            hard_step_limit=12,
        )
        try:
            loop_result = engine.run()
        finally:
            with self.SessionLocal() as db:
                release_execution(db, lease=lease)
                db.commit()

        self.assertEqual(loop_result.status, "completed")
        self.assertEqual(loop_result.execution_state.get("planState", {}).get("completedCount"), 2)
        self.assertNotIn("planStaleSteps", loop_result.execution_state)

        # Turn 4 (after Step 3 failed call) must NOT have received the reminder yet.
        turn4_user_texts = [
            str(m.get("content") or "") for m in provider.calls[3].messages if m.get("role") == "user"
        ]
        self.assertFalse(any("已连续多步未更新" in text for text in turn4_user_texts))

        # Turn 5 (after Step 4 second novel read) MUST have received the plan_progress_reminder system_note!
        turn5_user_texts = [
            str(m.get("content") or "") for m in provider.calls[4].messages if m.get("role") == "user"
        ]
        self.assertTrue(any("已连续多步未更新" in text and "0/2" in text for text in turn5_user_texts))

        with self.SessionLocal() as db:
            reminder_notes = [
                entry
                for entry in db.scalars(
                    select(AIRunTapeEntry).where(
                        AIRunTapeEntry.run_id == "run-plan-stale",
                        AIRunTapeEntry.entry_type == "system_note",
                    )
                )
                if (entry.content_json or {}).get("code") == "plan_progress_reminder"
            ]
            self.assertEqual(len(reminder_notes), 1)
            self.assertEqual(reminder_notes[0].step_index, 4)

    def test_steer_progress_payload_allowlist_and_dto_contract(self) -> None:
        from app.ai.skills.base import SkillContext
        from app.core.utils import utcnow
        from app.models.domain import AIRunEvent
        from app.schemas.ai import AIRunEventDTO
        from app.services.serializers import serialize_ai_run_event

        emitted: list[dict] = []
        with self.SessionLocal() as db:
            ctx = SkillContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-steer-payload",
                run_id="run-steer-payload",
                conversation=[],
                current_message="安排晚餐",
                tool_executor=None,  # type: ignore[arg-type]
                stream_writer=emitted.append,
            )
            ctx.emit_progress(
                "steer",
                "run.steer_consumed",
                "已接收运行中补充指令，正在调整当前方案",
                status="completed",
                payload={
                    "count": 1,
                    "steers": [{"content": "把周三改成两人份，不要香菜"}],
                },
            )
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["data"]["payload"], {
            "count": 1,
            "steers": [{"content": "把周三改成两人份，不要香菜"}],
        })

        long_text = "超" * 150
        steer_event = AIRunEvent(
            id="evt-steer-safe",
            family_id=self.family.id,
            conversation_id="conv-steer-payload",
            run_id="run-steer-payload",
            type="steer",
            internal_code="run.steer_consumed",
            user_message="已接收运行中补充指令，正在调整当前方案",
            status="completed",
            payload={
                "count": 2,
                "secretInternal": "must-not-leak",
                "steers": [
                    {"content": "少放盐", "steerId": "internal-id", "tapeSeq": 9},
                    {"content": long_text},
                ],
            },
            created_at=utcnow(),
        )
        serialized_steer = serialize_ai_run_event(steer_event)
        self.assertEqual(serialized_steer["payload"]["count"], 2)
        self.assertNotIn("secretInternal", serialized_steer["payload"])
        self.assertEqual(serialized_steer["payload"]["steers"][0], {"content": "少放盐"})
        self.assertEqual(len(serialized_steer["payload"]["steers"][1]["content"]), 120)
        self.assertTrue(serialized_steer["payload"]["steers"][1]["content"].endswith("…"))
        dto = AIRunEventDTO.model_validate(serialized_steer)
        self.assertEqual(dto.payload, serialized_steer["payload"])

        tool_event = AIRunEvent(
            id="evt-tool-private",
            family_id=self.family.id,
            conversation_id="conv-steer-payload",
            run_id="run-steer-payload",
            type="tool",
            internal_code="inventory.read",
            user_message="查询库存",
            status="completed",
            payload={"internalArgs": {"token": "do-not-expose"}},
            created_at=utcnow(),
        )
        serialized_tool = serialize_ai_run_event(tool_event)
        self.assertNotIn("payload", serialized_tool)
        dto_tool = AIRunEventDTO.model_validate(serialized_tool)
        self.assertIsNone(dto_tool.payload)
