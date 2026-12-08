"""PR-H2-01 tests: Tier-1 tool_result offloading, workspace.read_tape_entry, and cross-turn conversation summary."""

from __future__ import annotations

from collections.abc import Iterator
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.harness.engine import AgentLoopEngine
from app.ai.harness.tape import (
    TapeEntrySnapshot,
    append_tape_entry,
    compute_offload_watermark,
    project_tape_to_messages,
    summarize_tool_result,
)
from app.ai.runtime.factory import FixedChatProviderFactory
from app.ai.runtime.single_turn import (
    ModelStreamEvent,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
)
from app.ai.skills.base import SkillContext
from app.ai.skills.registry import build_workspace_skill_registry
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.workspace import workspace_read_tape_entry
from app.ai.tools.executor import ToolExecutor
from app.ai.tools.registry import build_workspace_tool_registry
from app.ai.workflows.conversation_summary import (
    maybe_compact_conversation_history,
    validated_conversation_summary,
)
from app.ai.workflows.orchestrator.context_assembler import ContextAssembler
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.ai.workflows.timeline import build_orchestrator_conversation
from app.core.enums import AiMode, AIConversationVisibility
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIMessage,
    AIRunTapeEntry,
    AITaskDraft,
    Family,
    User,
)
from app.services.ai_operations.execution_lease import claim_execution, release_execution
from app.services.ai_timeline import AITimelineService

from ._support import AIAgentInfraTestCase


class _ScriptedSingleTurn(SingleTurnModelProvider):
    def __init__(self, turns: list[list[ModelStreamEvent]], model_name: str = "h2-01-test-model") -> None:
        super().__init__(model_name=model_name)
        self._turns = turns
        self.calls: list[SingleTurnRequest] = []

    def stream_turn(self, request: SingleTurnRequest) -> Iterator[ModelStreamEvent]:
        idx = len(self.calls)
        self.calls.append(request)
        if idx >= len(self._turns):
            yield ModelStreamEvent(kind="text_delta", text="完成。")
            yield ModelStreamEvent(
                kind="turn_completed",
                result=SingleTurnResult(text="完成。", reported_model=self.model_name),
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
                reported_model="h2-01-test-model",
            ),
        )
    ]


def _text_turn(text: str, model_name: str = "h2-01-test-model") -> list[ModelStreamEvent]:
    return [
        ModelStreamEvent(kind="text_delta", text=text),
        ModelStreamEvent(
            kind="turn_completed",
            result=SingleTurnResult(text=text, reported_model=model_name),
        ),
    ]


class PRH201OffloadingAndSummaryTestCase(AIAgentInfraTestCase):
    def test_summarize_tool_result_and_batch_watermark_preserve_kv_prefix_and_force_huge_offload(self) -> None:
        summary = summarize_tool_result(
            "kitchen.read_planning_snapshot",
            {
                "inventory": {
                    "availableItems": [{"id": "1"}, {"id": "2"}],
                    "expiringSoon": [{"id": "1"}],
                },
                "shopping": {"openItems": [{"id": "s1"}]},
            },
        )
        self.assertIn("可用库存 2 条", summary)
        self.assertIn("临期项 1 条", summary)

        # Normal (>500 but <2500 tokens) read result at step 1 stays verbatim until batch boundary (step 8 -> cutoff 4).
        medium_entry = TapeEntrySnapshot(
            id="t1",
            seq=2,
            step_index=1,
            entry_type="tool_result",
            role="tool",
            tool_call_id="c1",
            tool_name="inventory.read_available_items",
            content_json={"modelName": "inventory__read_available_items", "output": {"items": [{"name": "牛奶"}] * 60}},
            summary_text="inventory.read_available_items（条目 60 条）",
            token_estimate=800,
            is_offloadable=True,
        )
        self.assertEqual(compute_offload_watermark([medium_entry], current_step_index=5), 0)
        self.assertEqual(compute_offload_watermark([medium_entry], current_step_index=7), 0)
        self.assertEqual(compute_offload_watermark([medium_entry], current_step_index=8), 4)
        # Once watermark advances to 4, steps 9..11 keep watermark pinned at 4 for KV prefix stability.
        self.assertEqual(
            compute_offload_watermark([medium_entry], current_step_index=10, previous_offload_through_step=4),
            4,
        )

        # Huge (>2500 tokens) read result at step 1 immediately triggers offload as soon as it leaves recent 4 steps (step 5).
        huge_entry = TapeEntrySnapshot(
            id="t2",
            seq=3,
            step_index=1,
            entry_type="tool_result",
            role="tool",
            tool_call_id="c2",
            tool_name="inventory.read_available_items",
            content_json={"modelName": "inventory__read_available_items", "output": {"items": [{"name": "鸡蛋"}] * 200}},
            summary_text="inventory.read_available_items（条目 200 条）",
            token_estimate=3200,
            is_offloadable=True,
        )
        self.assertEqual(compute_offload_watermark([huge_entry], current_step_index=4), 0)
        self.assertEqual(compute_offload_watermark([huge_entry], current_step_index=5), 1)

        projected_before = project_tape_to_messages([huge_entry], offload_through_step=0)
        self.assertNotIn("_offloaded", json.loads(projected_before[0]["content"]))

        projected_after = project_tape_to_messages([huge_entry], offload_through_step=1)
        offloaded_payload = json.loads(projected_after[0]["content"])
        self.assertTrue(offloaded_payload["_offloaded"])
        self.assertEqual(offloaded_payload["tapeSeq"], 3)
        self.assertEqual(offloaded_payload["tool"], "inventory.read_available_items")
        self.assertIn("workspace.read_tape_entry(seq=3)", offloaded_payload["hint"])

    def test_engine_offloads_huge_tool_result_and_workspace_read_tape_entry_reads_original_safely(self) -> None:
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-offload-e2e",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                mode=AiMode.RECOMMENDATION,
                prompt="查大库存并回读",
                response="",
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="run-offload-e2e",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="inventory_analysis",
                status="running",
                model="h2-01-test-model",
                execution_state={},
                created_by=self.user.id,
            )
            other_family = Family(id="fam-other-offload", name="邻居家庭", motto="", location="")
            other_run = AIAgentRun(
                id="run-other-family",
                family_id=other_family.id,
                agent_key="workspace_orchestrator",
                feature_key="ai_workspace_chat",
                intent="inventory_analysis",
                status="running",
                model="h2-01-test-model",
                execution_state={},
            )
            db.add_all([conv, run, other_family, other_run])
            db.commit()
            lease = claim_execution(db, family_id=self.family.id, run_id=run.id)
            db.commit()

        huge_payload = {
            "items": [
                {"id": f"inv-{i}", "name": f"有机食材样本_{i}", "note": "x" * 60}
                for i in range(120)
            ]
        }
        registry = build_workspace_tool_registry()
        read_tape_def = registry.get("workspace.read_tape_entry")
        inv_read_def = registry.get("inventory.read")

        provider = _ScriptedSingleTurn(
            [
                # Step 1: huge read output (seq=2)
                _tool_turn(("call_1", "inventory.read", {"view": "available"})),
                # Steps 2..4: small reads so step 1 ages beyond recent 4-step window by step 5
                _tool_turn(("call_2", "inventory.read", {"view": "available", "limit": 1})),
                _tool_turn(("call_3", "inventory.read", {"view": "available", "limit": 1})),
                _tool_turn(("call_4", "inventory.read", {"view": "available", "limit": 1})),
                # Step 5: model sees call_1 offloaded as pointer and calls workspace.read_tape_entry(seq=2)
                _tool_turn(("call_5", "workspace.read_tape_entry", {"seq": 2, "maxChars": 32000})),
                _text_turn("已回读完整库存并整理完成。"),
            ]
        )

        def _tool_handler(name: str, args: dict[str, Any], _pid=None, _cid=None) -> dict[str, Any]:
            if name == "inventory.read":
                if args.get("limit") == 1:
                    return {"items": [{"id": "small-1", "name": "葱"}]}
                return huge_payload
            if name == "workspace.read_tape_entry":
                with self.SessionLocal() as tool_db:
                    return workspace_read_tape_entry(
                        ToolContext(
                            db=tool_db,
                            family_id=self.family.id,
                            user_id=self.user.id,
                            conversation_id="conv-offload-e2e",
                            run_id="run-offload-e2e",
                        ),
                        args,
                    )
            raise AssertionError(f"unexpected tool {name}")

        engine = AgentLoopEngine(
            session_factory=self.SessionLocal,
            provider=provider,
            lease=lease,
            family_id=self.family.id,
            run_id="run-offload-e2e",
            conversation_id="conv-offload-e2e",
            system_prompt_builder=lambda _s: "sys",
            user_input_builder=lambda _s: "帮我检查库存",
            tools_provider=lambda _s: [inv_read_def, read_tape_def],
            tool_handler=_tool_handler,
        )
        try:
            result = engine.run()
        finally:
            with self.SessionLocal() as db:
                release_execution(db, lease)
                db.commit()

        self.assertEqual(result.status, "completed")
        self.assertEqual(len(provider.calls), 6)

        # On step 4 (index 3), call_1 is still within recent 4 steps -> NOT offloaded yet.
        step4_tool_msg = next(
            m for m in provider.calls[3].messages if m.get("role") == "tool" and m.get("tool_call_id") == "call_1"
        )
        self.assertNotIn("_offloaded", json.loads(step4_tool_msg["content"]))

        # On step 5 (index 4), call_1 (>2500 tokens & older than 4 steps) IS offloaded to compact pointer!
        step5_tool_msg = next(
            m for m in provider.calls[4].messages if m.get("role") == "tool" and m.get("tool_call_id") == "call_1"
        )
        step5_payload = json.loads(step5_tool_msg["content"])
        self.assertTrue(step5_payload["_offloaded"])
        self.assertEqual(step5_payload["tapeSeq"], 2)

        # On step 6 (index 5), workspace.read_tape_entry returned the full 120 items verbatim!
        step6_reread = next(
            m for m in provider.calls[5].messages if m.get("role") == "tool" and m.get("tool_call_id") == "call_5"
        )
        reread_data = json.loads(step6_reread["content"])
        self.assertFalse(reread_data["truncated"])
        self.assertEqual(len(reread_data["output"]["items"]), 120)

        # Security boundary checks on workspace.read_tape_entry:
        with self.SessionLocal() as db:
            # 1. Refuses assistant_turn (seq=1) so reasoningItems can never be read via tool.
            with self.assertRaises(ValueError):
                workspace_read_tape_entry(
                    ToolContext(
                        db=db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id="conv-offload-e2e",
                        run_id="run-offload-e2e",
                    ),
                    {"seq": 1},
                )
            # 2. Refuses cross-family access to seq=2.
            with self.assertRaises(ValueError):
                workspace_read_tape_entry(
                    ToolContext(
                        db=db,
                        family_id="fam-other-offload",
                        user_id=self.user.id,
                        conversation_id="conv-offload-e2e",
                        run_id="run-offload-e2e",
                    ),
                    {"seq": 2},
                )
            # 3. Refuses cross-run access to seq=2.
            with self.assertRaises(ValueError):
                workspace_read_tape_entry(
                    ToolContext(
                        db=db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id="conv-offload-e2e",
                        run_id="run-other-family",
                    ),
                    {"seq": 2},
                )
            # 4. Supports bounded maxChars truncation AND offset/nextOffset pagination cleanly.
            truncated_read = workspace_read_tape_entry(
                ToolContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-offload-e2e",
                    run_id="run-offload-e2e",
                ),
                {"seq": 2, "maxChars": 300},
            )
            self.assertTrue(truncated_read["truncated"])
            self.assertIsNone(truncated_read["output"])
            self.assertEqual(len(truncated_read["outputExcerpt"]), 300)
            self.assertEqual(truncated_read["offset"], 0)
            self.assertEqual(truncated_read["nextOffset"], 300)

            page2_read = workspace_read_tape_entry(
                ToolContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-offload-e2e",
                    run_id="run-offload-e2e",
                ),
                {"seq": 2, "offset": 300, "maxChars": 300},
            )
            self.assertEqual(page2_read["offset"], 300)
            self.assertEqual(len(page2_read["outputExcerpt"]), 300)
            self.assertNotEqual(truncated_read["outputExcerpt"], page2_read["outputExcerpt"])

            # 5. Refuses non-offloadable tool_result rows (`is_offloadable=False`)!
            non_offload_entry = append_tape_entry(
                db,
                family_id=self.family.id,
                run_id="run-offload-e2e",
                conversation_id="conv-offload-e2e",
                step_index=7,
                entry_type="tool_result",
                role="tool",
                tool_call_id="call_draft_non_offload",
                tool_name="shopping_list.create_draft",
                content_json={"output": {"draft": {"secret": "internal"}}},
                is_offloadable=False,
            )
            db.commit()
            with self.assertRaises(ValueError):
                workspace_read_tape_entry(
                    ToolContext(
                        db=db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id="conv-offload-e2e",
                        run_id="run-offload-e2e",
                    ),
                    {"seq": int(non_offload_entry.seq)},
                )

    def test_cross_turn_summary_compaction_replaces_limit12_and_enforces_audience_isolation(self) -> None:
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-summary-long",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                mode=AiMode.RECOMMENDATION,
                prompt="长期排期对话",
                response="",
                created_by=self.user.id,
            )
            db.add(conv)
            db.flush()

            timeline = AITimelineService(db)
            created_msgs: list[AIMessage] = []
            # Create 18 completed messages (9 turns): exceeds old limit=12 and retain=12 + batch=4!
            for idx in range(1, 10):
                u = timeline.create_message(
                    family_id=self.family.id,
                    conversation_id=conv.id,
                    role="user",
                    content=f"第 {idx} 轮需求：周{idx}想吃清淡家常菜（不放香菜）",
                    status="completed",
                    created_by=self.user.id,
                )
                a = timeline.create_message(
                    family_id=self.family.id,
                    conversation_id=conv.id,
                    role="assistant",
                    content=f"第 {idx} 轮回复：已记录周{idx}清淡方案。",
                    status="completed",
                    created_by=self.user.id,
                )
                assert u.message is not None and a.message is not None
                created_msgs.extend([u.message, a.message])

            # Attach a pending draft to message #7 (index 6) to verify compaction stops before pending drafts
            # AND build_orchestrator_conversation always keeps pending draft messages!
            pending_msg = created_msgs[6]
            pending_draft = AITaskDraft(
                id="draft-keep-pending",
                family_id=self.family.id,
                conversation_id=conv.id,
                message_id=pending_msg.id,
                draft_type="shopping_list",
                schema_version="shopping_list.v1",
                status="pending_confirmation",
                payload={"items": [{"name": "番茄", "quantity": 2, "unit": "个"}]},
                payload_hash="hash-keep-pending",
                idempotency_key="idem-keep-pending",
                preview_summary="待买番茄",
                created_by=self.user.id,
            )
            db.add(pending_draft)
            db.commit()

            # Test fast LLM compaction with FixedChatProviderFactory(fast_provider=...)
            fast_provider = _ScriptedSingleTurn(
                [_text_turn("【核心要点】用户偏好清淡家常菜，不放香菜；前 3 轮已完成周1至周3方案。", model_name="fast-summary-model")],
                model_name="fast-summary-model",
            )
            primary_provider = _ScriptedSingleTurn([], model_name="primary-unused")
            factory = FixedChatProviderFactory(primary_provider, fast_provider=fast_provider)

            summary = maybe_compact_conversation_history(
                db,
                family_id=self.family.id,
                conversation_id=conv.id,
                provider_factory=factory,
            )
            db.commit()

            self.assertIsNotNone(summary)
            assert summary is not None
            self.assertEqual(len(fast_provider.calls), 1)
            self.assertEqual(len(primary_provider.calls), 0)
            self.assertIsNotNone(fast_provider.calls[0].usage_attribution)
            assert fast_provider.calls[0].usage_attribution is not None
            self.assertEqual(fast_provider.calls[0].usage_attribution.family_id, self.family.id)
            self.assertIsNone(fast_provider.calls[0].usage_attribution.actor_user_id)
            self.assertEqual(summary["audienceVisibility"], "private")
            self.assertEqual(summary["model"], "fast-summary-model")
            # Stopped right before message #7 (pending_msg at timeline_position=7) -> compacted 6 messages!
            self.assertEqual(summary["compactedMessageCount"], 6)
            self.assertEqual(summary["lastCompactedTimelinePosition"], created_msgs[5].timeline_position)

            # build_orchestrator_conversation returns all 12 uncompacted messages (including pending_msg!) without limit=12 loss.
            planner_timeline = build_orchestrator_conversation(
                db,
                family_id=self.family.id,
                conversation_id=conv.id,
            )
            self.assertEqual(len(planner_timeline), 12)
            self.assertEqual(planner_timeline[0]["id"], pending_msg.id)

            # ContextAssembler injects `<conversation_summary>` BEFORE recent multi-turn history!
            assembler = ContextAssembler(SkillInjectionManager(build_workspace_skill_registry()))
            skill_ctx = SkillContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv.id,
                run_id="run-ctx-summary",
                conversation=planner_timeline,
                current_message="把周四也安排上",
                tool_executor=ToolExecutor(
                    build_workspace_tool_registry(),
                    ToolContext(
                        db=db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id=conv.id,
                        run_id="run-ctx-summary",
                    ),
                ),
                conversation_summary=validated_conversation_summary(db.get(AIConversation, conv.id)),
            )
            _prefixes, messages, _runtime = assembler.assemble_messages(skill_ctx, [], [])
            self.assertIn("<conversation_summary>", messages[0]["content"])
            self.assertIn("不放香菜", messages[0]["content"])
            self.assertEqual(messages[1]["role"], "assistant")

            # Audience isolation guard: if visibility flips to FAMILY in memory, validated_conversation_summary returns None!
            refreshed = db.get(AIConversation, conv.id)
            assert refreshed is not None
            refreshed.visibility = AIConversationVisibility.FAMILY
            self.assertIsNone(validated_conversation_summary(refreshed))
            refreshed.visibility = AIConversationVisibility.PRIVATE
            db.commit()

        # Visibility API PATCH (PRIVATE -> FAMILY) must clear compacted_summary_json!
        patch_resp = self.client.patch(
            "/api/ai/conversations/conv-summary-long/visibility",
            json={"visibility": "family"},
        )
        self.assertEqual(patch_resp.status_code, 200, patch_resp.text)
        with self.SessionLocal() as db:
            updated_conv = db.get(AIConversation, "conv-summary-long")
            assert updated_conv is not None
            self.assertEqual(updated_conv.visibility, AIConversationVisibility.FAMILY)
            self.assertIsNone(updated_conv.compacted_summary_json)

    def test_summary_compaction_cas_aborts_when_concurrent_writer_advances_baseline(self) -> None:
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-summary-cas",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                mode=AiMode.RECOMMENDATION,
                prompt="并发压缩测试",
                response="",
                created_by=self.user.id,
            )
            db.add(conv)
            db.flush()
            timeline = AITimelineService(db)
            for idx in range(1, 10):
                timeline.create_message(
                    family_id=self.family.id,
                    conversation_id=conv.id,
                    role="user",
                    content=f"消息 {idx}",
                    status="completed",
                    created_by=self.user.id,
                )
                timeline.create_message(
                    family_id=self.family.id,
                    conversation_id=conv.id,
                    role="assistant",
                    content=f"回复 {idx}",
                    status="completed",
                    created_by=self.user.id,
                )
            db.commit()

        session_local = self.SessionLocal

        class _ConcurrentAdvancingProvider(_ScriptedSingleTurn):
            def stream_turn(self, request: SingleTurnRequest):
                # Simulate another compactor committing while this LLM call is in-flight.
                with session_local() as other_db:
                    other_conv = other_db.get(AIConversation, "conv-summary-cas")
                    assert other_conv is not None
                    other_conv.compacted_summary_json = {
                        "version": 1,
                        "audienceVisibility": "private",
                        "summaryText": "并发写入的新摘要",
                        "lastCompactedTimelinePosition": 6,
                        "compactedMessageCount": 6,
                        "estimatedTokens": 20,
                        "model": "other-worker",
                        "updatedAt": "2026-12-03T12:00:00+00:00",
                    }
                    other_db.commit()
                return super().stream_turn(request)

        fast_provider = _ConcurrentAdvancingProvider(
            [_text_turn("旧基线生成的摘要", model_name="fast-stale")],
            model_name="fast-stale",
        )
        factory = FixedChatProviderFactory(_ScriptedSingleTurn([], model_name="primary"), fast_provider=fast_provider)

        with self.SessionLocal() as db:
            result = maybe_compact_conversation_history(
                db,
                family_id=self.family.id,
                conversation_id="conv-summary-cas",
                provider_factory=factory,
                release_db_before_llm=True,
            )
            db.commit()
            self.assertIsNone(result)
            conv_after = db.get(AIConversation, "conv-summary-cas")
            assert conv_after is not None
            self.assertEqual(conv_after.compacted_summary_json["summaryText"], "并发写入的新摘要")

        # Verify summarize_tool_result parses real kitchen.read_planning_snapshot contract
        real_snap_summary = summarize_tool_result(
            "kitchen.read_planning_snapshot",
            {
                "inventory": {"availableCount": 9, "expiringCount": 2, "lowStockCount": 1},
                "pendingShopping": {"pendingCount": 4, "items": []},
            },
        )
        self.assertIn("可用库存 9 条", real_snap_summary)
        self.assertIn("临期项 2 条", real_snap_summary)
        self.assertIn("待买项 4 条", real_snap_summary)
