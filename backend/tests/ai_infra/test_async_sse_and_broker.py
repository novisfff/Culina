from __future__ import annotations

import asyncio
from threading import Thread
import time

from app.core.enums import AIConversationVisibility, AiMode
from app.models.domain import AIAgentRun, AIConversation
from app.services.ai_event_broker import get_conversation_event_broker
from app.services.ai_timeline import AITimelineService
from tests.ai_infra._support import AIAgentInfraTestCase


class AsyncSSEAndBrokerTestCase(AIAgentInfraTestCase):
    def test_broker_notifies_only_after_commit_and_never_on_rollback(self) -> None:
        async def _scenario() -> None:
            broker = get_conversation_event_broker()
            with self.SessionLocal() as db:
                conv = AIConversation(
                    id="conv-broker-commit",
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    mode=AiMode.RECOMMENDATION,
                    prompt="测试",
                    response="",
                    title="Broker 测试",
                    visibility=AIConversationVisibility.FAMILY,
                    created_by=self.user.id,
                )
                db.add(conv)
                db.commit()

                with broker.subscribe(family_id=self.family.id, conversation_id=conv.id) as wakeup:
                    # 1. Rolled-back timeline mutation MUST NOT wake subscribers
                    AITimelineService(db).create_message(
                        family_id=self.family.id,
                        conversation_id=conv.id,
                        role="assistant",
                        content="不应推送",
                        created_by=self.user.id,
                    )
                    db.rollback()
                    await asyncio.sleep(0.02)
                    self.assertFalse(wakeup.is_set())

                    # 2. Committed timeline mutation MUST wake subscribers immediately
                    AITimelineService(db).create_message(
                        family_id=self.family.id,
                        conversation_id=conv.id,
                        role="assistant",
                        content="已提交推送",
                        created_by=self.user.id,
                    )
                    db.commit()
                    await asyncio.wait_for(wakeup.wait(), timeout=1.0)
                    self.assertTrue(wakeup.is_set())

            self.assertEqual(broker.subscriber_count(family_id=self.family.id, conversation_id="conv-broker-commit"), 0)

        asyncio.run(_scenario())

    def test_live_tail_sse_streams_incremental_events_until_terminal_and_enforces_access(self) -> None:
        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-live-sse",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                mode=AiMode.RECOMMENDATION,
                prompt="今晚吃什么",
                response="",
                title="Live Tail 会话",
                visibility=AIConversationVisibility.FAMILY,
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="run-live-sse",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="orchestrator",
                feature_key="ai_workspace_chat",
                status="running",
                created_by=self.user.id,
            )
            db.add_all([conv, run])
            db.commit()

            msg = AITimelineService(db).create_message(
                family_id=self.family.id,
                conversation_id=conv.id,
                role="assistant",
                content="",
                parts=[],
                run_id=run.id,
                status="running",
                created_by=self.user.id,
            ).message
            assert msg is not None
            msg_id = msg.id
            db.commit()

        # Background producer commits a live part and then terminal while SSE is tailing
        def _producer() -> None:
            time.sleep(0.15)
            with self.SessionLocal() as prod_db:
                AITimelineService(prod_db).append_part(
                    family_id=self.family.id,
                    conversation_id="conv-live-sse",
                    message_id=msg_id,
                    run_id="run-live-sse",
                    part={"id": "p-live-1", "type": "text", "text": "实时到达的增量"},
                    created_by=self.user.id,
                )
                prod_db.commit()
            time.sleep(0.1)
            with self.SessionLocal() as prod_db:
                AITimelineService(prod_db).terminal(
                    family_id=self.family.id,
                    conversation_id="conv-live-sse",
                    message_id=msg_id,
                    run_id="run-live-sse",
                    status="completed",
                    created_by=self.user.id,
                )
                run_row = prod_db.get(AIAgentRun, "run-live-sse")
                assert run_row is not None
                run_row.status = "completed"
                prod_db.commit()

        producer = Thread(target=_producer, daemon=True)
        producer.start()
        try:
            response = self.client.get("/api/ai/conversations/conv-live-sse/events/stream?after_sequence=0&follow=true")
            self.assertEqual(response.status_code, 200)
            body = response.text
            self.assertIn("event: timeline", body)
            self.assertIn("实时到达的增量", body)
            self.assertIn('"is_terminal": true', body)
        finally:
            producer.join(timeout=3)

        # Replay-only (follow=false) after completion respects after_sequence and closes immediately
        replay_resp = self.client.get("/api/ai/conversations/conv-live-sse/events/stream?after_sequence=1&follow=false")
        self.assertEqual(replay_resp.status_code, 200)
        self.assertIn("实时到达的增量", replay_resp.text)

        # Missing / unauthorized conversation yields 404 SSE error event cleanly
        denied_resp = self.client.get("/api/ai/conversations/conv-does-not-exist/events/stream")
        self.assertEqual(denied_resp.status_code, 200)
        self.assertIn("event: error", denied_resp.text)
        self.assertIn('"status": 404', denied_resp.text)
