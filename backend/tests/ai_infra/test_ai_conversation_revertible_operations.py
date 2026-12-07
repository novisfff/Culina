from __future__ import annotations

from datetime import timedelta

from app.core.enums import AIConversationVisibility, AiMode, MembershipStatus, UserRole
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIMessage,
    AIOperation,
    AIRunChangeset,
    AITaskDraft,
    Membership,
    User,
)

from ._support import AIAgentInfraTestCase


class AIConversationRevertibleOperationsTestCase(AIAgentInfraTestCase):
    def _create_member(self, db, *, user_id: str, display_name: str) -> tuple[User, Membership]:
        user = User(
            id=user_id,
            username=f"{user_id}_u",
            display_name=display_name,
            email=f"{user_id}@example.com",
        )
        db.add(user)
        membership = Membership(
            family_id=self.family.id,
            user_id=user.id,
            role=UserRole.MEMBER,
            status=MembershipStatus.ACTIVE,
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(membership)
        db.flush()
        return user, membership

    def _seed_operation(
        self,
        db,
        *,
        suffix: str,
        conv_id: str,
        actor_user_id: str,
        adapter_key: str = "food.favorite.v1",
        revert_context: dict | None = None,
        draft_type: str = "food_profile",
        payload: dict | None = None,
        status: str = "completed",
        revert_blocked_code: str | None = None,
        revertible_until=None,
        completed_at=None,
        changeset_id: str | None = None,
        changeset_seq: int | None = None,
        execution_mode: str = "policy_auto",
        cache_scopes: list[str] | None = None,
    ) -> AIOperation:
        now = utcnow()
        run = AIAgentRun(
            id=f"run-revbar-{suffix}",
            family_id=self.family.id,
            conversation_id=conv_id,
            agent_key="assistant",
            feature_key="chat",
            status="completed",
            created_by=actor_user_id,
        )
        msg = AIMessage(
            id=f"msg-revbar-{suffix}",
            family_id=self.family.id,
            conversation_id=conv_id,
            run_id=run.id,
            role="assistant",
            content="",
            parts=[],
            created_by=actor_user_id,
        )
        draft = AITaskDraft(
            id=f"draft-revbar-{suffix}",
            family_id=self.family.id,
            conversation_id=conv_id,
            message_id=msg.id,
            source_run_id=run.id,
            changeset_id=changeset_id,
            changeset_seq=changeset_seq,
            draft_type=draft_type,
            schema_version=f"{draft_type}.v1",
            status="executed",
            execution_route="policy_auto" if execution_mode == "policy_auto" else "manual_confirmation",
            payload=payload or {"name": "番茄炒蛋", "favorite": True},
            payload_hash=f"hash-revbar-{suffix}",
            idempotency_key=f"draft-revbar-key-{suffix}",
            version=1,
            created_by=actor_user_id,
            updated_by=actor_user_id,
        )
        op = AIOperation(
            id=f"op-revbar-{suffix}",
            family_id=self.family.id,
            draft_id=draft.id,
            run_id=run.id,
            operation_type=draft_type,
            status=status,
            execution_mode=execution_mode,
            actor_user_id=actor_user_id,
            authorization_source="catalog_default",
            authorization_snapshot_json={"source": "catalog_default"},
            committed_payload_json=payload or {"name": "番茄炒蛋", "favorite": True},
            result_json={"cache_scopes": cache_scopes or ["food", "ai_conversation"]},
            idempotency_key=f"op-revbar-key-{suffix}",
            revert_adapter_key=adapter_key,
            revert_context_json=revert_context if revert_context is not None else {"schema_version": 1, "food_id": "f1"},
            revert_blocked_code=revert_blocked_code,
            revertible_until=revertible_until if revertible_until is not None else now + timedelta(minutes=45),
            completed_at=completed_at if completed_at is not None else now - timedelta(minutes=1),
        )
        db.add_all([run, msg, draft, op])
        db.flush()
        return op

    def test_conversation_scoping_privacy_and_changeset_grouping(self) -> None:
        now = utcnow()
        with self.SessionLocal() as db:
            member, member_membership = self._create_member(db, user_id="user-revbar-member", display_name="成员小李")
            member_id = member.id
            member_membership_id = member_membership.id

            # Shared family conversation
            conv_shared = AIConversation(
                id="conv-revbar-shared",
                family_id=self.family.id,
                mode=AiMode.FOOD_QA,
                prompt="",
                response="",
                title="共享会话",
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.FAMILY,
                created_by=self.user.id,
            )
            # Another conversation in same family (must NOT leak into conv_shared!)
            conv_other = AIConversation(
                id="conv-revbar-other",
                family_id=self.family.id,
                mode=AiMode.FOOD_QA,
                prompt="",
                response="",
                title="另一个会话",
                owner_user_id=self.user.id,
                visibility=AIConversationVisibility.PRIVATE,
                created_by=self.user.id,
            )
            db.add_all([conv_shared, conv_other])
            db.flush()

            # 1. Owner's active op in shared conv
            self._seed_operation(
                db,
                suffix="owner-ok",
                conv_id=conv_shared.id,
                actor_user_id=self.user.id,
                completed_at=now - timedelta(minutes=2),
            )
            # 2. Member's active op in shared conv (visible to Member + Owner)
            self._seed_operation(
                db,
                suffix="member-ok",
                conv_id=conv_shared.id,
                actor_user_id=member_id,
                adapter_key="shopping_list.safe_write.v1",
                draft_type="shopping_list",
                payload={"items": [{"title": "牛奶"}]},
                cache_scopes=["shopping_list", "ai_conversation"],
                completed_at=now - timedelta(minutes=1),
            )
            # 3. Member's private family_memory op (visible ONLY to Member as "个人记忆", NEVER to Owner!)
            self._seed_operation(
                db,
                suffix="member-priv-mem",
                conv_id=conv_shared.id,
                actor_user_id=member_id,
                adapter_key="family_memory.v1",
                draft_type="family_memory",
                payload={"scope": "member", "content": "绝密个人偏好"},
                revert_context={
                    "schema_version": 1,
                    "action": "create",
                    "memory_id": "mem-priv-1",
                    "scope": "member",
                    "subject_user_id": member_id,
                    "after_row_version": 1,
                    "superseded": [],
                },
                cache_scopes=["family_memories", "ai_conversation"],
                execution_mode="manual_approval",
                completed_at=now - timedelta(seconds=30),
            )
            # 4. Expired op (must NOT appear)
            self._seed_operation(
                db,
                suffix="expired",
                conv_id=conv_shared.id,
                actor_user_id=self.user.id,
                revertible_until=now - timedelta(seconds=10),
            )
            # 5. Blocked op (must NOT appear)
            self._seed_operation(
                db,
                suffix="blocked",
                conv_id=conv_shared.id,
                actor_user_id=self.user.id,
                revert_blocked_code="revert_target_changed",
            )
            # 6. Op in OTHER conversation (must NOT leak into conv_shared!)
            self._seed_operation(
                db,
                suffix="other-conv",
                conv_id=conv_other.id,
                actor_user_id=self.user.id,
            )
            # 7. Committed changeset with 2 revertible children -> aggregated as ONE high_impact item!
            cs_run = AIAgentRun(
                id="run-revbar-cs",
                family_id=self.family.id,
                conversation_id=conv_shared.id,
                agent_key="assistant",
                feature_key="chat",
                status="completed",
                created_by=self.user.id,
            )
            db.add(cs_run)
            db.flush()
            cs = AIRunChangeset(
                id="cs-revbar-ok",
                family_id=self.family.id,
                conversation_id=conv_shared.id,
                run_id=cs_run.id,
                title="周末餐食与采购方案",
                summary="安排晚餐并加购",
                status="committed",
                idempotency_key="cs-revbar-key-ok",
            )
            db.add(cs)
            db.flush()
            self._seed_operation(
                db,
                suffix="cs-child-1",
                conv_id=conv_shared.id,
                actor_user_id=self.user.id,
                changeset_id=cs.id,
                changeset_seq=1,
                adapter_key="meal_plan.simple_create.v1",
                draft_type="meal_plan",
                revert_context={
                    "schema_version": 1,
                    "items": [{"food_plan_item_id": "plan-item-cs-1"}],
                },
                execution_mode="manual_approval",
                cache_scopes=["meal_plan", "ai_conversation"],
                revertible_until=now + timedelta(minutes=30),
                completed_at=now - timedelta(seconds=10),
            )
            self._seed_operation(
                db,
                suffix="cs-child-2",
                conv_id=conv_shared.id,
                actor_user_id=self.user.id,
                changeset_id=cs.id,
                changeset_seq=2,
                adapter_key="shopping_list.safe_write.v1",
                draft_type="shopping_list",
                revert_context={
                    "schema_version": 1,
                    "mode": "add",
                    "items": [{"shopping_item_id": "shop-item-cs-2"}],
                },
                execution_mode="manual_approval",
                cache_scopes=["shopping_list", "ai_conversation"],
                revertible_until=now + timedelta(minutes=40),
                completed_at=now - timedelta(seconds=5),
            )
            # Partial-selection cancelled child draft without AIOperation MUST NOT hide the changeset
            db.add(
                AITaskDraft(
                    id="draft-revbar-cs-child-cancelled",
                    family_id=self.family.id,
                    conversation_id=conv_shared.id,
                    source_run_id=cs_run.id,
                    draft_type="shopping_list",
                    schema_version="shopping_list.v1",
                    status="cancelled",
                    version=1,
                    payload={},
                    payload_hash="hash-revbar-cs-child-cancelled",
                    idempotency_key="draft-revbar-key-cs-child-cancelled",
                    changeset_id=cs.id,
                    changeset_seq=3,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            # 8. Changeset where 1 child is blocked -> whole changeset MUST be omitted!
            cs_blocked = AIRunChangeset(
                id="cs-revbar-blocked",
                family_id=self.family.id,
                conversation_id=conv_shared.id,
                run_id=cs_run.id,
                title="已阻塞组合方案",
                status="committed",
                idempotency_key="cs-revbar-key-blocked",
            )
            db.add(cs_blocked)
            db.flush()
            self._seed_operation(
                db,
                suffix="cs-blk-1",
                conv_id=conv_shared.id,
                actor_user_id=self.user.id,
                changeset_id=cs_blocked.id,
                changeset_seq=1,
            )
            self._seed_operation(
                db,
                suffix="cs-blk-2",
                conv_id=conv_shared.id,
                actor_user_id=self.user.id,
                changeset_id=cs_blocked.id,
                changeset_seq=2,
                revert_blocked_code="revert_target_changed",
            )
            # 9. Changeset with overlapping revert targets -> MUST be omitted (matches revert_changeset)!
            cs_overlap = AIRunChangeset(
                id="cs-revbar-overlap",
                family_id=self.family.id,
                conversation_id=conv_shared.id,
                run_id=cs_run.id,
                title="重叠目标组合方案",
                status="committed",
                idempotency_key="cs-revbar-key-overlap",
            )
            db.add(cs_overlap)
            db.flush()
            self._seed_operation(
                db,
                suffix="cs-ovl-1",
                conv_id=conv_shared.id,
                actor_user_id=self.user.id,
                changeset_id=cs_overlap.id,
                changeset_seq=1,
                adapter_key="shopping_list.safe_write.v1",
                draft_type="shopping_list",
                revert_context={
                    "schema_version": 1,
                    "mode": "update",
                    "items": [{"shopping_item_id": "shop-shared-overlap"}],
                },
            )
            self._seed_operation(
                db,
                suffix="cs-ovl-2",
                conv_id=conv_shared.id,
                actor_user_id=self.user.id,
                changeset_id=cs_overlap.id,
                changeset_seq=2,
                adapter_key="shopping_list.safe_write.v1",
                draft_type="shopping_list",
                revert_context={
                    "schema_version": 1,
                    "mode": "update",
                    "items": [{"shopping_item_id": "shop-shared-overlap"}],
                },
            )
            db.commit()

        # Owner view of shared conversation:
        # Sees: cs-revbar-ok (1 grouped changeset), member-ok, owner-ok (total 3)
        # Must NOT see: member-priv-mem, expired, blocked, other-conv, cs-revbar-blocked
        owner_res = self.client.get(
            "/api/ai/conversations/conv-revbar-shared/revertible-operations",
        )
        self.assertEqual(owner_res.status_code, 200)
        owner_items = owner_res.json()["items"]
        self.assertEqual(len(owner_items), 3)
        self.assertEqual(owner_items[0]["kind"], "changeset")
        self.assertEqual(owner_items[0]["changeset_id"], "cs-revbar-ok")
        self.assertEqual(owner_items[0]["item_count"], 2)
        self.assertTrue(owner_items[0]["high_impact"])
        self.assertEqual(owner_items[0]["title"], "周末餐食与采购方案")
        owner_op_ids = {item["operation_id"] for item in owner_items}
        self.assertIn("op-revbar-owner-ok", owner_op_ids)
        self.assertIn("op-revbar-member-ok", owner_op_ids)
        self.assertNotIn("op-revbar-member-priv-mem", owner_op_ids)
        self.assertNotIn("op-revbar-other-conv", owner_op_ids)
        self.assertNotIn("绝密个人偏好", str(owner_items))

        # Member view of shared conversation:
        # Sees ONLY own 2 ops (member-priv-mem anonymized as "个人记忆" + member-ok); does NOT see owner's ops or changeset
        self.authenticate_as(member_id, member_membership_id)
        member_res = self.client.get(
            "/api/ai/conversations/conv-revbar-shared/revertible-operations",
        )
        self.assertEqual(member_res.status_code, 200)
        member_items = member_res.json()["items"]
        self.assertEqual(len(member_items), 2)
        self.assertEqual(member_items[0]["operation_id"], "op-revbar-member-priv-mem")
        self.assertEqual(member_items[0]["title"], "个人记忆")
        self.assertNotIn("绝密个人偏好", str(member_items))
        self.assertEqual(member_items[1]["operation_id"], "op-revbar-member-ok")

        # Member accessing Owner's PRIVATE conversation MUST get 404
        member_priv_res = self.client.get(
            "/api/ai/conversations/conv-revbar-other/revertible-operations",
        )
        self.assertEqual(member_priv_res.status_code, 404)
