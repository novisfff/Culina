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

    def test_broker_savepoint_commit_and_rollback_isolation(self) -> None:
        async def _scenario() -> None:
            broker = get_conversation_event_broker()
            with self.SessionLocal() as db:
                conv = AIConversation(
                    id="conv-broker-sp",
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    mode=AiMode.RECOMMENDATION,
                    prompt="测试",
                    response="",
                    title="SAVEPOINT 测试",
                    visibility=AIConversationVisibility.FAMILY,
                    created_by=self.user.id,
                )
                db.add(conv)
                db.commit()

                with broker.subscribe(family_id=self.family.id, conversation_id=conv.id) as wakeup:
                    # 1. Outer tx + committed nested SAVEPOINT must NOT wake before outer commit
                    with db.begin_nested():
                        AITimelineService(db).create_message(
                            family_id=self.family.id,
                            conversation_id=conv.id,
                            role="assistant",
                            content="savepoint committed",
                            created_by=self.user.id,
                        )
                    await asyncio.sleep(0.02)
                    self.assertFalse(wakeup.is_set())

                    # 2. Rolled-back sibling SAVEPOINT must NOT erase prior committed SAVEPOINT events
                    try:
                        with db.begin_nested():
                            AITimelineService(db).create_message(
                                family_id=self.family.id,
                                conversation_id=conv.id,
                                role="assistant",
                                content="savepoint rolled back",
                                created_by=self.user.id,
                            )
                            raise RuntimeError("abort savepoint")
                    except RuntimeError:
                        pass
                    await asyncio.sleep(0.02)
                    self.assertFalse(wakeup.is_set())

                    # 3. Root commit publishes promoted SAVEPOINT event immediately
                    db.commit()
                    await asyncio.wait_for(wakeup.wait(), timeout=1.0)
                    self.assertTrue(wakeup.is_set())

        asyncio.run(_scenario())

    def test_live_tail_sse_multi_run_small_limit_drains_all_pages_and_revoked_membership_returns_401(self) -> None:
        from app.core.enums import MembershipStatus
        from app.models.domain import Membership

        with self.SessionLocal() as db:
            conv = AIConversation(
                id="conv-multi-run-sse",
                family_id=self.family.id,
                owner_user_id=self.user.id,
                mode=AiMode.RECOMMENDATION,
                prompt="多轮测试",
                response="",
                title="多轮 SSE",
                visibility=AIConversationVisibility.FAMILY,
                created_by=self.user.id,
            )
            run1 = AIAgentRun(
                id="run-multi-1",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="orchestrator",
                feature_key="ai_workspace_chat",
                status="completed",
                created_by=self.user.id,
            )
            run2 = AIAgentRun(
                id="run-multi-2",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="orchestrator",
                feature_key="ai_workspace_chat",
                status="completed",
                created_by=self.user.id,
            )
            db.add_all([conv, run1, run2])
            db.commit()

            tl = AITimelineService(db)
            m1 = tl.create_message(
                family_id=self.family.id,
                conversation_id=conv.id,
                role="assistant",
                content="第一轮",
                run_id=run1.id,
                status="running",
                created_by=self.user.id,
            ).message
            assert m1 is not None
            tl.terminal(
                family_id=self.family.id,
                conversation_id=conv.id,
                message_id=m1.id,
                run_id=run1.id,
                status="completed",
                created_by=self.user.id,
            )
            m2 = tl.create_message(
                family_id=self.family.id,
                conversation_id=conv.id,
                role="assistant",
                content="第二轮内容",
                run_id=run2.id,
                status="running",
                created_by=self.user.id,
            ).message
            assert m2 is not None
            tl.terminal(
                family_id=self.family.id,
                conversation_id=conv.id,
                message_id=m2.id,
                run_id=run2.id,
                status="completed",
                created_by=self.user.id,
            )
            db.commit()

        # Page size = 2: Run 1 ends with is_terminal=True on seq 2, MUST still drain page 2 (Run 2)!
        resp = self.client.get("/api/ai/conversations/conv-multi-run-sse/events/stream?after_sequence=0&limit=2&follow=true")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("第一轮", resp.text)
        self.assertIn("第二轮内容", resp.text)
        self.assertEqual(resp.text.count("event: timeline"), 4)

        # Revoke active membership -> SSE MUST terminate with 401 error event
        with self.SessionLocal() as db:
            mem = db.get(Membership, self.membership.id)
            assert mem is not None
            mem.status = MembershipStatus.INVITED
            db.commit()
        try:
            revoked_resp = self.client.get(
                "/api/ai/conversations/conv-multi-run-sse/events/stream?after_sequence=0&follow=true"
            )
            self.assertEqual(revoked_resp.status_code, 200)
            self.assertIn("event: error", revoked_resp.text)
            self.assertIn('"status": 401', revoked_resp.text)
        finally:
            with self.SessionLocal() as db:
                mem = db.get(Membership, self.membership.id)
                assert mem is not None
                mem.status = MembershipStatus.ACTIVE
                db.commit()
