from __future__ import annotations

from datetime import timedelta

from app.core.enums import AiMode, MembershipStatus, UserRole
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIMessage,
    AIOperation,
    AITaskDraft,
    Food,
    Membership,
    User,
)
from app.services.ai_auto_execution.policy_types import TrustedResolutionSource
from app.services.ai_auto_execution.settings import resolve_effective_authorization
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_operations.commit_coordinator import (
    TRANSIENT_DATABASE_ERROR_CODE,
    DraftCommitCoordinator,
    derive_draft_operation_idempotency_key,
    derive_draft_payload_hash,
)
from app.services.ai_operations.routing import DraftRouteRequest, route_draft
from app.services.ai_operations.status import DRAFT_PENDING_RETRY
from app.services.ai_revert.registry import build_ai_revert_adapter_registry

from ._support import AIAgentInfraTestCase


class AIAutoExecutionPreferenceTestCase(AIAgentInfraTestCase):
    def _create_member(self, db, *, user_id: str, display_name: str, role: UserRole = UserRole.MEMBER) -> tuple[User, Membership]:
        user = User(
            id=user_id,
            username=f"{user_id}_name",
            display_name=display_name,
            email=f"{user_id}@example.com",
        )
        db.add(user)
        membership = Membership(
            family_id=self.family.id,
            user_id=user.id,
            role=role,
            status=MembershipStatus.ACTIVE,
            created_by=self.user.id,
            updated_by=self.user.id,
        )
        db.add(membership)
        db.flush()
        return user, membership

    def test_preference_defaults_enabled_and_toggles_per_member(self) -> None:
        with self.SessionLocal() as db:
            member, member_membership = self._create_member(db, user_id="user-pref-member", display_name="成员A")
            db.commit()
            member_id = member.id
            member_membership_id = member_membership.id

        res_owner_default = self.client.get("/api/ai/auto-execution/preference")
        self.assertEqual(res_owner_default.status_code, 200)
        self.assertTrue(res_owner_default.json()["enabled"])

        res_owner_off = self.client.put(
            "/api/ai/auto-execution/preference",
            json={"enabled": False},
        )
        self.assertEqual(res_owner_off.status_code, 200)
        self.assertFalse(res_owner_off.json()["enabled"])
        self.assertIsNotNone(res_owner_off.json()["updated_at"])

        # Persisted for owner, while other family member stays default-enabled.
        res_owner_check = self.client.get("/api/ai/auto-execution/preference")
        self.assertEqual(res_owner_check.status_code, 200)
        self.assertFalse(res_owner_check.json()["enabled"])

        self.authenticate_as(member_id, member_membership_id)
        res_member_check = self.client.get("/api/ai/auto-execution/preference")
        self.assertEqual(res_member_check.status_code, 200)
        self.assertTrue(res_member_check.json()["enabled"])

        # Re-enabling works cleanly for owner.
        self.authenticate_as(self.user.id, self.membership.id)
        res_owner_on = self.client.put(
            "/api/ai/auto-execution/preference",
            json={"enabled": True},
        )
        self.assertEqual(res_owner_on.status_code, 200)
        self.assertTrue(res_owner_on.json()["enabled"])

    def test_disabled_preference_degrades_low_risk_draft_to_manual_confirmation(self) -> None:
        with self.SessionLocal() as db:
            food = Food(
                id="food-pref-toggle",
                family_id=self.family.id,
                name="番茄炒蛋",
                type="dish",
                favorite=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            conv = AIConversation(
                id="conv-pref-toggle",
                family_id=self.family.id,
                mode=AiMode.FOOD_QA,
                prompt="",
                response="",
                title="开关测试",
                owner_user_id=self.user.id,
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="run-pref-toggle",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="assistant",
                feature_key="chat",
                status="running",
                created_by=self.user.id,
            )
            msg = AIMessage(
                id="msg-pref-toggle",
                family_id=self.family.id,
                conversation_id=conv.id,
                run_id=run.id,
                role="assistant",
                content="",
                parts=[],
                created_by=self.user.id,
            )
            db.add_all([food, conv, run, msg])
            db.commit()

        # Turn OFF preference
        res = self.client.put(
            "/api/ai/auto-execution/preference",
            json={"enabled": False},
        )
        self.assertEqual(res.status_code, 200)

        payload = {
            "draftType": "food_profile",
            "schemaVersion": "food_profile.v1",
            "action": "set_favorite",
            "targetId": "food-pref-toggle",
            "expectedRowVersion": 1,
            "name": "番茄炒蛋",
            "favorite": True,
        }
        evidence = {
            "intentClarity": "explicit_complete",
            "sourceQuotes": [{"fields": ["action", "favorite"], "text": "收藏番茄炒蛋"}],
            "resolutionSources": [
                {
                    "fields": ["targetId"],
                    "kind": "tool_result",
                    "referenceId": "call-food-search",
                    "entityId": "food-pref-toggle",
                    "rowVersion": 1,
                }
            ],
            "defaultedFields": [],
            "ambiguityCodes": [],
        }
        trusted = {
            "call-food-search": TrustedResolutionSource(
                kind="tool_result",
                reference_id="call-food-search",
                family_id=self.family.id,
                entity_versions={"food-pref-toggle": 1},
                entity_values={"food-pref-toggle": {"entity_id": "food-pref-toggle", "text": "番茄炒蛋"}},
            )
        }

        with self.SessionLocal() as db:
            outcome = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id="conv-pref-toggle",
                    message_id="msg-pref-toggle",
                    run_id="run-pref-toggle",
                    draft_type="food_profile",
                    payload=payload,
                    intent_evidence_input=evidence,
                    schema_version="food_profile.v1",
                    tool_name="food.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="收藏番茄炒蛋",
                    trusted_resolution_sources=trusted,
                    continuation={},
                    source_tool_call_id="call-draft-1",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome.status, "waiting_approval")
            self.assertIsNotNone(outcome.approval_id)
            draft = db.get(AITaskDraft, outcome.draft_id)
            assert draft is not None
            self.assertIn("member_auto_execution_disabled", draft.policy_reason_codes or [])
            food_after = db.get(Food, "food-pref-toggle")
            assert food_after is not None
            self.assertFalse(food_after.favorite)

    def test_retry_pending_locked_rejects_when_member_disables_toggle_before_retry(self) -> None:
        now = utcnow()
        with self.SessionLocal() as db:
            food = Food(
                id="food-pref-retry",
                family_id=self.family.id,
                name="青椒肉丝",
                type="dish",
                favorite=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            conv = AIConversation(
                id="conv-pref-retry",
                family_id=self.family.id,
                mode=AiMode.FOOD_QA,
                prompt="",
                response="",
                title="重试开关测试",
                owner_user_id=self.user.id,
                created_by=self.user.id,
            )
            run = AIAgentRun(
                id="run-pref-retry",
                family_id=self.family.id,
                conversation_id=conv.id,
                agent_key="assistant",
                feature_key="chat",
                status="running",
                auto_execution_attempted=True,
                created_by=self.user.id,
            )
            msg = AIMessage(
                id="msg-pref-retry",
                family_id=self.family.id,
                conversation_id=conv.id,
                run_id=run.id,
                role="assistant",
                content="",
                parts=[],
                created_by=self.user.id,
            )
            payload = {
                "draftType": "food_profile",
                "schemaVersion": "food_profile.v1",
                "action": "set_favorite",
                "targetId": "food-pref-retry",
                "expectedRowVersion": 1,
                "name": "青椒肉丝",
                "favorite": True,
            }
            payload_hash = derive_draft_payload_hash(payload)
            draft = AITaskDraft(
                id="draft-pref-retry",
                family_id=self.family.id,
                conversation_id=conv.id,
                message_id=msg.id,
                source_run_id=run.id,
                draft_type="food_profile",
                schema_version="food_profile.v1",
                status=DRAFT_PENDING_RETRY,
                execution_route="policy_auto",
                policy_key="food.set_favorite",
                policy_version="food.set_favorite.v1",
                policy_reason_codes=[],
                payload=payload,
                payload_hash=payload_hash,
                idempotency_key="draft-route:pref-retry",
                version=1,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            op = AIOperation(
                id="op-pref-retry",
                family_id=self.family.id,
                draft_id=draft.id,
                run_id=run.id,
                operation_type="food_profile",
                status="failed",
                execution_mode="policy_auto",
                actor_user_id=self.user.id,
                authorization_source="catalog_default",
                authorization_snapshot_json={
                    "source": "catalog_default",
                    "action_key": "food.set_favorite",
                    "catalog_version": "auto-execution.v1",
                    "policy_version": "food.set_favorite.v1",
                },
                policy_key="food.set_favorite",
                policy_version="food.set_favorite.v1",
                policy_reason_codes=[],
                committed_payload_json=payload,
                idempotency_key=derive_draft_operation_idempotency_key(draft.id, draft.version),
                error_code=TRANSIENT_DATABASE_ERROR_CODE,
            )
            run.auto_operation_id = op.id
            db.add_all([food, conv, run, msg, draft, op])
            db.commit()

        # Disable preference before retry
        res = self.client.put(
            "/api/ai/auto-execution/preference",
            json={"enabled": False},
        )
        self.assertEqual(res.status_code, 200)

        with self.SessionLocal() as db:
            auth = resolve_effective_authorization(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                action_key="food.set_favorite",
                policy_version="food.set_favorite.v1",
            )
            self.assertFalse(auth.enabled)
            self.assertEqual(auth.reason_codes, ("member_auto_execution_disabled",))

            locked_run = db.get(AIAgentRun, "run-pref-retry")
            locked_draft = db.get(AITaskDraft, "draft-pref-retry")
            assert locked_run is not None and locked_draft is not None
            with self.assertRaises(AIConflictError) as ctx:
                DraftCommitCoordinator.retry_pending_locked(
                    db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    locked_run=locked_run,
                    locked_draft=locked_draft,
                    expected_payload_hash=locked_draft.payload_hash,
                    now=now + timedelta(seconds=10),
                )
            self.assertIn("授权已变化", str(ctx.exception))
