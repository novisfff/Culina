from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app.core.enums import (
    AiMode,
    FoodType,
    IngredientQuantityTrackingMode,
    MembershipStatus,
    UserRole,
)
from app.core.utils import utcnow
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIMessage,
    AIOperation,
    Food,
    Ingredient,
    MealLog,
    Membership,
    ShoppingListItem,
    User,
)
from app.services.ai_auto_execution.intent_evidence import trusted_sources_from_tool_output
from app.services.ai_operations.routing import DraftRouteRequest, route_draft
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.registry import build_ai_revert_adapter_registry
from app.services.clock import today_for_family

from ._support import AIAgentInfraTestCase


class AIPr3ScenariosTestCase(AIAgentInfraTestCase):
    def _seed_conversation_and_run(self, db, *, suffix: str) -> tuple[str, str, str]:
        conv = AIConversation(
            id=f"conv-pr3-{suffix}",
            family_id=self.family.id,
            mode=AiMode.FOOD_QA,
            prompt="",
            response="",
            title=f"PR3 {suffix}",
            owner_user_id=self.user.id,
            created_by=self.user.id,
        )
        run = AIAgentRun(
            id=f"run-pr3-{suffix}",
            family_id=self.family.id,
            conversation_id=conv.id,
            agent_key="assistant",
            feature_key="chat",
            status="running",
            created_by=self.user.id,
        )
        msg = AIMessage(
            id=f"msg-pr3-{suffix}",
            family_id=self.family.id,
            conversation_id=conv.id,
            run_id=run.id,
            role="assistant",
            content="",
            parts=[],
            created_by=self.user.id,
        )
        db.add_all([conv, run, msg])
        db.flush()
        return conv.id, run.id, msg.id

    def test_simple_meal_multi_participant_auto_executes_and_reverts_and_guards_unmentioned(self) -> None:
        today_str = today_for_family(self.family.id).isoformat()
        with self.SessionLocal() as db:
            mom = User(
                id="user-pr3-mom",
                username="pr3_mom",
                display_name="妈妈",
                email="mom@example.com",
            )
            db.add(mom)
            db.add(
                Membership(
                    family_id=self.family.id,
                    user_id=mom.id,
                    role=UserRole.MEMBER,
                    status=MembershipStatus.ACTIVE,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            food = Food(
                id="food-pr3-egg",
                family_id=self.family.id,
                name="番茄炒蛋",
                type=FoodType.SELF_MADE,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            conv_id, run_id, msg_id = self._seed_conversation_and_run(db, suffix="meal-ok")
            db.commit()

        trusted_family = trusted_sources_from_tool_output(
            tool_name="family.read_context",
            tool_call_id="call-family-ctx",
            family_id=self.family.id,
            output={
                "familyId": self.family.id,
                "name": self.family.name,
                "location": "",
                "preferences": [],
                "avoidances": [],
                "effectivePreferences": [],
                "effectiveAvoidances": [],
                "members": [
                    {"id": "m1", "familyId": self.family.id, "userId": self.user.id, "displayName": "我", "role": "owner", "foodPreferences": [], "foodAvoidances": []},
                    {"id": "m2", "familyId": self.family.id, "userId": "user-pr3-mom", "displayName": "妈妈", "role": "member", "foodPreferences": [], "foodAvoidances": []},
                ],
            },
        )
        trusted_food = trusted_sources_from_tool_output(
            tool_name="catalog.resolve",
            tool_call_id="call-resolve-food",
            family_id=self.family.id,
            output={
                "kind": "food",
                "results": [
                    {
                        "index": 0,
                        "name": "番茄炒蛋",
                        "status": "exact",
                        "candidates": [{"id": "food-pr3-egg", "name": "番茄炒蛋", "matchType": "exact", "rowVersion": 1}],
                    }
                ],
            },
        )
        trusted = {**trusted_family, **trusted_food}
        payload = {
            "draftType": "meal_log",
            "schemaVersion": "meal_log.v1",
            "date": today_str,
            "mealType": "lunch",
            "participantUserIds": [self.user.id, "user-pr3-mom"],
            "foods": [
                {
                    "foodId": "food-pr3-egg",
                    "name": "番茄炒蛋",
                    "foodType": "selfMade",
                    "servings": 1,
                    "note": "",
                    "rating": None,
                    "deductStock": False,
                }
            ],
            "notes": "",
            "mood": "",
            "mediaIds": [],
            "planItemId": None,
            "expectedPlanItemRowVersion": None,
        }
        evidence = {
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["action", "date", "mealType", "foods[0].servings"], "text": "我和妈妈今天中午吃了1份番茄炒蛋，帮我记一下"}
            ],
            "resolutionSources": [
                {"fields": ["foods[0].foodId"], "kind": "tool_result", "referenceId": "call-resolve-food", "entityId": "food-pr3-egg", "rowVersion": 1},
                {"fields": ["participantUserIds[1]"], "kind": "tool_result", "referenceId": "call-family-ctx", "entityId": "user-pr3-mom"},
            ],
            "defaultedFields": [],
            "ambiguityCodes": [],
        }

        with self.SessionLocal() as db:
            outcome = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv_id,
                    message_id=msg_id,
                    run_id=run_id,
                    draft_type="meal_log",
                    payload=payload,
                    intent_evidence_input=evidence,
                    schema_version="meal_log.v1",
                    tool_name="meal_log.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="我和妈妈今天中午吃了1份番茄炒蛋，帮我记一下",
                    trusted_resolution_sources=trusted,
                    continuation={},
                    source_tool_call_id="call-draft-meal-1",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome.status, "auto_executed")
            assert outcome.operation_id is not None
            meal = db.scalar(select(MealLog).where(MealLog.family_id == self.family.id))
            assert meal is not None
            self.assertEqual(sorted(meal.participant_user_ids), sorted([self.user.id, "user-pr3-mom"]))

            # 1-hour revert cleans up the multi-participant meal cleanly
            revert_res = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                actor_role=UserRole.OWNER,
                operation_id=outcome.operation_id,
                client_request_id="req-revert-multi-meal",
                now=utcnow() + timedelta(minutes=5),
            )
            db.commit()
            self.assertEqual(revert_res.projection.result_status, "reverted")
            self.assertIsNone(db.scalar(select(MealLog).where(MealLog.family_id == self.family.id)))

        # Unmentioned participant MUST degrade to manual confirmation!
        with self.SessionLocal() as db:
            conv2, run2, msg2 = self._seed_conversation_and_run(db, suffix="meal-unmentioned")
            db.commit()
            outcome_unmentioned = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv2,
                    message_id=msg2,
                    run_id=run2,
                    draft_type="meal_log",
                    payload=payload,
                    intent_evidence_input={
                        **evidence,
                        "sourceQuotes": [
                            {"fields": ["action", "date", "mealType", "foods[0].servings"], "text": "今天中午吃了1份番茄炒蛋，帮我记一下"}
                        ],
                    },
                    schema_version="meal_log.v1",
                    tool_name="meal_log.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="今天中午吃了1份番茄炒蛋，帮我记一下",
                    trusted_resolution_sources=trusted,
                    continuation={},
                    source_tool_call_id="call-draft-meal-2",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome_unmentioned.status, "waiting_approval")

        # Explicitly excluded participant ("妈妈没吃") MUST degrade to manual confirmation!
        with self.SessionLocal() as db:
            conv3, run3, msg3 = self._seed_conversation_and_run(db, suffix="meal-excluded")
            db.commit()
            outcome_excluded = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv3,
                    message_id=msg3,
                    run_id=run3,
                    draft_type="meal_log",
                    payload=payload,
                    intent_evidence_input={
                        **evidence,
                        "sourceQuotes": [
                            {"fields": ["action", "date", "mealType", "foods[0].servings"], "text": "今天中午吃了1份番茄炒蛋，帮我记一下"}
                        ],
                    },
                    schema_version="meal_log.v1",
                    tool_name="meal_log.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="妈妈没吃，今天中午吃了1份番茄炒蛋，帮我记一下",
                    trusted_resolution_sources=trusted,
                    continuation={},
                    source_tool_call_id="call-draft-meal-3",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome_excluded.status, "waiting_approval")

    def test_shopping_free_text_create_requires_missing_provenance_and_reverts(self) -> None:
        with self.SessionLocal() as db:
            ing = Ingredient(
                id="ing-pr3-milk",
                family_id=self.family.id,
                name="牛奶",
                default_unit="盒",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(ing)
            conv_id, run_id, msg_id = self._seed_conversation_and_run(db, suffix="shop-free-ok")
            db.commit()

        trusted_missing = trusted_sources_from_tool_output(
            tool_name="catalog.resolve",
            tool_call_id="call-resolve-purch",
            family_id=self.family.id,
            output={
                "kind": "purchasable",
                "results": [
                    {"index": 0, "name": "厨房纸", "status": "missing", "candidates": []},
                ],
            },
        )
        payload = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list.v1",
            "sourceDraftId": None,
            "items": [
                {
                    "title": "厨房纸",
                    "quantity": 2,
                    "unit": "卷",
                    "ingredient_id": None,
                    "food_id": None,
                    "quantity_mode": "track_quantity",
                    "display_label": None,
                    "reason": "",
                }
            ],
        }
        evidence = {
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["action", "items[0].title", "items[0].quantity", "items[0].unit"], "text": "帮我买2卷厨房纸"}
            ],
            "resolutionSources": [],
            "defaultedFields": [],
            "ambiguityCodes": [],
        }

        with self.SessionLocal() as db:
            outcome = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv_id,
                    message_id=msg_id,
                    run_id=run_id,
                    draft_type="shopping_list",
                    payload=payload,
                    intent_evidence_input=evidence,
                    schema_version="shopping_list.v1",
                    tool_name="shopping.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="帮我买2卷厨房纸",
                    trusted_resolution_sources=trusted_missing,
                    continuation={},
                    source_tool_call_id="call-draft-free-1",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome.status, "auto_executed")
            assert outcome.operation_id is not None
            item = db.scalar(select(ShoppingListItem).where(ShoppingListItem.family_id == self.family.id))
            assert item is not None
            self.assertEqual(item.title, "厨房纸")
            self.assertIsNone(item.ingredient_id)
            self.assertEqual(Decimal(str(item.quantity)), Decimal("2"))
            self.assertEqual(item.unit, "卷")

            # Revert deletes the free-text item cleanly
            revert_res = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                actor_role=UserRole.OWNER,
                operation_id=outcome.operation_id,
                client_request_id="req-revert-free-shop",
                now=utcnow() + timedelta(minutes=5),
            )
            db.commit()
            self.assertEqual(revert_res.projection.result_status, "reverted")
            self.assertIsNone(db.scalar(select(ShoppingListItem).where(ShoppingListItem.family_id == self.family.id)))

        # Without catalog.resolve(status=missing), free-text MUST fail closed!
        with self.SessionLocal() as db:
            conv2, run2, msg2 = self._seed_conversation_and_run(db, suffix="shop-free-no-resolve")
            db.commit()
            outcome_no_resolve = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv2,
                    message_id=msg2,
                    run_id=run2,
                    draft_type="shopping_list",
                    payload=payload,
                    intent_evidence_input=evidence,
                    schema_version="shopping_list.v1",
                    tool_name="shopping.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="帮我买2卷厨房纸",
                    trusted_resolution_sources={},
                    continuation={},
                    source_tool_call_id="call-draft-free-2",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome_no_resolve.status, "waiting_approval")

        # Existing catalog item ("牛奶") cannot be bypassed as free-text!
        with self.SessionLocal() as db:
            conv3, run3, msg3 = self._seed_conversation_and_run(db, suffix="shop-free-existing-catalog")
            db.commit()
            fake_missing_milk = trusted_sources_from_tool_output(
                tool_name="catalog.resolve",
                tool_call_id="call-resolve-fake",
                family_id=self.family.id,
                output={
                    "kind": "purchasable",
                    "results": [{"index": 0, "name": "牛奶", "status": "missing", "candidates": []}],
                },
            )
            outcome_dup_catalog = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv3,
                    message_id=msg3,
                    run_id=run3,
                    draft_type="shopping_list",
                    payload={
                        **payload,
                        "items": [{**payload["items"][0], "title": "牛奶", "unit": "盒"}],
                    },
                    intent_evidence_input={
                        **evidence,
                        "sourceQuotes": [
                            {"fields": ["action", "items[0].title", "items[0].quantity", "items[0].unit"], "text": "帮我买2盒牛奶"}
                        ],
                    },
                    schema_version="shopping_list.v1",
                    tool_name="shopping.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="帮我买2盒牛奶",
                    trusted_resolution_sources=fake_missing_milk,
                    continuation={},
                    source_tool_call_id="call-draft-free-3",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome_dup_catalog.status, "waiting_approval")

    def test_shopping_batch_update_up_to_5_auto_executes_and_reverts_and_rejects_6(self) -> None:
        with self.SessionLocal() as db:
            ing = Ingredient(
                id="ing-pr3-egg",
                family_id=self.family.id,
                name="鸡蛋",
                default_unit="个",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(ing)
            shop_bound = ShoppingListItem(
                id="shop-pr3-1",
                family_id=self.family.id,
                ingredient_id=ing.id,
                food_id=None,
                title="鸡蛋",
                quantity=Decimal("6"),
                unit="个",
                quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                display_label=None,
                reason="",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            shop_free = ShoppingListItem(
                id="shop-pr3-2",
                family_id=self.family.id,
                ingredient_id=None,
                food_id=None,
                title="厨房纸",
                quantity=Decimal("1"),
                unit="卷",
                quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                display_label=None,
                reason="",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([shop_bound, shop_free])
            conv_id, run_id, msg_id = self._seed_conversation_and_run(db, suffix="shop-batch-upd")
            db.commit()

        trusted_shop = trusted_sources_from_tool_output(
            tool_name="shopping.read",
            tool_call_id="call-shop-read",
            family_id=self.family.id,
            output={
                "items": [
                    {"id": "shop-pr3-1", "title": "鸡蛋", "rowVersion": 1},
                    {"id": "shop-pr3-2", "title": "厨房纸", "rowVersion": 1},
                ]
            },
        )
        payload = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "sourceDraftId": None,
            "operations": [
                {
                    "operationId": "op-1",
                    "action": "update",
                    "targetId": "shop-pr3-1",
                    "expectedRowVersion": 1,
                    "before": {"quantity": 6, "unit": "个", "reason": ""},
                    "payload": {
                        "title": "鸡蛋",
                        "quantity": 12,
                        "unit": "个",
                        "ingredient_id": "ing-pr3-egg",
                        "food_id": None,
                        "quantity_mode": "track_quantity",
                        "display_label": None,
                        "reason": "",
                    },
                },
                {
                    "operationId": "op-2",
                    "action": "update",
                    "targetId": "shop-pr3-2",
                    "expectedRowVersion": 1,
                    "before": {"quantity": 1, "unit": "卷", "reason": ""},
                    "payload": {
                        "title": "厨房纸",
                        "quantity": 3,
                        "unit": "卷",
                        "ingredient_id": None,
                        "food_id": None,
                        "quantity_mode": "track_quantity",
                        "display_label": None,
                        "reason": "",
                    },
                },
            ],
        }
        evidence = {
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["operations[0].action", "operations[0].payload.quantity"], "text": "鸡蛋改成12个"},
                {"fields": ["operations[1].action", "operations[1].payload.quantity"], "text": "厨房纸改成3卷"},
            ],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "call-shop-read", "entityId": "shop-pr3-1", "rowVersion": 1},
                {"fields": ["operations[1].targetId"], "kind": "tool_result", "referenceId": "call-shop-read", "entityId": "shop-pr3-2", "rowVersion": 1},
            ],
            "defaultedFields": [],
            "ambiguityCodes": [],
        }

        with self.SessionLocal() as db:
            outcome = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv_id,
                    message_id=msg_id,
                    run_id=run_id,
                    draft_type="shopping_list",
                    payload=payload,
                    intent_evidence_input=evidence,
                    schema_version="shopping_list_operation.v1",
                    tool_name="shopping.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="鸡蛋改成12个，厨房纸改成3卷",
                    trusted_resolution_sources=trusted_shop,
                    continuation={},
                    source_tool_call_id="call-draft-batch-upd-1",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome.status, "auto_executed")
            assert outcome.operation_id is not None

            item1 = db.get(ShoppingListItem, "shop-pr3-1")
            item2 = db.get(ShoppingListItem, "shop-pr3-2")
            assert item1 is not None and item2 is not None
            self.assertEqual(Decimal(str(item1.quantity)), Decimal("12"))
            self.assertEqual(Decimal(str(item2.quantity)), Decimal("3"))

            # Revert restores BOTH items cleanly
            revert_res = AIRevertCoordinator.revert(
                db,
                family_id=self.family.id,
                actor_user_id=self.user.id,
                actor_role=UserRole.OWNER,
                operation_id=outcome.operation_id,
                client_request_id="req-revert-batch-upd",
                now=utcnow() + timedelta(minutes=5),
            )
            db.commit()
            self.assertEqual(revert_res.projection.result_status, "reverted")
            db.expire_all()
            item1_after = db.get(ShoppingListItem, "shop-pr3-1")
            item2_after = db.get(ShoppingListItem, "shop-pr3-2")
            assert item1_after is not None and item2_after is not None
            self.assertEqual(Decimal(str(item1_after.quantity)), Decimal("6"))
            self.assertEqual(Decimal(str(item2_after.quantity)), Decimal("1"))

        # 6 update operations MUST fail with batch_limit_exceeded
        with self.SessionLocal() as db:
            conv6, run6, msg6 = self._seed_conversation_and_run(db, suffix="shop-batch-6")
            db.commit()
            six_ops = [
                {**payload["operations"][0], "operationId": f"op-{idx}", "targetId": f"shop-fake-{idx}"}
                for idx in range(6)
            ]
            outcome_6 = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv6,
                    message_id=msg6,
                    run_id=run6,
                    draft_type="shopping_list",
                    payload={**payload, "operations": six_ops},
                    intent_evidence_input=evidence,
                    schema_version="shopping_list_operation.v1",
                    tool_name="shopping.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="鸡蛋改成12个",
                    trusted_resolution_sources=trusted_shop,
                    continuation={},
                    source_tool_call_id="call-draft-batch-upd-6",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome_6.status, "waiting_approval")
