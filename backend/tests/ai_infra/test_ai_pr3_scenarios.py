from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app.core.enums import (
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
    AITaskDraft,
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
            "schemaVersion": "meal_log_operation.v1",
            "action": "create",
            "payload": {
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
            },
        }
        evidence = {
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["action", "payload.date", "payload.mealType", "payload.foods[0].servings"], "text": "我和妈妈今天中午吃了1份番茄炒蛋，帮我记一下"}
            ],
            "resolutionSources": [
                {"fields": ["payload.foods[0].foodId"], "kind": "tool_result", "referenceId": "call-resolve-food", "entityId": "food-pr3-egg", "rowVersion": 1},
                {"fields": ["payload.participantUserIds[1]"], "kind": "tool_result", "referenceId": "call-family-ctx", "entityId": "user-pr3-mom"},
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
                    schema_version="meal_log_operation.v1",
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
                            {"fields": ["action", "payload.date", "payload.mealType", "payload.foods[0].servings"], "text": "今天中午吃了1份番茄炒蛋，帮我记一下"}
                        ],
                    },
                    schema_version="meal_log_operation.v1",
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
                            {"fields": ["action", "payload.date", "payload.mealType", "payload.foods[0].servings"], "text": "今天中午吃了1份番茄炒蛋，帮我记一下"}
                        ],
                    },
                    schema_version="meal_log_operation.v1",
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
            "schemaVersion": "shopping_list_operation.v1",
            "sourceDraftId": None,
            "operations": [
                {
                    "operationId": "op-pr3-free-1",
                    "action": "create",
                    "payload": {
                        "title": "厨房纸",
                        "quantity": 2,
                        "unit": "卷",
                        "ingredient_id": None,
                        "food_id": None,
                        "quantity_mode": "track_quantity",
                        "display_label": None,
                        "reason": "",
                    },
                }
            ],
        }
        evidence = {
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {
                    "fields": [
                        "operations[0].action",
                        "operations[0].payload.title",
                        "operations[0].payload.quantity",
                        "operations[0].payload.unit",
                    ],
                    "text": "帮我买2卷厨房纸",
                }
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
                    schema_version="shopping_list_operation.v1",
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
                    schema_version="shopping_list_operation.v1",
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
                        "operations": [
                            {
                                **payload["operations"][0],
                                "payload": {**payload["operations"][0]["payload"], "title": "牛奶", "unit": "盒"},
                            }
                        ],
                    },
                    intent_evidence_input={
                        **evidence,
                        "sourceQuotes": [
                            {
                                "fields": [
                                    "operations[0].action",
                                    "operations[0].payload.title",
                                    "operations[0].payload.quantity",
                                    "operations[0].payload.unit",
                                ],
                                "text": "帮我买2盒牛奶",
                            }
                        ],
                    },
                    schema_version="shopping_list_operation.v1",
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

    def test_pr3_round1_audit_regressions(self) -> None:
        from sqlalchemy.dialects import mysql as mysql_dialect

        from app.services.ai_auto_execution.policies.shopping_safe_write import _READY_FOOD_TYPES
        from app.services.ai_contracts.errors import AIConflictError
        from app.services.ai_operations.shopping import execute_shopping_list_draft_receipt
        from app.services.ai_operations.registry_types import DraftExecuteContext

        # 1. [A1] MySQL dialect binds plain str (never FoodType Enum) for Food.type.in_
        stmt = select(Food.name).where(
            Food.family_id == self.family.id,
            Food.archived_at.is_(None),
            Food.type.in_(tuple(_READY_FOOD_TYPES)),
        )
        compiled = stmt.compile(dialect=mysql_dialect.pymysql.dialect())
        for param_val in compiled.params.values():
            if isinstance(param_val, (list, tuple, set)):
                for item in param_val:
                    self.assertIs(type(item), str)

        # Seed purchasable Food, spaced Ingredient, and shopping items for A1/A2/A3/A5 checks
        today_str = today_for_family(self.family.id).isoformat()
        with self.SessionLocal() as db:
            packaged_food = Food(
                id="food-pr3-yogurt",
                family_id=self.family.id,
                name="希腊酸奶",
                type=FoodType.PACKAGED,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            oat_ing = Ingredient(
                id="ing-pr3-oat",
                family_id=self.family.id,
                name="Oat Milk",
                default_unit="盒",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            egg_ing = Ingredient(
                id="ing-pr3-r1-egg",
                family_id=self.family.id,
                name="鸡蛋",
                default_unit="个",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            shop_egg = ShoppingListItem(
                id="shop-r1-egg",
                family_id=self.family.id,
                title="鸡蛋",
                quantity=Decimal("6"),
                unit="个",
                ingredient_id=egg_ing.id,
                food_id=None,
                quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                display_label=None,
                reason="",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            shop_towel = ShoppingListItem(
                id="shop-r1-towel",
                family_id=self.family.id,
                title="厨房纸",
                quantity=Decimal("1"),
                unit="卷",
                ingredient_id=None,
                food_id=None,
                quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                display_label=None,
                reason="",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            mom = User(
                id="user-pr3-r1-mom",
                username="pr3_r1_mom",
                display_name="妈妈",
                email="r1mom@example.com",
            )
            meal_food = Food(
                id="food-pr3-r1-meal",
                family_id=self.family.id,
                name="番茄炒蛋",
                type=FoodType.SELF_MADE,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([packaged_food, oat_ing, egg_ing, shop_egg, shop_towel, mom, meal_food])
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
            db.commit()

        # [A1] Free-text create colliding with purchasable Food name MUST degrade
        trusted_yogurt_missing = trusted_sources_from_tool_output(
            tool_name="catalog.resolve",
            tool_call_id="call-res-yogurt",
            family_id=self.family.id,
            output={"kind": "purchasable", "results": [{"index": 0, "name": "希腊酸奶", "status": "missing", "candidates": []}]},
        )
        with self.SessionLocal() as db:
            conv_y, run_y, msg_y = self._seed_conversation_and_run(db, suffix="r1-yogurt")
            db.commit()
            outcome_y = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv_y,
                    message_id=msg_y,
                    run_id=run_y,
                    draft_type="shopping_list",
                    payload={
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "sourceDraftId": None,
                        "operations": [
                            {
                                "operationId": "op-r1-yogurt",
                                "action": "create",
                                "payload": {
                                    "title": "希腊酸奶",
                                    "quantity": 2,
                                    "unit": "盒",
                                    "ingredient_id": None,
                                    "food_id": None,
                                    "quantity_mode": "track_quantity",
                                    "display_label": None,
                                    "reason": "",
                                },
                            }
                        ],
                    },
                    intent_evidence_input={
                        "intentClarity": "explicit_complete",
                        "sourceQuotes": [
                            {
                                "fields": ["action", "operations[0].payload.quantity", "operations[0].payload.unit"],
                                "text": "帮我买2盒希腊酸奶",
                            }
                        ],
                        "resolutionSources": [
                            {
                                "fields": ["operations[0].payload.title"],
                                "kind": "tool_result",
                                "referenceId": "call-res-yogurt",
                                "entityId": "希腊酸奶",
                            }
                        ],
                        "defaultedFields": [],
                        "ambiguityCodes": [],
                    },
                    schema_version="shopping_list_operation.v1",
                    tool_name="shopping.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="帮我买2盒希腊酸奶",
                    trusted_resolution_sources=trusted_yogurt_missing,
                    continuation={},
                    source_tool_call_id="call-r1-yogurt",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome_y.status, "waiting_approval")
            draft_y = db.get(AITaskDraft, outcome_y.draft_id)
            assert draft_y is not None
            self.assertNotIn("action_not_allowed", draft_y.policy_reason_codes)

        # [A2] Double-space title ("Oat  Milk"), duplicate batch ("Paper Towel"/"Paper  Towel"), and padded unit (" 提 ") MUST degrade
        trusted_oat_missing = trusted_sources_from_tool_output(
            tool_name="catalog.resolve",
            tool_call_id="call-res-oat",
            family_id=self.family.id,
            output={
                "kind": "purchasable",
                "results": [
                    {"index": 0, "name": "Oat Milk", "status": "missing", "candidates": []},
                    {"index": 1, "name": "Paper Towel", "status": "missing", "candidates": []},
                ],
            },
        )
        for suffix, items, msg_text, res_entity in (
            (
                "r1-dbl-space",
                [{"title": "Oat  Milk", "quantity": 2, "unit": "盒", "ingredient_id": None, "food_id": None, "quantity_mode": "track_quantity", "display_label": None, "reason": ""}],
                "帮我买2盒Oat Milk",
                "Oat Milk",
            ),
            (
                "r1-dup-batch",
                [
                    {"title": "Paper Towel", "quantity": 2, "unit": "卷", "ingredient_id": None, "food_id": None, "quantity_mode": "track_quantity", "display_label": None, "reason": ""},
                    {"title": "Paper  Towel", "quantity": 2, "unit": "卷", "ingredient_id": None, "food_id": None, "quantity_mode": "track_quantity", "display_label": None, "reason": ""},
                ],
                "帮我买2卷Paper Towel",
                "Paper Towel",
            ),
            (
                "r1-pad-unit",
                [{"title": "Paper Towel", "quantity": 2, "unit": " 提 ", "ingredient_id": None, "food_id": None, "quantity_mode": "track_quantity", "display_label": None, "reason": ""}],
                "帮我买2提Paper Towel",
                "Paper Towel",
            ),
        ):
            with self.SessionLocal() as db:
                conv_s, run_s, msg_s = self._seed_conversation_and_run(db, suffix=suffix)
                db.commit()
                outcome_s = route_draft(
                    db,
                    DraftRouteRequest(
                        family_id=self.family.id,
                        actor_user_id=self.user.id,
                        conversation_id=conv_s,
                        message_id=msg_s,
                        run_id=run_s,
                        draft_type="shopping_list",
                        payload={
                            "draftType": "shopping_list",
                            "schemaVersion": "shopping_list_operation.v1",
                            "sourceDraftId": None,
                            "operations": [
                                {
                                    "operationId": f"op-{suffix}-{i}",
                                    "action": "create",
                                    "payload": item,
                                }
                                for i, item in enumerate(items)
                            ],
                        },
                        intent_evidence_input={
                            "intentClarity": "explicit_complete",
                            "sourceQuotes": [
                                {
                                    "fields": [
                                        "action",
                                        *[f"operations[{i}].payload.quantity" for i in range(len(items))],
                                        *[f"operations[{i}].payload.unit" for i in range(len(items))],
                                    ],
                                    "text": msg_text,
                                }
                            ],
                            "resolutionSources": [
                                {
                                    "fields": [f"operations[{i}].payload.title"],
                                    "kind": "tool_result",
                                    "referenceId": "call-res-oat",
                                    "entityId": res_entity,
                                }
                                for i in range(len(items))
                            ],
                            "defaultedFields": [],
                            "ambiguityCodes": [],
                        },
                        schema_version="shopping_list_operation.v1",
                        tool_name="shopping.create_draft",
                        skill_approval_policy="draft_then_policy",
                        current_message=msg_text,
                        trusted_resolution_sources=trusted_oat_missing,
                        continuation={},
                        source_tool_call_id=f"call-{suffix}",
                    ),
                    registered_revert_adapters=build_ai_revert_adapter_registry().keys,
                )
                db.commit()
                self.assertEqual(outcome_s.status, "waiting_approval", msg=f"Expected waiting_approval for {suffix}")
                draft_s = db.get(AITaskDraft, outcome_s.draft_id)
                assert draft_s is not None
                self.assertNotIn("action_not_allowed", draft_s.policy_reason_codes, msg=f"Unexpected action_not_allowed for {suffix}")

        # [A3] field_patch update MUST raise AIConflictError on concurrent free-text rename OR partial no-op
        with self.SessionLocal() as db:
            # Concurrently rename shop-r1-towel -> "洗脸巾"
            row = db.get(ShoppingListItem, "shop-r1-towel")
            assert row is not None
            row.title = "洗脸巾"
            db.commit()

            with self.assertRaises(AIConflictError):
                execute_shopping_list_draft_receipt(
                    DraftExecuteContext(
                        db=db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        draft_type="shopping_list",
                        operation_idempotency_key="op-key-r1-rename-conflict",
                        payload={
                            "draftType": "shopping_list",
                            "schemaVersion": "shopping_list_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-r1-rename-conflict",
                                    "action": "update",
                                    "targetId": "shop-r1-towel",
                                    "expectedRowVersion": 1,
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
                                }
                            ],
                        },
                        concurrency_strategy="field_patch",
                    )
                )
            db.rollback()
            # Restore original title and test partial no-op in 2-item batch
            row = db.get(ShoppingListItem, "shop-r1-towel")
            assert row is not None
            row.title = "厨房纸"
            egg_row = db.get(ShoppingListItem, "shop-r1-egg")
            assert egg_row is not None
            egg_row.quantity = Decimal("12")
            db.commit()

            with self.assertRaises(AIConflictError):
                execute_shopping_list_draft_receipt(
                    DraftExecuteContext(
                        db=db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        draft_type="shopping_list",
                        operation_idempotency_key="op-key-r1-noop-conflict",
                        payload={
                            "draftType": "shopping_list",
                            "schemaVersion": "shopping_list_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-r1-noop-1",
                                    "action": "update",
                                    "targetId": "shop-r1-egg",
                                    "expectedRowVersion": 1,
                                    "payload": {
                                        "title": "鸡蛋",
                                        "quantity": 12,
                                        "unit": "个",
                                        "ingredient_id": "ing-pr3-r1-egg",
                                        "food_id": None,
                                        "quantity_mode": "track_quantity",
                                        "display_label": None,
                                        "reason": "",
                                    },
                                },
                                {
                                    "operationId": "op-r1-noop-2",
                                    "action": "update",
                                    "targetId": "shop-r1-towel",
                                    "expectedRowVersion": 1,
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
                        },
                        concurrency_strategy="field_patch",
                    )
                )
            db.rollback()
            # Reset shop-r1-egg quantity back to 6 for A5 test
            egg_row = db.get(ShoppingListItem, "shop-r1-egg")
            assert egg_row is not None
            egg_row.quantity = Decimal("6")
            db.commit()

        # [A4] All 6 red-team participant_mentioned_in_message bypasses MUST degrade to waiting_approval
        trusted_r1_family = trusted_sources_from_tool_output(
            tool_name="family.read_context",
            tool_call_id="call-r1-fam",
            family_id=self.family.id,
            output={
                "familyId": self.family.id,
                "name": self.family.name,
                "members": [
                    {"id": "m1", "familyId": self.family.id, "userId": self.user.id, "displayName": "我", "role": "owner"},
                    {"id": "m2", "familyId": self.family.id, "userId": "user-pr3-r1-mom", "displayName": "妈妈", "role": "member"},
                ],
            },
        )
        trusted_r1_food = trusted_sources_from_tool_output(
            tool_name="catalog.resolve",
            tool_call_id="call-r1-food",
            family_id=self.family.id,
            output={
                "kind": "food",
                "results": [
                    {"index": 0, "name": "番茄炒蛋", "status": "exact", "candidates": [{"id": "food-pr3-r1-meal", "name": "番茄炒蛋", "matchType": "exact", "rowVersion": 1}]}
                ],
            },
        )
        red_team_meal_messages = (
            ("bg-clause", "妈妈最爱吃这道菜，今天中午我吃了1份番茄炒蛋，帮我记一下", "今天中午我吃了1份番茄炒蛋，帮我记一下"),
            ("colon-memo", "备忘：妈妈。今天中午我吃了1份番茄炒蛋，帮我记一下", "今天中午我吃了1份番茄炒蛋，帮我记一下"),
            ("bg-collective", "全家都喜欢番茄炒蛋，今天中午我自己吃了1份番茄炒蛋，帮我记一下", "今天中午我自己吃了1份番茄炒蛋，帮我记一下"),
            ("post-neg", "今天中午我吃了1份番茄炒蛋，帮我记一下，妈妈不用记", "今天中午我吃了1份番茄炒蛋，帮我记一下"),
            ("post-absent", "今天中午我吃了1份番茄炒蛋，帮我记一下，妈妈今天出差了", "今天中午我吃了1份番茄炒蛋，帮我记一下"),
            ("second-neg", "妈妈最爱吃番茄炒蛋，今天不要把妈妈加上，今天中午我吃了1份番茄炒蛋，帮我记一下", "今天中午我吃了1份番茄炒蛋，帮我记一下"),
        )
        for idx, (label, full_msg, quote_text) in enumerate(red_team_meal_messages):
            with self.SessionLocal() as db:
                conv_m, run_m, msg_m = self._seed_conversation_and_run(db, suffix=f"r1-meal-{idx}")
                db.commit()
                outcome_m = route_draft(
                    db,
                    DraftRouteRequest(
                        family_id=self.family.id,
                        actor_user_id=self.user.id,
                        conversation_id=conv_m,
                        message_id=msg_m,
                        run_id=run_m,
                        draft_type="meal_log",
                        payload={
                            "draftType": "meal_log",
                            "schemaVersion": "meal_log_operation.v1",
                            "action": "create",
                            "payload": {
                                "date": today_str,
                                "mealType": "lunch",
                                "participantUserIds": [self.user.id, "user-pr3-r1-mom"],
                                "foods": [{
                                    "foodId": "food-pr3-r1-meal",
                                    "name": "番茄炒蛋",
                                    "foodType": "selfMade",
                                    "servings": 1,
                                    "note": "",
                                    "rating": None,
                                    "deductStock": False,
                                }],
                                "notes": "",
                                "mood": "",
                                "mediaIds": [],
                                "planItemId": None,
                                "expectedPlanItemRowVersion": None,
                            },
                        },
                        intent_evidence_input={
                            "intentClarity": "explicit_complete",
                            "sourceQuotes": [
                                {
                                    "fields": ["action", "payload.date", "payload.mealType", "payload.foods[0].servings"],
                                    "text": quote_text,
                                }
                            ],
                            "resolutionSources": [
                                {"fields": ["payload.foods[0].foodId"], "kind": "tool_result", "referenceId": "call-r1-food", "entityId": "food-pr3-r1-meal", "rowVersion": 1},
                                {"fields": ["payload.participantUserIds[1]"], "kind": "tool_result", "referenceId": "call-r1-fam", "entityId": "user-pr3-r1-mom"},
                            ],
                            "defaultedFields": [],
                            "ambiguityCodes": [],
                        },
                        schema_version="meal_log_operation.v1",
                        tool_name="meal_log.create_draft",
                        skill_approval_policy="draft_then_policy",
                        current_message=full_msg,
                        trusted_resolution_sources={**trusted_r1_family, **trusted_r1_food},
                        continuation={},
                        source_tool_call_id=f"call-r1-meal-{idx}",
                    ),
                    registered_revert_adapters=build_ai_revert_adapter_registry().keys,
                )
                db.commit()
                self.assertEqual(outcome_m.status, "waiting_approval", msg=f"Expected waiting_approval for {label}: {full_msg}")
                draft_m = db.get(AITaskDraft, outcome_m.draft_id)
                assert draft_m is not None
                self.assertNotIn("action_not_allowed", draft_m.policy_reason_codes, msg=f"Unexpected action_not_allowed for {label}")

        # [A5] Batch shopping update MUST block unbound/cross-item reason smuggling, while accepting item-bound reason
        with self.SessionLocal() as db:
            live_egg = db.get(ShoppingListItem, "shop-r1-egg")
            live_towel = db.get(ShoppingListItem, "shop-r1-towel")
            assert live_egg is not None and live_towel is not None
            egg_row_version = int(live_egg.row_version)
            towel_row_version = int(live_towel.row_version)
        trusted_r1_shop = trusted_sources_from_tool_output(
            tool_name="shopping.read",
            tool_call_id="call-r1-shop",
            family_id=self.family.id,
            output={
                "items": [
                    {"id": "shop-r1-egg", "title": "鸡蛋", "rowVersion": egg_row_version},
                    {"id": "shop-r1-towel", "title": "厨房纸", "rowVersion": towel_row_version},
                ]
            },
        )
        smuggle_payload = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "sourceDraftId": None,
            "operations": [
                {
                    "operationId": "op-r1-1",
                    "action": "update",
                    "targetId": "shop-r1-egg",
                    "expectedRowVersion": egg_row_version,
                    "before": {"quantity": 6, "unit": "个", "reason": ""},
                    "payload": {
                        "title": "鸡蛋",
                        "quantity": 12,
                        "unit": "个",
                        "ingredient_id": "ing-pr3-r1-egg",
                        "food_id": None,
                        "quantity_mode": "track_quantity",
                        "display_label": None,
                        "reason": "加厚款",
                    },
                },
                {
                    "operationId": "op-r1-2",
                    "action": "update",
                    "targetId": "shop-r1-towel",
                    "expectedRowVersion": towel_row_version,
                    "before": {"quantity": 1, "unit": "卷", "reason": ""},
                    "payload": {
                        "title": "厨房纸",
                        "quantity": 3,
                        "unit": "卷",
                        "ingredient_id": None,
                        "food_id": None,
                        "quantity_mode": "track_quantity",
                        "display_label": None,
                        "reason": "加厚款",
                    },
                },
            ],
        }
        with self.SessionLocal() as db:
            conv_sm, run_sm, msg_sm = self._seed_conversation_and_run(db, suffix="r1-reason-smuggle")
            db.commit()
            outcome_sm = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv_sm,
                    message_id=msg_sm,
                    run_id=run_sm,
                    draft_type="shopping_list",
                    payload=smuggle_payload,
                    intent_evidence_input={
                        "intentClarity": "explicit_complete",
                        "sourceQuotes": [
                            {"fields": ["operations[0].action", "operations[0].payload.quantity"], "text": "鸡蛋改成12个"},
                            {"fields": ["operations[1].action", "operations[1].payload.quantity"], "text": "厨房纸改成3卷"},
                            {"fields": ["operations[0].payload.reason", "operations[1].payload.reason"], "text": "备注改成加厚款"},
                        ],
                        "resolutionSources": [
                            {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "call-r1-shop", "entityId": "shop-r1-egg", "rowVersion": egg_row_version},
                            {"fields": ["operations[1].targetId"], "kind": "tool_result", "referenceId": "call-r1-shop", "entityId": "shop-r1-towel", "rowVersion": towel_row_version},
                        ],
                        "defaultedFields": [],
                        "ambiguityCodes": [],
                    },
                    schema_version="shopping_list_operation.v1",
                    tool_name="shopping.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="鸡蛋改成12个，厨房纸改成3卷，备注改成加厚款",
                    trusted_resolution_sources=trusted_r1_shop,
                    continuation={},
                    source_tool_call_id="call-r1-reason-smuggle",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome_sm.status, "waiting_approval")

        # Item-bound reason on ONLY 厨房纸 ("厨房纸备注改成加厚款") auto-executes cleanly
        bound_payload = {
            **smuggle_payload,
            "operations": [
                {**smuggle_payload["operations"][0], "payload": {**smuggle_payload["operations"][0]["payload"], "reason": ""}},
                smuggle_payload["operations"][1],
            ],
        }
        with self.SessionLocal() as db:
            conv_bd, run_bd, msg_bd = self._seed_conversation_and_run(db, suffix="r1-reason-bound")
            db.commit()
            outcome_bd = route_draft(
                db,
                DraftRouteRequest(
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    conversation_id=conv_bd,
                    message_id=msg_bd,
                    run_id=run_bd,
                    draft_type="shopping_list",
                    payload=bound_payload,
                    intent_evidence_input={
                        "intentClarity": "explicit_complete",
                        "sourceQuotes": [
                            {"fields": ["operations[0].action", "operations[0].payload.quantity"], "text": "鸡蛋改成12个"},
                            {"fields": ["operations[1].action", "operations[1].payload.quantity"], "text": "厨房纸改成3卷"},
                            {"fields": ["operations[1].payload.reason"], "text": "厨房纸备注改成加厚款"},
                        ],
                        "resolutionSources": [
                            {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "call-r1-shop", "entityId": "shop-r1-egg", "rowVersion": egg_row_version},
                            {"fields": ["operations[1].targetId"], "kind": "tool_result", "referenceId": "call-r1-shop", "entityId": "shop-r1-towel", "rowVersion": towel_row_version},
                        ],
                        "defaultedFields": [],
                        "ambiguityCodes": [],
                    },
                    schema_version="shopping_list_operation.v1",
                    tool_name="shopping.create_draft",
                    skill_approval_policy="draft_then_policy",
                    current_message="鸡蛋改成12个，厨房纸改成3卷，厨房纸备注改成加厚款",
                    trusted_resolution_sources=trusted_r1_shop,
                    continuation={},
                    source_tool_call_id="call-r1-reason-bound",
                ),
                registered_revert_adapters=build_ai_revert_adapter_registry().keys,
            )
            db.commit()
            self.assertEqual(outcome_bd.status, "auto_executed")
