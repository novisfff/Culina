from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.enums import (
    Difficulty,
    FoodType,
    IngredientQuantityTrackingMode,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationStatus,
    InventoryOperationType,
    MealType,
    MembershipStatus,
    UserRole,
)
from app.db.base import Base
from app.models.domain import (
    AIOperation,
    AITaskDraft,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryOperation,
    InventoryOperationLine,
    MealLog,
    Membership,
    Recipe,
    RecipeCookLog,
    SearchIndexJob,
    ShoppingListItem,
    User,
)
from app.services.ai_auto_execution.intent_evidence import trusted_sources_from_tool_output
from app.services.ai_auto_execution.policy_registry import auto_execution_policy_registry
from app.services.ai_auto_execution.policy_types import EffectiveAuthorization, TrustedResolutionSource
from app.services.ai_contracts.draft_validation import (
    normalize_meal_log_draft,
    normalize_meal_plan_draft,
    normalize_shopping_list_draft,
)
from app.services.ai_operations.changeset_commit import _has_overlapping_revert_targets
from app.services.ai_operations.meal_logs import execute_meal_log_draft_receipt
from app.services.ai_operations.meal_plans import execute_meal_plan_draft_receipt
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.ai_operations.shopping import execute_shopping_list_draft_receipt
from app.services.ai_revert.adapters.shopping_safe_write import ShoppingSafeWriteRevertAdapter
from app.services.ai_revert.adapters.simple_meal import SimpleMealRevertAdapter
from app.services.ai_revert.adapters.simple_plan import SimplePlanRevertAdapter
from app.services.ai_revert.errors import AIRevertTargetChanged
from app.services.ai_revert.recent import _standalone_title_and_summary
from app.services.ai_revert.types import AIRevertContext
from app.services.clock import today_for_family


@pytest.fixture()
def db_session() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_family(db: Session) -> dict[str, Any]:
    family = Family(id="fam-t1", name="测试之家")
    user = User(id="user-t1", username="t1", display_name="阿明", avatar_seed="", is_active=True)
    member = Membership(
        id="mem-t1",
        family_id=family.id,
        user_id=user.id,
        role=UserRole.OWNER,
        status=MembershipStatus.ACTIVE,
        ai_auto_execution_enabled=True,
    )
    food_tomato = Food(
        id="food-tomato",
        family_id=family.id,
        name="番茄炒蛋",
        type=FoodType.SELF_MADE,
        category="家常菜",
        created_by=user.id,
        updated_by=user.id,
    )
    food_pork = Food(
        id="food-pork",
        family_id=family.id,
        name="红烧肉",
        type=FoodType.SELF_MADE,
        category="家常菜",
        created_by=user.id,
        updated_by=user.id,
    )
    ing_egg = Ingredient(
        id="ing-egg",
        family_id=family.id,
        name="鸡蛋",
        category="蛋奶",
        default_unit="个",
        default_storage="冷藏",
        quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        created_by=user.id,
        updated_by=user.id,
    )
    ing_salt = Ingredient(
        id="ing-salt",
        family_id=family.id,
        name="食盐",
        category="调味品",
        default_unit="袋",
        default_storage="常温",
        quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        created_by=user.id,
        updated_by=user.id,
    )
    db.add_all([family, user, member, food_tomato, food_pork, ing_egg, ing_salt])
    db.commit()
    return {
        "family": family,
        "user": user,
        "food_tomato": food_tomato,
        "food_pork": food_pork,
        "ing_egg": ing_egg,
        "ing_salt": ing_salt,
        "today": today_for_family(family.id),
    }


def _auth(action_key: str) -> EffectiveAuthorization:
    return EffectiveAuthorization(
        enabled=True,
        source="catalog_default",
        snapshot={"source": "catalog_default", "action_key": action_key},
        reason_codes=(),
    )


def _make_operation(
    *,
    family_id: str,
    user_id: str,
    draft_id: str,
    entity_ids: tuple[str, ...],
    adapter_key: str,
    revert_context: dict[str, Any],
    execution_mode: str = "policy_auto",
) -> AIOperation:
    now = datetime.now(UTC)
    return AIOperation(
        id=f"op-{draft_id}",
        family_id=family_id,
        actor_user_id=user_id,
        draft_id=draft_id,
        idempotency_key=f"idem-{draft_id}",
        operation_type=adapter_key,
        execution_mode=execution_mode,
        status="completed",
        business_entity_type="Test",
        business_entity_ids=list(entity_ids),
        revert_adapter_key=adapter_key,
        revert_context_json=revert_context,
        revertible_until=now + timedelta(hours=1),
    )


# ---------------------------------------------------------------------------
# Module A: meal_log.simple_create with planItemId
# ---------------------------------------------------------------------------


def test_meal_log_simple_create_with_plan_item_auto_executes_and_reverts_atomically(
    db_session: Session,
) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id
    today: date = seed["today"]

    plan = FoodPlanItem(
        id="plan-tonight-1",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=today,
        meal_type=MealType.DINNER,
        note="少放油",
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(plan)
    db_session.commit()

    payload = normalize_meal_log_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "date": today.isoformat(),
            "mealType": "dinner",
            "participantUserIds": [user_id],
            "foods": [{"foodId": seed["food_tomato"].id, "servings": 1}],
            "notes": "",
            "mood": "",
            "mediaIds": [],
            "planItemId": plan.id,
            "expectedPlanItemRowVersion": int(plan.row_version),
        },
    )
    trusted: dict[str, TrustedResolutionSource] = {}
    trusted.update(
        trusted_sources_from_tool_output(
            tool_name="catalog.resolve",
            tool_call_id="tc-food",
            family_id=family_id,
            output={
                "kind": "food",
                "results": [
                    {
                        "name": "番茄炒蛋",
                        "status": "exact",
                        "candidates": [{"id": seed["food_tomato"].id, "name": "番茄炒蛋", "matchType": "exact"}],
                    }
                ],
            },
        )
    )
    trusted.update(
        trusted_sources_from_tool_output(
            tool_name="meal_plan.read_existing",
            tool_call_id="tc-plan",
            family_id=family_id,
            output={
                "items": [
                    {
                        "id": plan.id,
                        "date": today.isoformat(),
                        "mealType": "dinner",
                        "title": "番茄炒蛋",
                        "foodId": seed["food_tomato"].id,
                        "status": "planned",
                        "rowVersion": int(plan.row_version),
                    }
                ]
            },
        )
    )
    evidence = {
        "intentClarity": "explicit_complete",
        "sourceQuotes": [
            {"fields": ["action"], "text": "帮我记一下"},
            {"fields": ["date"], "text": "今天"},
            {"fields": ["mealType"], "text": "晚餐"},
            {"fields": ["foods[0].servings"], "text": "1份"},
        ],
        "resolutionSources": [
            {"fields": ["foods[0].foodId"], "kind": "tool_result", "referenceId": "tc-food", "entityId": seed["food_tomato"].id},
            {"fields": ["planItemId"], "kind": "tool_result", "referenceId": "tc-plan", "entityId": plan.id},
        ],
        "ambiguityCodes": [],
        "defaultedFields": [],
    }
    _, decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="meal_log",
        payload=payload,
        evidence_input=evidence,
        current_message="今天晚餐吃了番茄炒蛋1份，帮我记一下",
        trusted_resolution_sources=trusted,
        authorization=_auth("meal_log.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_log.simple_create.v1"}),
    )
    assert decision.route == "auto_execute"

    # Negative guard: explicit plan exclusion degrades to manual confirmation.
    _, excluded_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="meal_log",
        payload=payload,
        evidence_input=evidence,
        current_message="今天晚餐吃了番茄炒蛋1份，不算计划，帮我记一下",
        trusted_resolution_sources=trusted,
        authorization=_auth("meal_log.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_log.simple_create.v1"}),
    )
    assert excluded_decision.route == "manual_confirmation"
    assert "source_value_unverifiable" in excluded_decision.reason_codes

    # Execute & verify coordinated plan completion.
    now = datetime.now(UTC)
    receipt = execute_meal_log_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="meal_log",
            payload=payload,
            concurrency_strategy="insert",
            operation_idempotency_key="idem-meal-plan-link-1",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert receipt.revert_adapter_key == "meal_log.simple_create.v1"
    assert "meal_plan" in receipt.cache_scopes
    assert receipt.revert_context is not None
    assert receipt.revert_context["completed_plan_item_ids"] == [plan.id]

    refreshed_plan = db_session.get(FoodPlanItem, plan.id)
    assert refreshed_plan is not None
    assert refreshed_plan.status == "cooked"
    assert refreshed_plan.meal_log_id == receipt.entity_ids[0]

    # Changeset overlap detector sees shared food_plan_item_id across meal_plan & meal_log ops.
    op_meal = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-meal",
        entity_ids=receipt.entity_ids,
        adapter_key="meal_log.simple_create.v1",
        revert_context=receipt.revert_context,
    )
    op_plan = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-plan",
        entity_ids=(plan.id,),
        adapter_key="meal_plan.simple_create.v1",
        revert_context={"schema_version": 1, "items": [{"food_plan_item_id": plan.id, "after_row_version": 1}]},
    )
    assert _has_overlapping_revert_targets([op_plan, op_meal]) is True

    # Revert atomically deletes MealLog and restores FoodPlanItem to planned.
    revert_res = SimpleMealRevertAdapter().revert(
        AIRevertContext(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            actor_role=UserRole.OWNER,
            operation=op_meal,
            now=now + timedelta(minutes=5),
        )
    )
    db_session.commit()
    assert "meal_plan" in revert_res.cache_scopes
    assert any(ent["id"] == plan.id and ent["operation"] == "update" for ent in revert_res.entities)
    assert db_session.get(MealLog, receipt.entity_ids[0]) is None
    restored_plan = db_session.get(FoodPlanItem, plan.id)
    assert restored_plan is not None
    assert restored_plan.status == "planned"
    assert restored_plan.meal_log_id is None


def test_meal_log_with_cross_day_plan_degrades_and_still_executes_manually(db_session: Session) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id
    today: date = seed["today"]
    yesterday = today - timedelta(days=1)

    plan = FoodPlanItem(
        id="plan-yesterday",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=yesterday,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(plan)
    db_session.commit()

    payload = normalize_meal_log_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "date": today.isoformat(),
            "mealType": "lunch",
            "participantUserIds": [user_id],
            "foods": [{"foodId": seed["food_tomato"].id, "servings": 1}],
            "notes": "",
            "mood": "",
            "mediaIds": [],
            "planItemId": plan.id,
            "expectedPlanItemRowVersion": int(plan.row_version),
        },
    )
    now = datetime.now(UTC)
    # Cross-day manual execution falls back to execute_meal_log_draft cleanly.
    receipt = execute_meal_log_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="meal_log",
            payload=payload,
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-cross-day",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert receipt.revert_adapter_key is None
    assert "meal_plan" in receipt.cache_scopes
    assert db_session.get(FoodPlanItem, plan.id).status == "cooked"


# ---------------------------------------------------------------------------
# Module B: shopping_list free-text restore, free-text complete, and pending delete
# ---------------------------------------------------------------------------


def test_shopping_free_text_restore_and_complete_auto_execute_and_revert(db_session: Session) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id

    free_open = ShoppingListItem(
        id="shop-wrap-open",
        family_id=family_id,
        title="保鲜膜",
        quantity=Decimal("1.00"),
        unit="卷",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    free_colliding = ShoppingListItem(
        id="shop-egg-free-collide",
        family_id=family_id,
        title="鸡蛋",
        quantity=Decimal("1.00"),
        unit="盒",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add_all([free_open, free_colliding])
    db_session.commit()

    trusted = trusted_sources_from_tool_output(
        tool_name="shopping.read",
        tool_call_id="tc-shop",
        family_id=family_id,
        output={
            "items": [
                {"id": free_open.id, "title": "保鲜膜", "done": False, "rowVersion": 1},
                {"id": free_colliding.id, "title": "鸡蛋", "done": False, "rowVersion": 1},
            ]
        },
    )

    # 1. Free-text complete (set_done: true) auto-executes.
    complete_payload = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {
                    "operationId": "op-c1",
                    "action": "set_done",
                    "targetId": free_open.id,
                    "expectedRowVersion": 1,
                    "payload": {"done": True, "reason": ""},
                }
            ]
        },
    )
    complete_evidence = {
        "intentClarity": "explicit_complete",
        "sourceQuotes": [
            {"fields": ["operations[0].action", "operations[0].payload.done"], "text": "划掉吧"},
        ],
        "resolutionSources": [
            {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-shop", "entityId": free_open.id},
        ],
        "ambiguityCodes": [],
        "defaultedFields": [],
    }
    _, decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="shopping_list",
        payload=complete_payload,
        evidence_input=complete_evidence,
        current_message="保鲜膜买好了，划掉吧",
        trusted_resolution_sources=trusted,
        authorization=_auth("shopping_list.safe_write"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
    )
    assert decision.route == "auto_execute"

    # Negative: stocking cue in message degrades.
    _, stock_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="shopping_list",
        payload=complete_payload,
        evidence_input=complete_evidence,
        current_message="保鲜膜买好了，划掉吧，顺便入库",
        trusted_resolution_sources=trusted,
        authorization=_auth("shopping_list.safe_write"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
    )
    assert stock_decision.route == "manual_confirmation"

    # Negative: free-text item colliding with existing Ingredient name ("鸡蛋") degrades.
    collide_payload = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {
                    "operationId": "op-c2",
                    "action": "set_done",
                    "targetId": free_colliding.id,
                    "expectedRowVersion": 1,
                    "payload": {"done": True, "reason": ""},
                }
            ]
        },
    )
    _, collide_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="shopping_list",
        payload=collide_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [{"fields": ["operations[0].action", "operations[0].payload.done"], "text": "划掉"}],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-shop", "entityId": free_colliding.id}
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="把鸡蛋划掉",
        trusted_resolution_sources=trusted,
        authorization=_auth("shopping_list.safe_write"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
    )
    assert collide_decision.route == "manual_confirmation"

    # Execute complete & revert back to done=False.
    now = datetime.now(UTC)
    comp_receipt = execute_shopping_list_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="shopping_list",
            payload=complete_payload,
            concurrency_strategy="idempotent_set",
            operation_idempotency_key="idem-shop-comp",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert comp_receipt.revert_adapter_key == "shopping_list.safe_write.v1"
    assert comp_receipt.revert_context is not None
    assert comp_receipt.revert_context["mode"] == "complete"
    assert db_session.get(ShoppingListItem, free_open.id).done is True

    # 2. Free-text restore (set_done: false) auto-executes on now-done free_open.
    restore_payload = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {
                    "operationId": "op-r1",
                    "action": "set_done",
                    "targetId": free_open.id,
                    "payload": {"done": False, "reason": ""},
                }
            ]
        },
    )
    _, restore_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="shopping_list",
        payload=restore_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["operations[0].action", "operations[0].payload.done"], "text": "把保鲜膜恢复待买"}
            ],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-shop", "entityId": free_open.id}
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="把保鲜膜恢复待买",
        trusted_resolution_sources=trusted,
        authorization=_auth("shopping_list.safe_write"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
    )
    assert restore_decision.route == "auto_execute"

    # Revert the complete op -> back to done=False.
    op_comp = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-shop-comp",
        entity_ids=comp_receipt.entity_ids,
        adapter_key="shopping_list.safe_write.v1",
        revert_context=comp_receipt.revert_context,
    )
    ShoppingSafeWriteRevertAdapter().revert(
        AIRevertContext(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            actor_role=UserRole.OWNER,
            operation=op_comp,
            now=now + timedelta(minutes=2),
        )
    )
    db_session.commit()
    assert db_session.get(ShoppingListItem, free_open.id).done is False


def test_shopping_pending_delete_auto_executes_reconstructs_and_blocks_unsafe_reverts(
    db_session: Session,
) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id

    item_egg = ShoppingListItem(
        id="shop-del-egg",
        family_id=family_id,
        ingredient_id=seed["ing_egg"].id,
        title="鸡蛋",
        quantity=Decimal("6.00"),
        unit="个",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        reason="周末烘焙",
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    item_wrap = ShoppingListItem(
        id="shop-del-wrap",
        family_id=family_id,
        title="保鲜膜",
        quantity=Decimal("1.00"),
        unit="卷",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        reason="日用",
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    item_ref = ShoppingListItem(
        id="shop-del-ref",
        family_id=family_id,
        ingredient_id=seed["ing_salt"].id,
        title="食盐",
        quantity=Decimal("1.00"),
        unit="袋",
        quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        display_label="需要补充",
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    now_inv = datetime.now(UTC)
    inv_op = InventoryOperation(
        id="inv-op-ref-1",
        family_id=family_id,
        actor_id=user_id,
        client_request_id="req-inv-ref",
        request_hash="hash-inv-ref",
        operation_type=InventoryOperationType.SHOPPING_INTAKE,
        status=InventoryOperationStatus.APPLIED,
        applied_at=now_inv,
        revertible_until=now_inv + timedelta(hours=1),
        summary_json={},
    )
    inv_line = InventoryOperationLine(
        id="inv-line-ref-1",
        operation_id=inv_op.id,
        sequence=1,
        entity_type=InventoryOperationEntityType.SHOPPING_LIST_ITEM,
        entity_id=item_ref.id,
        change_type=InventoryOperationChangeType.UPDATE,
        before_snapshot={},
        after_snapshot={},
    )
    db_session.add_all([item_egg, item_wrap, item_ref, inv_op, inv_line])
    db_session.commit()

    trusted = trusted_sources_from_tool_output(
        tool_name="shopping.read",
        tool_call_id="tc-del",
        family_id=family_id,
        output={
            "items": [
                {"id": item_egg.id, "title": "鸡蛋", "done": False, "rowVersion": 1},
                {"id": item_wrap.id, "title": "保鲜膜", "done": False, "rowVersion": 1},
                {"id": item_ref.id, "title": "食盐", "done": False, "rowVersion": 1},
            ]
        },
    )

    del_payload = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {"operationId": "op-d1", "action": "delete", "targetId": item_egg.id, "expectedRowVersion": 1, "payload": {"reason": ""}},
                {"operationId": "op-d2", "action": "delete", "targetId": item_wrap.id, "expectedRowVersion": 1, "payload": {"reason": ""}},
            ]
        },
    )
    del_evidence = {
        "intentClarity": "explicit_complete",
        "sourceQuotes": [
            {"fields": ["operations[0].action", "operations[1].action"], "text": "把清单里的鸡蛋和保鲜膜删掉"},
        ],
        "resolutionSources": [
            {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-del", "entityId": item_egg.id},
            {"fields": ["operations[1].targetId"], "kind": "tool_result", "referenceId": "tc-del", "entityId": item_wrap.id},
        ],
        "ambiguityCodes": [],
        "defaultedFields": [],
    }
    _, decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="shopping_list",
        payload=del_payload,
        evidence_input=del_evidence,
        current_message="把清单里的鸡蛋和保鲜膜删掉",
        trusted_resolution_sources=trusted,
        authorization=_auth("shopping_list.safe_write"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
    )
    assert decision.route == "auto_execute"

    # Negative: referenced by InventoryOperationLine -> manual_confirmation.
    ref_payload = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {"operationId": "op-dref", "action": "delete", "targetId": item_ref.id, "expectedRowVersion": 1, "payload": {"reason": ""}},
            ]
        },
    )
    _, ref_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="shopping_list",
        payload=ref_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把食盐删掉"}],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-del", "entityId": item_ref.id}
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="把食盐删掉",
        trusted_resolution_sources=trusted,
        authorization=_auth("shopping_list.safe_write"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
    )
    assert ref_decision.route == "manual_confirmation"

    # Negative: wrong target title not in message -> manual_confirmation.
    _, wrong_target_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="shopping_list",
        payload=del_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [{"fields": ["operations[0].action", "operations[1].action"], "text": "把清单里的鸡蛋删掉"}],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-del", "entityId": item_egg.id},
                {"fields": ["operations[1].targetId"], "kind": "tool_result", "referenceId": "tc-del", "entityId": item_wrap.id},
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="把清单里的鸡蛋删掉",
        trusted_resolution_sources=trusted,
        authorization=_auth("shopping_list.safe_write"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
    )
    assert wrong_target_decision.route == "manual_confirmation"

    # Execute delete -> both rows deleted & snapshot captured -> revert reconstructs both with original IDs.
    now = datetime.now(UTC)
    del_receipt = execute_shopping_list_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="shopping_list",
            payload=del_payload,
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-shop-del",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert del_receipt.revert_adapter_key == "shopping_list.safe_write.v1"
    assert del_receipt.revert_context is not None
    assert del_receipt.revert_context["mode"] == "delete"
    assert db_session.get(ShoppingListItem, item_egg.id) is None
    assert db_session.get(ShoppingListItem, item_wrap.id) is None

    op_del = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-shop-del",
        entity_ids=del_receipt.entity_ids,
        adapter_key="shopping_list.safe_write.v1",
        revert_context=del_receipt.revert_context,
    )
    # Archive parent ingredient -> delete revert MUST fail closed.
    seed["ing_egg"].archived_at = now
    db_session.commit()
    with pytest.raises(AIRevertTargetChanged):
        ShoppingSafeWriteRevertAdapter().revert(
            AIRevertContext(
                db=db_session,
                family_id=family_id,
                actor_user_id=user_id,
                actor_role=UserRole.OWNER,
                operation=op_del,
                now=now + timedelta(minutes=2),
            )
        )
    db_session.rollback()

    # Unarchive -> revert succeeds and reconstructs original IDs & values.
    ing_egg_live = db_session.get(Ingredient, seed["ing_egg"].id)
    assert ing_egg_live is not None
    ing_egg_live.archived_at = None
    db_session.commit()

    rev_res = ShoppingSafeWriteRevertAdapter().revert(
        AIRevertContext(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            actor_role=UserRole.OWNER,
            operation=op_del,
            now=now + timedelta(minutes=3),
        )
    )
    db_session.commit()
    assert len(rev_res.entities) == 2
    assert all(ent["operation"] == "create" for ent in rev_res.entities)
    restored_egg = db_session.get(ShoppingListItem, item_egg.id)
    restored_wrap = db_session.get(ShoppingListItem, item_wrap.id)
    assert restored_egg is not None and restored_egg.quantity == Decimal("6.00") and restored_egg.reason == "周末烘焙"
    assert restored_wrap is not None and restored_wrap.title == "保鲜膜" and restored_wrap.done is False


# ---------------------------------------------------------------------------
# Module C: meal_plan_operation.v1 (create, update, set_status, delete) + v2 revert
# ---------------------------------------------------------------------------


def test_meal_plan_operations_update_set_status_delete_and_v2_revert(db_session: Session) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id
    today: date = seed["today"]
    tomorrow = today + timedelta(days=1)
    day_after = today + timedelta(days=2)

    plan = FoodPlanItem(
        id="plan-op-1",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=tomorrow,
        meal_type=MealType.DINNER,
        note="原备注",
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(plan)
    db_session.commit()

    def _plan_trusted(row: FoodPlanItem) -> dict[str, TrustedResolutionSource]:
        return trusted_sources_from_tool_output(
            tool_name="meal_plan.read_existing",
            tool_call_id="tc-mp",
            family_id=family_id,
            output={
                "items": [
                    {
                        "id": row.id,
                        "date": row.plan_date.isoformat(),
                        "mealType": row.meal_type.value if hasattr(row.meal_type, "value") else str(row.meal_type),
                        "title": "番茄炒蛋",
                        "foodId": row.food_id,
                        "status": row.status,
                        "rowVersion": int(row.row_version),
                    }
                ]
            },
        )

    # 1. UPDATE: move tomorrow dinner -> day_after lunch
    upd_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-u1",
                    "action": "update",
                    "targetId": plan.id,
                    "expectedRowVersion": int(plan.row_version),
                    "payload": {
                        "date": day_after.isoformat(),
                        "mealType": "lunch",
                        "foodId": seed["food_tomato"].id,
                        "reason": "原备注",
                    },
                }
            ]
        },
    )
    _, upd_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="meal_plan",
        payload=upd_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["operations[0].action"], "text": "把明天晚餐的番茄炒蛋改到后天午餐"},
                {"fields": ["operations[0].payload.date"], "text": "后天"},
                {"fields": ["operations[0].payload.mealType"], "text": "后天午餐"},
            ],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-mp", "entityId": plan.id}
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="把明天晚餐的番茄炒蛋改到后天午餐",
        trusted_resolution_sources=_plan_trusted(plan),
        authorization=_auth("meal_plan.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_plan.simple_create.v1"}),
    )
    assert upd_decision.route == "auto_execute"

    now = datetime.now(UTC)
    upd_receipt = execute_meal_plan_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="meal_plan",
            payload=upd_payload,
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-mp-upd",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert upd_receipt.revert_adapter_key == "meal_plan.simple_create.v1"
    assert upd_receipt.revert_context is not None
    assert upd_receipt.revert_context["schema_version"] == 2
    assert upd_receipt.revert_context["mode"] == "update"

    live_plan = db_session.get(FoodPlanItem, plan.id)
    assert live_plan is not None
    assert live_plan.plan_date == day_after and live_plan.meal_type == MealType.LUNCH

    # Revert update -> back to tomorrow dinner!
    op_upd = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-mp-upd",
        entity_ids=upd_receipt.entity_ids,
        adapter_key="meal_plan.simple_create.v1",
        revert_context=upd_receipt.revert_context,
    )
    SimplePlanRevertAdapter().revert(
        AIRevertContext(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            actor_role=UserRole.OWNER,
            operation=op_upd,
            now=now + timedelta(minutes=2),
        )
    )
    db_session.commit()
    live_plan = db_session.get(FoodPlanItem, plan.id)
    assert live_plan is not None
    assert live_plan.plan_date == tomorrow and live_plan.meal_type == MealType.DINNER

    # 2. SET_STATUS (planned -> skipped, omitting expectedRowVersion at proposal!)
    skip_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-s1",
                    "action": "set_status",
                    "targetId": live_plan.id,
                    "payload": {"status": "skipped", "reason": ""},
                }
            ]
        },
    )
    _, skip_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="meal_plan",
        payload=skip_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["operations[0].action", "operations[0].payload.status"], "text": "跳过明天晚餐的番茄炒蛋"}
            ],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-mp", "entityId": live_plan.id}
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="跳过明天晚餐的番茄炒蛋",
        trusted_resolution_sources=_plan_trusted(live_plan),
        authorization=_auth("meal_plan.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_plan.simple_create.v1"}),
    )
    assert skip_decision.route == "auto_execute"

    skip_receipt = execute_meal_plan_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="meal_plan",
            payload=skip_payload,
            concurrency_strategy="idempotent_set",
            operation_idempotency_key="idem-mp-skip",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert skip_receipt.revert_context is not None and skip_receipt.revert_context["mode"] == "set_status"
    live_plan = db_session.get(FoodPlanItem, plan.id)
    assert live_plan is not None and live_plan.status == "skipped"

    # Revert skip -> back to planned.
    op_skip = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-mp-skip",
        entity_ids=skip_receipt.entity_ids,
        adapter_key="meal_plan.simple_create.v1",
        revert_context=skip_receipt.revert_context,
    )
    SimplePlanRevertAdapter().revert(
        AIRevertContext(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            actor_role=UserRole.OWNER,
            operation=op_skip,
            now=now + timedelta(minutes=3),
        )
    )
    db_session.commit()
    live_plan = db_session.get(FoodPlanItem, plan.id)
    assert live_plan is not None and live_plan.status == "planned"

    # 3. DELETE -> reconstructs row + enqueues search index job on revert; blocked if slot reoccupied.
    del_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-d1",
                    "action": "delete",
                    "targetId": live_plan.id,
                    "expectedRowVersion": int(live_plan.row_version),
                    "payload": {"reason": ""},
                }
            ]
        },
    )
    _, del_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="meal_plan",
        payload=del_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["operations[0].action"], "text": "取消明天晚餐的番茄炒蛋计划"}
            ],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-mp", "entityId": live_plan.id}
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="取消明天晚餐的番茄炒蛋计划",
        trusted_resolution_sources=_plan_trusted(live_plan),
        authorization=_auth("meal_plan.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_plan.simple_create.v1"}),
    )
    assert del_decision.route == "auto_execute"

    del_receipt = execute_meal_plan_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="meal_plan",
            payload=del_payload,
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-mp-del",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert del_receipt.revert_context is not None and del_receipt.revert_context["mode"] == "delete"
    assert db_session.get(FoodPlanItem, plan.id) is None

    # Occupying the same planned slot blocks delete revert (OPEN-001).
    blocker = FoodPlanItem(
        id="plan-blocker",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=tomorrow,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(blocker)
    db_session.commit()

    op_del = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-mp-del",
        entity_ids=del_receipt.entity_ids,
        adapter_key="meal_plan.simple_create.v1",
        revert_context=del_receipt.revert_context,
    )
    with pytest.raises(AIRevertTargetChanged):
        SimplePlanRevertAdapter().revert(
            AIRevertContext(
                db=db_session,
                family_id=family_id,
                actor_user_id=user_id,
                actor_role=UserRole.OWNER,
                operation=op_del,
                now=now + timedelta(minutes=4),
            )
        )
    db_session.rollback()

    # Remove blocker -> delete revert reconstructs original FoodPlanItem + enqueues search reindex.
    db_session.delete(db_session.get(FoodPlanItem, blocker.id))
    db_session.commit()
    rev_del = SimplePlanRevertAdapter().revert(
        AIRevertContext(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            actor_role=UserRole.OWNER,
            operation=op_del,
            now=now + timedelta(minutes=5),
        )
    )
    db_session.commit()
    assert rev_del.entities[0]["operation"] == "create"
    restored = db_session.get(FoodPlanItem, plan.id)
    assert restored is not None
    assert restored.plan_date == tomorrow and restored.meal_type == MealType.DINNER and restored.note == "原备注"
    reindex_job = db_session.scalar(
        select(SearchIndexJob).where(
            SearchIndexJob.family_id == family_id,
            SearchIndexJob.entity_type == "meal_plan",
            SearchIndexJob.entity_id == plan.id,
        )
    )
    assert reindex_job is not None


def test_meal_plan_delete_rejects_cook_log_referenced_plan_and_recent_titles(db_session: Session) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id
    tomorrow = seed["today"] + timedelta(days=1)

    recipe = Recipe(
        id="rec-1",
        family_id=family_id,
        title="番茄炒蛋",
        servings=2,
        prep_minutes=15,
        difficulty=Difficulty.EASY,
        created_by=user_id,
        updated_by=user_id,
    )
    plan = FoodPlanItem(
        id="plan-cook-ref",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=tomorrow,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    cook_log = RecipeCookLog(
        id="cook-1",
        family_id=family_id,
        recipe_id=recipe.id,
        food_plan_item_id=plan.id,
        cook_date=tomorrow,
        meal_type=MealType.DINNER,
        servings=Decimal("2"),
        status="reverted",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add_all([recipe, plan, cook_log])
    db_session.commit()

    trusted = trusted_sources_from_tool_output(
        tool_name="meal_plan.read_existing",
        tool_call_id="tc-ref",
        family_id=family_id,
        output={
            "items": [
                {
                    "id": plan.id,
                    "date": tomorrow.isoformat(),
                    "mealType": "dinner",
                    "title": "番茄炒蛋",
                    "foodId": seed["food_tomato"].id,
                    "status": "planned",
                    "rowVersion": int(plan.row_version),
                }
            ]
        },
    )
    del_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-dref",
                    "action": "delete",
                    "targetId": plan.id,
                    "expectedRowVersion": int(plan.row_version),
                    "payload": {"reason": ""},
                }
            ]
        },
    )
    _, decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="meal_plan",
        payload=del_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [{"fields": ["operations[0].action"], "text": "取消明天晚餐的番茄炒蛋计划"}],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-ref", "entityId": plan.id}
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="取消明天晚餐的番茄炒蛋计划",
        trusted_resolution_sources=trusted,
        authorization=_auth("meal_plan.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_plan.simple_create.v1"}),
    )
    assert decision.route == "manual_confirmation"

    # Manual delete executes but does NOT capture revert context when cook log references it.
    now = datetime.now(UTC)
    receipt = execute_meal_plan_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="meal_plan",
            payload=del_payload,
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-cook-ref-del",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert receipt.revert_adapter_key is None
    assert receipt.revert_context is None

    # Verify recent.py titles for new modes.
    draft_skip = AITaskDraft(
        id="d-title-skip",
        family_id=family_id,
        conversation_id="conv-t1",
        draft_type="meal_plan",
        status="executed",
        payload={
            "operations": [
                {"action": "set_status", "before": {"title": "番茄炒蛋"}, "payload": {"status": "skipped"}}
            ]
        },
        created_by=user_id,
    )
    op_skip = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id=draft_skip.id,
        entity_ids=("p1",),
        adapter_key="meal_plan.simple_create.v1",
        revert_context={"schema_version": 2, "mode": "set_status", "items": []},
    )
    title, summary = _standalone_title_and_summary(op_skip, draft_skip)
    assert title == "跳过计划：番茄炒蛋"
    assert summary == "自动执行"

    draft_shop_del = AITaskDraft(
        id="d-title-sdel",
        family_id=family_id,
        conversation_id="conv-t1",
        draft_type="shopping_list",
        status="executed",
        payload={"operations": [{"action": "delete"}, {"action": "delete"}]},
        created_by=user_id,
    )
    op_shop_del = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id=draft_shop_del.id,
        entity_ids=("s1", "s2"),
        adapter_key="shopping_list.safe_write.v1",
        revert_context={"schema_version": 1, "mode": "delete", "items": []},
    )
    shop_title, _ = _standalone_title_and_summary(op_shop_del, draft_shop_del)
    assert shop_title == "删除购物项（2 项）"


def test_tier1_no_change_recheck_and_red_team_intent_guards(db_session: Session) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id
    tomorrow = seed["today"] + timedelta(days=1)

    # 1. meal_plan_operation.v1 create -> auto_execute -> v2 add revert
    create_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-c1",
                    "action": "create",
                    "payload": {
                        "date": tomorrow.isoformat(),
                        "mealType": "dinner",
                        "foodId": seed["food_tomato"].id,
                    },
                }
            ]
        },
    )
    trusted_food = trusted_sources_from_tool_output(
        tool_name="catalog.resolve",
        tool_call_id="tc-food-c1",
        family_id=family_id,
        output={
            "kind": "food",
            "results": [
                {
                    "name": "番茄炒蛋",
                    "status": "exact",
                    "candidates": [{"id": seed["food_tomato"].id, "name": "番茄炒蛋", "matchType": "exact"}],
                }
            ],
        },
    )
    _, create_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="meal_plan",
        payload=create_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["operations[0].action"], "text": "安排明天晚餐番茄炒蛋"},
                {"fields": ["operations[0].payload.date"], "text": "明天"},
                {"fields": ["operations[0].payload.mealType"], "text": "晚餐"},
            ],
            "resolutionSources": [
                {
                    "fields": ["operations[0].payload.foodId"],
                    "kind": "tool_result",
                    "referenceId": "tc-food-c1",
                    "entityId": seed["food_tomato"].id,
                }
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="安排明天晚餐番茄炒蛋",
        trusted_resolution_sources=trusted_food,
        authorization=_auth("meal_plan.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_plan.simple_create.v1"}),
    )
    assert create_decision.route == "auto_execute"

    now = datetime.now(UTC)
    create_receipt = execute_meal_plan_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="meal_plan",
            payload=create_payload,
            concurrency_strategy="insert",
            operation_idempotency_key="idem-mp-op-create",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert create_receipt.revert_context is not None
    assert create_receipt.revert_context["schema_version"] == 2
    assert create_receipt.revert_context["mode"] == "add"
    created_plan_id = create_receipt.entity_ids[0]

    # Same meal_plan_operation.v1 create now routes to no_change + passes recheck_no_change_under_lock.
    ev_nc, nc_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="meal_plan",
        payload=create_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["operations[0].action"], "text": "安排明天晚餐番茄炒蛋"},
                {"fields": ["operations[0].payload.date"], "text": "明天"},
                {"fields": ["operations[0].payload.mealType"], "text": "晚餐"},
            ],
            "resolutionSources": [
                {
                    "fields": ["operations[0].payload.foodId"],
                    "kind": "tool_result",
                    "referenceId": "tc-food-c1",
                    "entityId": seed["food_tomato"].id,
                }
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="安排明天晚餐番茄炒蛋",
        trusted_resolution_sources=trusted_food,
        authorization=_auth("meal_plan.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_plan.simple_create.v1"}),
    )
    assert nc_decision.route == "no_change"

    # Past-tense red-team guards for delete/skip/complete MUST fail closed.
    created_plan = db_session.get(FoodPlanItem, created_plan_id)
    assert created_plan is not None
    plan_trusted = trusted_sources_from_tool_output(
        tool_name="meal_plan.read_existing",
        tool_call_id="tc-rt-plan",
        family_id=family_id,
        output={
            "items": [
                {
                    "id": created_plan.id,
                    "date": tomorrow.isoformat(),
                    "mealType": "dinner",
                    "title": "番茄炒蛋",
                    "foodId": seed["food_tomato"].id,
                    "status": "planned",
                    "rowVersion": int(created_plan.row_version),
                }
            ]
        },
    )
    skip_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-rt-skip",
                    "action": "set_status",
                    "targetId": created_plan.id,
                    "payload": {"status": "skipped", "reason": ""},
                }
            ]
        },
    )
    for bad_message in (
        "明天晚餐的番茄炒蛋已经跳过了",
        "把明天晚餐的番茄炒蛋恢复待做",
        "要不要跳过明天晚餐的番茄炒蛋？",
    ):
        _, bad_decision = auto_execution_policy_registry.evaluate_draft(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            draft_type="meal_plan",
            payload=skip_payload,
            evidence_input={
                "intentClarity": "explicit_complete",
                "sourceQuotes": [
                    {"fields": ["operations[0].action", "operations[0].payload.status"], "text": bad_message}
                ],
                "resolutionSources": [
                    {
                        "fields": ["operations[0].targetId"],
                        "kind": "tool_result",
                        "referenceId": "tc-rt-plan",
                        "entityId": created_plan.id,
                    }
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            current_message=bad_message,
            trusted_resolution_sources=plan_trusted,
            authorization=_auth("meal_plan.simple_create"),
            auto_execution_attempted=False,
            has_continuation=False,
            is_composite=False,
            has_external_side_effect=False,
            registered_revert_adapters=frozenset({"meal_plan.simple_create.v1"}),
        )
        assert bad_decision.route == "manual_confirmation", bad_message

    # Revert v2 add deletes the created FoodPlanItem cleanly.
    op_add = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-mp-op-create",
        entity_ids=create_receipt.entity_ids,
        adapter_key="meal_plan.simple_create.v1",
        revert_context=create_receipt.revert_context,
    )
    SimplePlanRevertAdapter().revert(
        AIRevertContext(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            actor_role=UserRole.OWNER,
            operation=op_add,
            now=now + timedelta(minutes=2),
        )
    )
    db_session.commit()
    assert db_session.get(FoodPlanItem, created_plan_id) is None

    # 2. Untracked shopping item delete-revert fails closed if a new open item for same ingredient exists.
    salt_item = ShoppingListItem(
        id="shop-salt-del",
        family_id=family_id,
        ingredient_id=seed["ing_salt"].id,
        title="食盐",
        quantity=Decimal("1.00"),
        unit="袋",
        quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        display_label="需要补充",
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(salt_item)
    db_session.commit()
    salt_del_payload = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {
                    "operationId": "op-dsalt",
                    "action": "delete",
                    "targetId": salt_item.id,
                    "expectedRowVersion": 1,
                    "payload": {"reason": ""},
                }
            ]
        },
    )
    salt_del_receipt = execute_shopping_list_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="shopping_list",
            payload=salt_del_payload,
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-salt-del",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert salt_del_receipt.revert_context is not None

    # Someone adds a new open untracked salt shopping item in the meantime -> revert must fail closed!
    db_session.add(
        ShoppingListItem(
            id="shop-salt-new",
            family_id=family_id,
            ingredient_id=seed["ing_salt"].id,
            title="食盐",
            quantity=Decimal("1.00"),
            unit="袋",
            quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            display_label="需要补充",
            done=False,
            created_by=user_id,
            updated_by=user_id,
        )
    )
    db_session.commit()
    op_salt_del = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-salt-del",
        entity_ids=salt_del_receipt.entity_ids,
        adapter_key="shopping_list.safe_write.v1",
        revert_context=salt_del_receipt.revert_context,
    )
    with pytest.raises(AIRevertTargetChanged):
        ShoppingSafeWriteRevertAdapter().revert(
            AIRevertContext(
                db=db_session,
                family_id=family_id,
                actor_user_id=user_id,
                actor_role=UserRole.OWNER,
                operation=op_salt_del,
                now=now + timedelta(minutes=2),
            )
        )

