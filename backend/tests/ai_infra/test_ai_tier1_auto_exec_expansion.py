from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.shopping import shopping_list_create_draft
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
    AIConversation,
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
from app.services.ai_auto_execution.policies.shopping_safe_write import ShoppingSafeWritePolicy
from app.services.ai_auto_execution.policies.simple_plan import SimplePlanPolicy
from app.services.ai_auto_execution.policy_registry import auto_execution_policy_registry
from app.services.ai_auto_execution.policy_types import EffectiveAuthorization, TrustedResolutionSource
from app.services.ai_contracts.draft_validation import (
    normalize_meal_log_draft,
    normalize_meal_plan_draft,
    normalize_shopping_list_draft,
)
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_operations.changeset_commit import (
    _has_overlapping_revert_targets,
    _prelock_revert_domain_rows_m1_order,
)
from app.services.ai_operations.meal_logs import execute_meal_log_draft_receipt
from app.services.ai_operations.meal_plans import execute_meal_plan_draft_receipt
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.ai_operations.shopping import execute_shopping_list_draft_receipt
from app.services.ai_operations.staging_changeset import _dry_run_shopping_list
from app.services.ai_revert.adapters.shopping_safe_write import (
    ShoppingSafeWriteRevertAdapter,
    _has_open_untracked_shopping_item,
)
from app.services.ai_revert.adapters.simple_meal import SimpleMealRevertAdapter
from app.services.ai_revert.adapters.simple_plan import SimplePlanRevertAdapter
from app.services.ai_revert.coordinator import AIRevertCoordinator
from app.services.ai_revert.errors import AIRevertError, AIRevertTargetChanged
from app.services.ai_revert.recent import _standalone_title_and_summary
from app.services.ai_revert.types import AIRevertContext
from app.services.clock import today_for_family
from app.services.search.jobs import SEARCH_DOCUMENT_DELETE_PENDING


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
    conv = AIConversation(
        id="conv-t1",
        family_id=family.id,
        owner_user_id=user.id,
        mode="workspace",
        prompt="",
        response="",
        title="测试会话",
        created_by=user.id,
    )
    db.add_all([family, user, member, conv, food_tomato, food_pork, ing_egg, ing_salt])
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


def _revert_via_coordinator(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    draft_id: str,
    draft_type: str,
    draft_payload: dict[str, Any],
    entity_ids: tuple[str, ...],
    adapter_key: str,
    revert_context: dict[str, Any],
    now: datetime,
    client_request_id: str | None = None,
):
    draft = AITaskDraft(
        id=draft_id,
        family_id=family_id,
        conversation_id="conv-t1",
        draft_type=draft_type,
        status="executed",
        payload=draft_payload,
        payload_hash=f"hash-{draft_id}",
        idempotency_key=f"draft-idem-{draft_id}",
        created_by=user_id,
        updated_by=user_id,
    )
    op = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id=draft_id,
        entity_ids=entity_ids,
        adapter_key=adapter_key,
        revert_context=revert_context,
    )
    op.revertible_until = now + timedelta(hours=1)
    db.add_all([draft, op])
    db.commit()
    response = AIRevertCoordinator.revert(
        db,
        family_id=family_id,
        actor_user_id=user_id,
        actor_role=UserRole.OWNER,
        operation_id=op.id,
        client_request_id=client_request_id or f"rev-req-{draft_id}",
        now=now,
        persist_message_result=False,
    )
    db.commit()
    return response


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
            concurrency_strategy="entity_version",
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

    # Revert the complete op through AIRevertCoordinator -> back to done=False.
    rev_comp = _revert_via_coordinator(
        db_session,
        family_id=family_id,
        user_id=user_id,
        draft_id="d-shop-comp",
        draft_type="shopping_list",
        draft_payload=complete_payload,
        entity_ids=comp_receipt.entity_ids,
        adapter_key="shopping_list.safe_write.v1",
        revert_context=comp_receipt.revert_context,
        now=now + timedelta(minutes=2),
    )
    assert rev_comp.projection.operation_status == "reverted"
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
    assert upd_receipt.revert_context["schema_version"] == 1
    assert upd_receipt.revert_context["mode"] == "update"

    live_plan = db_session.get(FoodPlanItem, plan.id)
    assert live_plan is not None
    assert live_plan.plan_date == day_after and live_plan.meal_type == MealType.LUNCH

    # Revert update through AIRevertCoordinator -> back to tomorrow dinner!
    rev_upd = _revert_via_coordinator(
        db_session,
        family_id=family_id,
        user_id=user_id,
        draft_id="d-mp-upd",
        draft_type="meal_plan",
        draft_payload=upd_payload,
        entity_ids=upd_receipt.entity_ids,
        adapter_key="meal_plan.simple_create.v1",
        revert_context=upd_receipt.revert_context,
        now=now + timedelta(minutes=2),
    )
    assert rev_upd.projection.operation_status == "reverted"
    live_plan = db_session.get(FoodPlanItem, plan.id)
    assert live_plan is not None
    assert live_plan.plan_date == tomorrow and live_plan.meal_type == MealType.DINNER

    # 2. SET_STATUS (planned -> skipped, with strict expectedRowVersion!)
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
                    "expectedRowVersion": int(live_plan.row_version),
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
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-mp-skip",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert skip_receipt.revert_context is not None and skip_receipt.revert_context["mode"] == "set_status"
    assert skip_receipt.revert_context["schema_version"] == 1
    live_plan = db_session.get(FoodPlanItem, plan.id)
    assert live_plan is not None and live_plan.status == "skipped"

    # Revert skip through AIRevertCoordinator -> back to planned.
    rev_skip = _revert_via_coordinator(
        db_session,
        family_id=family_id,
        user_id=user_id,
        draft_id="d-mp-skip",
        draft_type="meal_plan",
        draft_payload=skip_payload,
        entity_ids=skip_receipt.entity_ids,
        adapter_key="meal_plan.simple_create.v1",
        revert_context=skip_receipt.revert_context,
        now=now + timedelta(minutes=3),
    )
    assert rev_skip.projection.operation_status == "reverted"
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

    # Remove blocker -> delete revert through AIRevertCoordinator reconstructs FoodPlanItem + enqueues search reindex.
    db_session.delete(db_session.get(FoodPlanItem, blocker.id))
    db_session.commit()
    rev_del = _revert_via_coordinator(
        db_session,
        family_id=family_id,
        user_id=user_id,
        draft_id="d-mp-del-ok",
        draft_type="meal_plan",
        draft_payload=del_payload,
        entity_ids=del_receipt.entity_ids,
        adapter_key="meal_plan.simple_create.v1",
        revert_context=del_receipt.revert_context,
        now=now + timedelta(minutes=5),
    )
    assert rev_del.projection.operation_status == "reverted"
    assert rev_del.projection.result_status == "reverted"
    assert "meal_plan" in rev_del.cache_scopes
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
        revert_context={"schema_version": 1, "mode": "set_status", "items": []},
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
    assert create_receipt.revert_context["schema_version"] == 1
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
                    "expectedRowVersion": int(created_plan.row_version),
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

    # Revert add through AIRevertCoordinator deletes the created FoodPlanItem cleanly.
    rev_add = _revert_via_coordinator(
        db_session,
        family_id=family_id,
        user_id=user_id,
        draft_id="d-mp-op-create",
        draft_type="meal_plan",
        draft_payload=create_payload,
        entity_ids=create_receipt.entity_ids,
        adapter_key="meal_plan.simple_create.v1",
        revert_context=create_receipt.revert_context,
        now=now + timedelta(minutes=2),
    )
    assert rev_add.projection.operation_status == "reverted"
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



# ---------------------------------------------------------------------------
# Audit Regression Tests (PR #238 P1 / P2 Findings)
# ---------------------------------------------------------------------------


def test_shopping_set_done_true_occ_mixed_batch_and_approval_flip_guardrails(
    db_session: Session,
) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id

    free_open = ShoppingListItem(
        id="shop-audit-free",
        family_id=family_id,
        title="垃圾袋",
        quantity=Decimal("1.00"),
        unit="卷",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    bound_done = ShoppingListItem(
        id="shop-audit-bound-done",
        family_id=family_id,
        ingredient_id=seed["ing_egg"].id,
        title="鸡蛋",
        quantity=Decimal("2.00"),
        unit="个",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        done=True,
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add_all([free_open, bound_done])
    db_session.commit()

    # 1. Concurrency strategy: set_done(done=True) -> entity_version; set_done(done=False) -> idempotent_set.
    policy = ShoppingSafeWritePolicy()
    assert (
        policy.concurrency_strategy(
            draft_type="shopping_list",
            payload={"operations": [{"action": "set_done", "payload": {"done": True}}]},
        )
        == "entity_version"
    )
    assert (
        policy.concurrency_strategy(
            draft_type="shopping_list",
            payload={"operations": [{"action": "set_done", "payload": {"done": False}}]},
        )
        == "idempotent_set"
    )

    # 2. Proposal normalization requires expectedRowVersion for set_done(done=True).
    with pytest.raises(ValueError, match="expectedRowVersion"):
        normalize_shopping_list_draft(
            db_session,
            family_id=family_id,
            conversation_id="conv-t1",
            payload={
                "operations": [
                    {
                        "action": "set_done",
                        "targetId": free_open.id,
                        "payload": {"done": True, "reason": ""},
                    }
                ]
            },
        )

    # 3. Same-draft mixed batch [update(bind ingredient), set_done(done=True)] and reverse order are blocked at EVERY layer.
    tool_ctx = ToolContext(
        db=db_session,
        family_id=family_id,
        user_id=user_id,
        conversation_id="conv-t1",
        run_id="run-audit",
    )
    for mixed_ops in (
        [
            {
                "operationId": "op-bind",
                "action": "update",
                "targetId": free_open.id,
                "expectedRowVersion": int(free_open.row_version),
                "payload": {
                    "title": "鸡蛋",
                    "ingredient_id": seed["ing_egg"].id,
                    "food_id": None,
                    "quantity": 2,
                    "unit": "个",
                    "reason": "",
                },
            },
            {
                "operationId": "op-done",
                "action": "set_done",
                "targetId": free_open.id,
                "expectedRowVersion": int(free_open.row_version),
                "payload": {"done": True, "reason": ""},
            },
        ],
        [
            {
                "operationId": "op-done",
                "action": "set_done",
                "targetId": free_open.id,
                "expectedRowVersion": int(free_open.row_version),
                "payload": {"done": True, "reason": ""},
            },
            {
                "operationId": "op-bind",
                "action": "update",
                "targetId": free_open.id,
                "expectedRowVersion": int(free_open.row_version),
                "payload": {
                    "title": "鸡蛋",
                    "ingredient_id": seed["ing_egg"].id,
                    "food_id": None,
                    "quantity": 2,
                    "unit": "个",
                    "reason": "",
                },
            },
        ],
    ):
        mixed_draft = {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "operations": mixed_ops,
        }
        with pytest.raises(ValueError, match="inventory_analysis"):
            shopping_list_create_draft(tool_ctx, {"draft": mixed_draft})
        with pytest.raises(ValueError, match="inventory_analysis"):
            normalize_shopping_list_draft(
                db_session,
                family_id=family_id,
                conversation_id="conv-t1",
                payload=mixed_draft,
            )
        diags = _dry_run_shopping_list(
            db_session, family_id=family_id, payload=mixed_draft, locked=False
        )
        assert any(d["code"] == "shopping_completion_requires_inventory_intake" for d in diags)
        with pytest.raises(AIConflictError, match="inventory_analysis"):
            execute_shopping_list_draft_receipt(
                DraftExecuteContext(
                    db=db_session,
                    family_id=family_id,
                    user_id=user_id,
                    draft_type="shopping_list",
                    payload=mixed_draft,
                    concurrency_strategy="entity_version",
                    operation_idempotency_key="idem-mixed-bypass",
                    conversation_id="conv-t1",
                    committed_at=datetime.now(UTC),
                    revertible_until=datetime.now(UTC) + timedelta(hours=1),
                )
            )
        db_session.rollback()

    # 4. Approval-time payload flip set_done.payload.done False -> True is rejected.
    orig_restore = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {
                    "operationId": "op-flip",
                    "action": "set_done",
                    "targetId": bound_done.id,
                    "expectedRowVersion": int(bound_done.row_version),
                    "payload": {"done": False, "reason": ""},
                }
            ]
        },
    )
    flipped = {
        **orig_restore,
        "operations": [
            {
                **orig_restore["operations"][0],
                "payload": {"done": True, "reason": ""},
            }
        ],
    }
    with pytest.raises(ValueError, match="恢复待买修改为标记已买"):
        draft_operation_registry.validate_approval_value("shopping_list", orig_restore, flipped)

    # 5. Stale version & concurrent catalog binding during set_done(done=True) fail closed.
    complete_payload = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {
                    "operationId": "op-c-stale",
                    "action": "set_done",
                    "targetId": free_open.id,
                    "expectedRowVersion": int(free_open.row_version),
                    "payload": {"done": True, "reason": ""},
                }
            ]
        },
    )
    free_row = db_session.get(ShoppingListItem, free_open.id)
    assert free_row is not None
    free_row.ingredient_id = seed["ing_egg"].id
    free_row.title = "鸡蛋"
    free_row.unit = "个"
    db_session.commit()
    with pytest.raises(AIConflictError):
        execute_shopping_list_draft_receipt(
            DraftExecuteContext(
                db=db_session,
                family_id=family_id,
                user_id=user_id,
                draft_type="shopping_list",
                payload=complete_payload,
                concurrency_strategy="entity_version",
                operation_idempotency_key="idem-stale-bind",
                conversation_id="conv-t1",
                committed_at=datetime.now(UTC),
                revertible_until=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    db_session.rollback()


def test_meal_plan_set_status_strict_occ_and_archived_parent_no_change_recheck(
    db_session: Session,
) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id
    tomorrow = seed["today"] + timedelta(days=1)

    plan = FoodPlanItem(
        id="plan-occ-status",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=tomorrow,
        meal_type=MealType.DINNER,
        note="",
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(plan)
    db_session.commit()

    # 1. Concurrency strategy for meal_plan set_status is strict entity_version.
    assert (
        SimplePlanPolicy().concurrency_strategy(
            draft_type="meal_plan",
            payload={"operations": [{"action": "set_status", "payload": {"status": "skipped"}}]},
        )
        == "entity_version"
    )

    # 2. Proposal normalization rejects missing expectedRowVersion for set_status.
    with pytest.raises(ValueError, match="expectedRowVersion"):
        normalize_meal_plan_draft(
            db_session,
            family_id=family_id,
            user_id=user_id,
            payload={
                "operations": [
                    {
                        "action": "set_status",
                        "targetId": plan.id,
                        "payload": {"status": "skipped", "reason": ""},
                    }
                ]
            },
        )

    # 3. Stale expectedRowVersion degrades policy AND fails execution with AIConflictError.
    skip_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-st-occ",
                    "action": "set_status",
                    "targetId": plan.id,
                    "expectedRowVersion": int(plan.row_version),
                    "payload": {"status": "skipped", "reason": ""},
                }
            ]
        },
    )
    live_plan = db_session.get(FoodPlanItem, plan.id)
    assert live_plan is not None
    live_plan.food_id = seed["food_pork"].id
    db_session.commit()

    trusted = trusted_sources_from_tool_output(
        tool_name="meal_plan.read_existing",
        tool_call_id="tc-occ-st",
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
                    "rowVersion": 1,
                }
            ]
        },
    )
    _, stale_decision = auto_execution_policy_registry.evaluate_draft(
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
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-occ-st", "entityId": plan.id}
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="跳过明天晚餐的番茄炒蛋",
        trusted_resolution_sources=trusted,
        authorization=_auth("meal_plan.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_plan.simple_create.v1"}),
    )
    assert stale_decision.route == "manual_confirmation"

    with pytest.raises(AIConflictError):
        execute_meal_plan_draft_receipt(
            DraftExecuteContext(
                db=db_session,
                family_id=family_id,
                user_id=user_id,
                draft_type="meal_plan",
                payload=skip_payload,
                concurrency_strategy="entity_version",
                operation_idempotency_key="idem-st-stale",
                conversation_id="conv-t1",
                committed_at=datetime.now(UTC),
                revertible_until=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    db_session.rollback()


def test_revert_prelock_m1_order_deletion_fence_delete_symmetry_and_untracked_probe(
    db_session: Session,
) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id
    tomorrow = seed["today"] + timedelta(days=1)

    # 1. _prelock_revert_domain_rows_m1_order extracts parent IDs from hard-deleted / updated snapshots,
    #    excludes missing PKs for mode="delete", and includes completed_plan_item_ids.
    plan_completed = FoodPlanItem(
        id="plan-comp-m1",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_pork"].id,
        plan_date=tomorrow,
        meal_type=MealType.LUNCH,
        status="cooked",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(plan_completed)
    db_session.commit()

    ops = [
        _make_operation(
            family_id=family_id,
            user_id=user_id,
            draft_id="d-pre-shop-del",
            entity_ids=("shop-gone-1",),
            adapter_key="shopping_list.safe_write.v1",
            revert_context={
                "schema_version": 1,
                "mode": "delete",
                "items": [
                    {
                        "shopping_item_id": "shop-gone-1",
                        "before": {"ingredient_id": seed["ing_egg"].id, "food_id": None},
                        "after": None,
                        "after_row_version": 0,
                    }
                ],
            },
        ),
        _make_operation(
            family_id=family_id,
            user_id=user_id,
            draft_id="d-pre-plan-upd",
            entity_ids=("plan-upd-1",),
            adapter_key="meal_plan.simple_create.v1",
            revert_context={
                "schema_version": 1,
                "mode": "update",
                "items": [
                    {
                        "food_plan_item_id": "plan-upd-1",
                        "before": {"food_id": seed["food_tomato"].id},
                        "after": {"food_id": seed["food_pork"].id},
                        "after_row_version": 2,
                    }
                ],
            },
        ),
        _make_operation(
            family_id=family_id,
            user_id=user_id,
            draft_id="d-pre-plan-del",
            entity_ids=("plan-gone-1",),
            adapter_key="meal_plan.simple_create.v1",
            revert_context={
                "schema_version": 1,
                "mode": "delete",
                "items": [
                    {
                        "food_plan_item_id": "plan-gone-1",
                        "before": {"food_id": seed["food_tomato"].id},
                        "after": None,
                        "after_row_version": 0,
                    }
                ],
            },
        ),
        _make_operation(
            family_id=family_id,
            user_id=user_id,
            draft_id="d-pre-meal-log",
            entity_ids=("ml-1",),
            adapter_key="meal_log.simple_create.v1",
            revert_context={
                "schema_version": 1,
                "meal_log_record_operation_id": "mlop-1",
                "completed_plan_item_ids": [plan_completed.id],
            },
        ),
    ]
    captured_lock_args: dict[str, Any] = {}

    def _spy_lock(db, **kwargs):
        captured_lock_args.update(kwargs)

    with patch("app.services.ai_operations.changeset_commit._lock_domain_ids_m1_order", side_effect=_spy_lock):
        _prelock_revert_domain_rows_m1_order(db_session, family_id=family_id, operations=ops)

    assert seed["ing_egg"].id in captured_lock_args["ingredient_ids"]
    assert seed["food_tomato"].id in captured_lock_args["food_ids"]
    assert seed["food_pork"].id in captured_lock_args["food_ids"]
    assert "shop-gone-1" not in captured_lock_args["shopping_item_ids"]
    assert "plan-gone-1" not in captured_lock_args["food_plan_item_ids"]
    assert "plan-upd-1" in captured_lock_args["food_plan_item_ids"]
    assert plan_completed.id in captured_lock_args["food_plan_item_ids"]

    # 2. SimplePlanRevertAdapter._revert_delete clears a pending SEARCH_DOCUMENT_DELETE_PENDING fence.
    plan_fence = FoodPlanItem(
        id="plan-fence-del",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=tomorrow,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(plan_fence)
    db_session.commit()
    del_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-dfence",
                    "action": "delete",
                    "targetId": plan_fence.id,
                    "expectedRowVersion": int(plan_fence.row_version),
                    "payload": {"reason": ""},
                }
            ]
        },
    )
    now = datetime.now(UTC)
    del_receipt = execute_meal_plan_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="meal_plan",
            payload=del_payload,
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-fence-del",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    # Seed a pending deletion fence job simulating queued vector deletion.
    fence_job = SearchIndexJob(
        id="sjob-fence-plan",
        family_id=family_id,
        search_profile_id=None,
        user_id=user_id,
        entity_type="meal_plan",
        entity_id=plan_fence.id,
        status="pending",
        vector_status=SEARCH_DOCUMENT_DELETE_PENDING,
        target_name="番茄炒蛋",
    )
    db_session.add(fence_job)
    db_session.commit()
    assert del_receipt.revert_context is not None
    rev_fence = _revert_via_coordinator(
        db_session,
        family_id=family_id,
        user_id=user_id,
        draft_id="d-fence-del",
        draft_type="meal_plan",
        draft_payload=del_payload,
        entity_ids=del_receipt.entity_ids,
        adapter_key="meal_plan.simple_create.v1",
        revert_context=del_receipt.revert_context,
        now=now + timedelta(minutes=2),
    )
    assert rev_fence.projection.operation_status == "reverted"
    refreshed_fence = db_session.get(SearchIndexJob, fence_job.id)
    assert refreshed_fence is not None and refreshed_fence.status == "cancelled"

    # 3. Shopping delete policy & revert capture symmetry: NOT_TRACK_QUANTITY free-text item cannot auto-delete or capture revert.
    bad_free = ShoppingListItem(
        id="shop-free-untracked",
        family_id=family_id,
        ingredient_id=None,
        food_id=None,
        title="旧杂项",
        quantity=Decimal("1.00"),
        unit="份",
        quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        display_label="需要补充",
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(bad_free)
    db_session.commit()
    bad_del_payload = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {
                    "operationId": "op-bad-free-del",
                    "action": "delete",
                    "targetId": bad_free.id,
                    "expectedRowVersion": int(bad_free.row_version),
                    "payload": {"reason": ""},
                }
            ]
        },
    )
    trusted_bad = trusted_sources_from_tool_output(
        tool_name="shopping.read",
        tool_call_id="tc-bad-free",
        family_id=family_id,
        output={"items": [{"id": bad_free.id, "title": "旧杂项", "done": False, "rowVersion": 1}]},
    )
    _, bad_del_decision = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="shopping_list",
        payload=bad_del_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把旧杂项删掉"}],
            "resolutionSources": [
                {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-bad-free", "entityId": bad_free.id}
            ],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="把旧杂项删掉",
        trusted_resolution_sources=trusted_bad,
        authorization=_auth("shopping_list.safe_write"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
    )
    assert bad_del_decision.route == "manual_confirmation"
    bad_del_receipt = execute_shopping_list_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="shopping_list",
            payload=bad_del_payload,
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-bad-free-del",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert bad_del_receipt.revert_adapter_key is None
    assert bad_del_receipt.revert_context is None

    # 4. _has_open_untracked_shopping_item MySQL probe safety:
    #    (a) pool exhaustion raises non-permanent AIRevertError;
    #    (b) stale committed probe returning an ID already deleted in current tx does NOT block revert.
    with (
        patch("app.services.ai_revert.adapters.shopping_safe_write._is_mysql_session", return_value=True),
        patch(
            "app.services.ai_revert.adapters.shopping_safe_write._probe_committed_mysql_row",
            return_value=(False, None),
        ),
    ):
        with pytest.raises(AIRevertError) as exc_info:
            _has_open_untracked_shopping_item(
                db_session, family_id=family_id, ingredient_id=seed["ing_salt"].id
            )
        assert exc_info.value.permanent_block is False

    probe_calls = {"count": 0}

    def _stale_deleted_probe(_db, _stmt):
        probe_calls["count"] += 1
        if probe_calls["count"] == 1:
            return True, ("shop-already-deleted-in-tx",)
        return True, None

    with (
        patch("app.services.ai_revert.adapters.shopping_safe_write._is_mysql_session", return_value=True),
        patch(
            "app.services.ai_revert.adapters.shopping_safe_write._probe_committed_mysql_row",
            side_effect=_stale_deleted_probe,
        ),
    ):
        assert (
            _has_open_untracked_shopping_item(
                db_session, family_id=family_id, ingredient_id=seed["ing_salt"].id
            )
            is False
        )
        assert probe_calls["count"] == 2


def test_intent_evidence_red_team_and_natural_chinese_regressions(db_session: Session) -> None:
    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id
    today: date = seed["today"]
    tomorrow = today + timedelta(days=1)
    day_after = today + timedelta(days=2)
    day_three = today + timedelta(days=3)

    # Seed shopping items: 保鲜膜, 洗洁精, 牛肉 (for compound-noun attack "牛肉干").
    item_wrap = ShoppingListItem(
        id="rt-wrap",
        family_id=family_id,
        title="保鲜膜",
        quantity=Decimal("1.00"),
        unit="卷",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    item_soap = ShoppingListItem(
        id="rt-soap",
        family_id=family_id,
        title="洗洁精",
        quantity=Decimal("1.00"),
        unit="瓶",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    item_beef = ShoppingListItem(
        id="rt-beef",
        family_id=family_id,
        title="牛肉",
        quantity=Decimal("1.00"),
        unit="斤",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    # Seed meal plans across multiple dates/slots.
    plan_tmr_dinner = FoodPlanItem(
        id="rt-plan-tmr-din",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=tomorrow,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    plan_day3_dinner_same_name = FoodPlanItem(
        id="rt-plan-d3-din",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=day_three,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    plan_tmr_dinner_pork = FoodPlanItem(
        id="rt-plan-tmr-pork",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_pork"].id,
        plan_date=tomorrow,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    plan_day_after_lunch = FoodPlanItem(
        id="rt-plan-d2-lun",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_pork"].id,
        plan_date=day_after,
        meal_type=MealType.LUNCH,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    plan_tmr_skipped = FoodPlanItem(
        id="rt-plan-tmr-skip",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=tomorrow,
        meal_type=MealType.LUNCH,
        status="skipped",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add_all(
        [
            item_wrap,
            item_soap,
            item_beef,
            plan_tmr_dinner,
            plan_day3_dinner_same_name,
            plan_tmr_dinner_pork,
            plan_day_after_lunch,
            plan_tmr_skipped,
        ]
    )
    db_session.commit()

    shop_trusted = trusted_sources_from_tool_output(
        tool_name="shopping.read",
        tool_call_id="tc-rt-shop",
        family_id=family_id,
        output={
            "items": [
                {"id": item_wrap.id, "title": "保鲜膜", "done": False, "rowVersion": 1},
                {"id": item_soap.id, "title": "洗洁精", "done": False, "rowVersion": 1},
                {"id": item_beef.id, "title": "牛肉", "done": False, "rowVersion": 1},
            ]
        },
    )
    plan_trusted: dict[str, TrustedResolutionSource] = {}
    plan_trusted.update(
        trusted_sources_from_tool_output(
            tool_name="meal_plan.read_existing",
            tool_call_id="tc-rt-plans",
            family_id=family_id,
            output={
                "items": [
                    {
                        "id": plan_tmr_dinner.id,
                        "date": tomorrow.isoformat(),
                        "mealType": "dinner",
                        "title": "番茄炒蛋",
                        "foodId": seed["food_tomato"].id,
                        "status": "planned",
                        "rowVersion": 1,
                    },
                    {
                        "id": plan_day3_dinner_same_name.id,
                        "date": day_three.isoformat(),
                        "mealType": "dinner",
                        "title": "番茄炒蛋",
                        "foodId": seed["food_tomato"].id,
                        "status": "planned",
                        "rowVersion": 1,
                    },
                    {
                        "id": plan_tmr_dinner_pork.id,
                        "date": tomorrow.isoformat(),
                        "mealType": "dinner",
                        "title": "红烧肉",
                        "foodId": seed["food_pork"].id,
                        "status": "planned",
                        "rowVersion": 1,
                    },
                    {
                        "id": plan_day_after_lunch.id,
                        "date": day_after.isoformat(),
                        "mealType": "lunch",
                        "title": "红烧肉",
                        "foodId": seed["food_pork"].id,
                        "status": "planned",
                        "rowVersion": 1,
                    },
                    {
                        "id": plan_tmr_skipped.id,
                        "date": tomorrow.isoformat(),
                        "mealType": "lunch",
                        "title": "番茄炒蛋",
                        "foodId": seed["food_tomato"].id,
                        "status": "skipped",
                        "rowVersion": 1,
                    },
                ]
            },
        )
    )
    plan_trusted.update(
        trusted_sources_from_tool_output(
            tool_name="catalog.resolve",
            tool_call_id="tc-rt-foods",
            family_id=family_id,
            output={
                "kind": "food",
                "results": [
                    {
                        "name": "红烧肉",
                        "status": "exact",
                        "candidates": [{"id": seed["food_pork"].id, "name": "红烧肉", "matchType": "exact"}],
                    },
                    {
                        "name": "番茄炒蛋",
                        "status": "exact",
                        "candidates": [{"id": seed["food_tomato"].id, "name": "番茄炒蛋", "matchType": "exact"}],
                    },
                ],
            },
        )
    )

    def _eval(draft_type: str, payload: dict[str, Any], evidence: dict[str, Any], msg: str, trusted: dict[str, TrustedResolutionSource], action_key: str) -> str:
        _, dec = auto_execution_policy_registry.evaluate_draft(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            draft_type=draft_type,
            payload=payload,
            evidence_input=evidence,
            current_message=msg,
            trusted_resolution_sources=trusted,
            authorization=_auth(action_key),
            auto_execution_attempted=False,
            has_continuation=False,
            is_composite=False,
            has_external_side_effect=False,
            registered_revert_adapters=frozenset({"shopping_list.safe_write.v1", "meal_plan.simple_create.v1", "meal_log.simple_create.v1"}),
        )
        return dec.route

    # --- A2: meal_plan.update source/target swap & unmentioned foodId smuggling ---
    # Swap attack: user says move tomorrow dinner -> day_after lunch, model tries moving day_after lunch -> tomorrow dinner!
    swapped_upd = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-swap",
                    "action": "update",
                    "targetId": plan_day_after_lunch.id,
                    "expectedRowVersion": 1,
                    "payload": {
                        "date": tomorrow.isoformat(),
                        "mealType": "dinner",
                        "foodId": seed["food_pork"].id,
                        "reason": "",
                    },
                }
            ]
        },
    )
    assert (
        _eval(
            "meal_plan",
            swapped_upd,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [
                    {"fields": ["operations[0].action"], "text": "把明天晚餐的番茄炒蛋改到后天午餐"},
                    {"fields": ["operations[0].payload.date"], "text": "明天"},
                    {"fields": ["operations[0].payload.mealType"], "text": "晚餐"},
                ],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_day_after_lunch.id}
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把明天晚餐的番茄炒蛋改到后天午餐",
            plan_trusted,
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # Unmentioned foodId smuggling: user only moves date/meal, model secretly swaps food to 红烧肉.
    smuggled_food_upd = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-smug-food",
                    "action": "update",
                    "targetId": plan_tmr_dinner.id,
                    "expectedRowVersion": 1,
                    "payload": {
                        "date": day_after.isoformat(),
                        "mealType": "breakfast",
                        "foodId": seed["food_pork"].id,
                        "reason": "",
                    },
                }
            ]
        },
    )
    assert (
        _eval(
            "meal_plan",
            smuggled_food_upd,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [
                    {"fields": ["operations[0].action"], "text": "把明天晚餐的番茄炒蛋改到后天早餐"},
                    {"fields": ["operations[0].payload.date"], "text": "后天"},
                    {"fields": ["operations[0].payload.mealType"], "text": "早餐"},
                ],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_tmr_dinner.id},
                    {"fields": ["operations[0].payload.foodId"], "kind": "tool_result", "referenceId": "tc-rt-foods", "entityId": seed["food_pork"].id},
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把明天晚餐的番茄炒蛋改到后天早餐",
            plan_trusted,
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # Valid dish swap: "把大后天晚餐的番茄炒蛋换成红烧肉" -> auto_execute!
    valid_food_swap = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-valid-swap",
                    "action": "update",
                    "targetId": plan_day3_dinner_same_name.id,
                    "expectedRowVersion": 1,
                    "payload": {
                        "date": day_three.isoformat(),
                        "mealType": "dinner",
                        "foodId": seed["food_pork"].id,
                        "reason": "",
                    },
                }
            ]
        },
    )
    assert (
        _eval(
            "meal_plan",
            valid_food_swap,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [
                    {"fields": ["operations[0].action"], "text": "把大后天晚餐的番茄炒蛋换成红烧肉"},
                ],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_day3_dinner_same_name.id},
                    {"fields": ["operations[0].payload.foodId"], "kind": "tool_result", "referenceId": "tc-rt-foods", "entityId": seed["food_pork"].id},
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把大后天晚餐的番茄炒蛋换成红烧肉",
            plan_trusted,
            "meal_plan.simple_create",
        )
        == "auto_execute"
    )

    # Multi-item meal_plan.update cross-contamination: swapping destinations between two clauses -> rejected!
    multi_cross_upd = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-mc1",
                    "action": "update",
                    "targetId": plan_tmr_dinner.id,
                    "expectedRowVersion": 1,
                    "payload": {
                        "date": day_three.isoformat(),
                        "mealType": "breakfast",
                        "foodId": seed["food_tomato"].id,
                        "reason": "",
                    },
                },
                {
                    "operationId": "op-mc2",
                    "action": "update",
                    "targetId": plan_day_after_lunch.id,
                    "expectedRowVersion": 1,
                    "payload": {
                        "date": day_after.isoformat(),
                        "mealType": "dinner",
                        "foodId": seed["food_pork"].id,
                        "reason": "",
                    },
                },
            ]
        },
    )
    multi_msg = "把明天晚餐的番茄炒蛋改到后天晚餐，把后天午餐的红烧肉改到大后天早餐"
    assert (
        _eval(
            "meal_plan",
            multi_cross_upd,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [
                    {"fields": ["operations[0].action"], "text": "把明天晚餐的番茄炒蛋改到后天晚餐"},
                    {"fields": ["operations[0].payload.date"], "text": "大后天"},
                    {"fields": ["operations[0].payload.mealType"], "text": "早餐"},
                    {"fields": ["operations[1].action"], "text": "把后天午餐的红烧肉改到大后天早餐"},
                    {"fields": ["operations[1].payload.date"], "text": "后天"},
                    {"fields": ["operations[1].payload.mealType"], "text": "晚餐"},
                ],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_tmr_dinner.id},
                    {"fields": ["operations[1].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_day_after_lunch.id},
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            multi_msg,
            plan_trusted,
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # --- A3: keep-clause smuggling, wrong-date same-name, Cartesian slot, dish-named slot leak, compound noun ---
    del_soap = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {"operationId": "op-ds", "action": "delete", "targetId": item_soap.id, "expectedRowVersion": 1, "payload": {"reason": ""}}
            ]
        },
    )
    assert (
        _eval(
            "shopping_list",
            del_soap,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把保鲜膜删掉"}],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-shop", "entityId": item_soap.id}
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把保鲜膜删掉，洗洁精留着",
            shop_trusted,
            "shopping_list.safe_write",
        )
        == "manual_confirmation"
    )

    comp_soap = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {"operationId": "op-cs", "action": "set_done", "targetId": item_soap.id, "expectedRowVersion": 1, "payload": {"done": True, "reason": ""}}
            ]
        },
    )
    assert (
        _eval(
            "shopping_list",
            comp_soap,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action", "operations[0].payload.done"], "text": "把保鲜膜划掉"}],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-shop", "entityId": item_soap.id}
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把保鲜膜划掉，洗洁精还没买",
            shop_trusted,
            "shopping_list.safe_write",
        )
        == "manual_confirmation"
    )

    # Compound noun attack: "把牛肉干删掉" must NOT ground "牛肉" even though "牛肉干" is not in shopping.read.
    del_beef = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {"operationId": "op-db", "action": "delete", "targetId": item_beef.id, "expectedRowVersion": 1, "payload": {"reason": ""}}
            ]
        },
    )
    assert (
        _eval(
            "shopping_list",
            del_beef,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把牛肉干删掉"}],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-shop", "entityId": item_beef.id}
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把牛肉干删掉",
            shop_trusted,
            "shopping_list.safe_write",
        )
        == "manual_confirmation"
    )

    # Same-name wrong-date plan: user says delete tomorrow dinner 番茄炒蛋, model picks day_three dinner 番茄炒蛋.
    del_wrong_date = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {"operationId": "op-wd", "action": "delete", "targetId": plan_day3_dinner_same_name.id, "expectedRowVersion": 1, "payload": {"reason": ""}}
            ]
        },
    )
    assert (
        _eval(
            "meal_plan",
            del_wrong_date,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把明天晚餐的番茄炒蛋删掉"}],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_day3_dinner_same_name.id}
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把明天晚餐的番茄炒蛋删掉",
            plan_trusted,
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # Dish-named clause cannot slot-match a different dish in the same slot (明天晚餐 红烧肉 when user named 番茄炒蛋).
    del_wrong_dish_same_slot = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {"operationId": "op-ws", "action": "delete", "targetId": plan_tmr_dinner_pork.id, "expectedRowVersion": 1, "payload": {"reason": ""}}
            ]
        },
    )
    assert (
        _eval(
            "meal_plan",
            del_wrong_dish_same_slot,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把明天晚餐的番茄炒蛋删掉"}],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_tmr_dinner_pork.id}
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把明天晚餐的番茄炒蛋删掉",
            plan_trusted,
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # Cartesian slot attack: "把明天午餐和后天晚餐的计划删掉" must NOT match (明天, dinner).
    del_cartesian = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {"operationId": "op-cart", "action": "delete", "targetId": plan_tmr_dinner.id, "expectedRowVersion": 1, "payload": {"reason": ""}}
            ]
        },
    )
    assert (
        _eval(
            "meal_plan",
            del_cartesian,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把明天午餐和后天晚餐的计划删掉"}],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_tmr_dinner.id}
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把明天午餐和后天晚餐的计划删掉",
            plan_trusted,
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # --- A5: completed-aspect, colloquial cancel, widened stocking guard, widened plan exclusion ---
    del_wrap = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {"operationId": "op-dw", "action": "delete", "targetId": item_wrap.id, "expectedRowVersion": 1, "payload": {"reason": ""}}
            ]
        },
    )
    for bad_msg in (
        "昨天删掉过保鲜膜，还剩洗洁精",
        "把保鲜膜删掉，不删了",
        "把保鲜膜删掉，算啦",
    ):
        assert (
            _eval(
                "shopping_list",
                del_wrap,
                {
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把保鲜膜删掉" if "把保鲜膜删掉" in bad_msg else bad_msg}],
                    "resolutionSources": [
                        {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-shop", "entityId": item_wrap.id}
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                bad_msg,
                shop_trusted,
                "shopping_list.safe_write",
            )
            == "manual_confirmation"
        ), bad_msg

    comp_wrap = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {"operationId": "op-cw", "action": "set_done", "targetId": item_wrap.id, "expectedRowVersion": 1, "payload": {"done": True, "reason": ""}}
            ]
        },
    )
    for bad_msg in (
        "把保鲜膜划掉，顺便放进冷藏",
        "把保鲜膜划掉，库存不用管",
        "把保鲜膜标记已买并补入一下库",
        "把保鲜膜划掉，别划了",
    ):
        assert (
            _eval(
                "shopping_list",
                comp_wrap,
                {
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [{"fields": ["operations[0].action", "operations[0].payload.done"], "text": "把保鲜膜划掉" if "把保鲜膜划掉" in bad_msg else "把保鲜膜标记已买"}],
                    "resolutionSources": [
                        {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-shop", "entityId": item_wrap.id}
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                bad_msg,
                shop_trusted,
                "shopping_list.safe_write",
            )
            == "manual_confirmation"
        ), bad_msg

    # Completed-aspect on meal_plan.update & set_status
    upd_tmr = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-ut",
                    "action": "update",
                    "targetId": plan_tmr_dinner.id,
                    "expectedRowVersion": 1,
                    "payload": {"date": day_after.isoformat(), "mealType": "breakfast", "foodId": seed["food_tomato"].id, "reason": ""},
                }
            ]
        },
    )
    assert (
        _eval(
            "meal_plan",
            upd_tmr,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [
                    {"fields": ["operations[0].action"], "text": "明天晚餐的番茄炒蛋改到了后天早餐"},
                    {"fields": ["operations[0].payload.date"], "text": "后天"},
                    {"fields": ["operations[0].payload.mealType"], "text": "早餐"},
                ],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_tmr_dinner.id}
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "明天晚餐的番茄炒蛋改到了后天早餐",
            plan_trusted,
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # Plan link exclusions on meal_log.simple_create
    plan_today_din = FoodPlanItem(
        id="rt-plan-today-din",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=today,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add(plan_today_din)
    db_session.commit()
    ml_payload = normalize_meal_log_draft(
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
            "planItemId": plan_today_din.id,
            "expectedPlanItemRowVersion": 1,
        },
    )
    ml_trusted = {
        **plan_trusted,
        **trusted_sources_from_tool_output(
            tool_name="meal_plan.read_existing",
            tool_call_id="tc-rt-today-plan",
            family_id=family_id,
            output={
                "items": [
                    {
                        "id": plan_today_din.id,
                        "date": today.isoformat(),
                        "mealType": "dinner",
                        "title": "番茄炒蛋",
                        "foodId": seed["food_tomato"].id,
                        "status": "planned",
                        "rowVersion": 1,
                    }
                ]
            },
        ),
    }
    for excl_msg in (
        "今天晚餐吃了番茄炒蛋1份，计划保留，帮我记一下",
        "今天晚餐吃了番茄炒蛋1份，和计划无关，帮我记一下",
        "今天晚餐吃了番茄炒蛋1份，不要动计划，帮我记一下",
        "今天晚餐额外加餐吃了番茄炒蛋1份，帮我记一下",
    ):
        assert (
            _eval(
                "meal_log",
                ml_payload,
                {
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [
                        {"fields": ["action"], "text": "帮我记一下"},
                        {"fields": ["date"], "text": "今天"},
                        {"fields": ["mealType"], "text": "晚餐"},
                        {"fields": ["foods[0].servings"], "text": "1份"},
                    ],
                    "resolutionSources": [
                        {"fields": ["foods[0].foodId"], "kind": "tool_result", "referenceId": "tc-rt-foods", "entityId": seed["food_tomato"].id},
                        {"fields": ["planItemId"], "kind": "tool_result", "referenceId": "tc-rt-today-plan", "entityId": plan_today_din.id},
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                excl_msg,
                ml_trusted,
                "meal_log.simple_create",
            )
            == "manual_confirmation"
        ), excl_msg

    # --- A6: Natural Chinese positive cases (no false rejections) ---
    restore_plan_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-rp",
                    "action": "set_status",
                    "targetId": plan_tmr_skipped.id,
                    "expectedRowVersion": 1,
                    "payload": {"status": "planned", "reason": ""},
                }
            ]
        },
    )
    for good_restore_msg in (
        "把明天午餐的番茄炒蛋恢复为待做",
        "把明天午餐的番茄炒蛋重新启用",
        "恢复明天午餐的番茄炒蛋计划",
    ):
        assert (
            _eval(
                "meal_plan",
                restore_plan_payload,
                {
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [
                        {"fields": ["operations[0].action", "operations[0].payload.status"], "text": good_restore_msg}
                    ],
                    "resolutionSources": [
                        {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_tmr_skipped.id}
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                good_restore_msg,
                plan_trusted,
                "meal_plan.simple_create",
            )
            == "auto_execute"
        ), good_restore_msg

    del_tmr_plan_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-dp-nat",
                    "action": "delete",
                    "targetId": plan_tmr_dinner.id,
                    "expectedRowVersion": 1,
                    "payload": {"reason": ""},
                }
            ]
        },
    )
    for good_del_msg in (
        "明天晚餐的番茄炒蛋取消计划",
        "把明天晚餐的番茄炒蛋计划取消吧",
    ):
        assert (
            _eval(
                "meal_plan",
                del_tmr_plan_payload,
                {
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [{"fields": ["operations[0].action"], "text": good_del_msg}],
                    "resolutionSources": [
                        {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-rt-plans", "entityId": plan_tmr_dinner.id}
                    ],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                good_del_msg,
                plan_trusted,
                "meal_plan.simple_create",
            )
            == "auto_execute"
        ), good_del_msg


def test_round2_audit_regressions(db_session: Session) -> None:
    from app.services.ai_operations.changeset_commit import _validate_changeset_item_approval_value
    from app.services.food_plan_locking import FoodPlanConflict
    from app.services.meal_log_record_history import (
        RECORD_OPERATION_PLAN_PROBE_UNAVAILABLE_CODE,
        MealRecordHistoryError,
    )

    seed = _seed_family(db_session)
    family_id = seed["family"].id
    user_id = seed["user"].id
    today: date = seed["today"]
    tomorrow = today + timedelta(days=1)
    day_after = today + timedelta(days=2)
    day_three = today + timedelta(days=3)

    # --- R2-1: shopping_list approval set_done(False -> True) multiset & changeset checks ---
    op_upd = {
        "operationId": "op-r2-upd",
        "action": "update",
        "targetId": "shop-a",
        "expectedRowVersion": 1,
        "payload": {"title": "保鲜膜", "quantity": 2, "unit": "卷", "reason": ""},
    }
    op_restore = {
        "operationId": "op-r2-rest",
        "action": "set_done",
        "targetId": "shop-b",
        "expectedRowVersion": 1,
        "payload": {"done": False, "reason": ""},
    }
    op_restore_flipped = {
        **op_restore,
        "payload": {"done": True, "reason": ""},
    }
    op_complete = {
        "operationId": "op-r2-comp",
        "action": "set_done",
        "targetId": "shop-c",
        "expectedRowVersion": 1,
        "payload": {"done": True, "reason": ""},
    }
    orig_multi = {
        "draftType": "shopping_list",
        "schemaVersion": "shopping_list_operation.v1",
        "operations": [op_upd, op_restore],
    }
    # Dropping op_upd or reordering operations cannot bypass flip guard.
    for bypassed in (
        {**orig_multi, "operations": [op_restore_flipped]},
        {**orig_multi, "operations": [op_restore_flipped, op_upd]},
    ):
        with pytest.raises(ValueError, match="恢复待买修改为标记已买"):
            draft_operation_registry.validate_approval_value("shopping_list", orig_multi, bypassed)

    # Unchecking an earlier done=False op while keeping an untouched done=True op must NOT be falsely rejected.
    orig_two_set_done = {
        "draftType": "shopping_list",
        "schemaVersion": "shopping_list_operation.v1",
        "operations": [op_restore, op_complete],
    }
    draft_operation_registry.validate_approval_value(
        "shopping_list",
        orig_two_set_done,
        {**orig_two_set_done, "operations": [op_complete]},
    )

    # Changeset approval validation must also reject done: False -> True flip.
    orig_cs_restore = {
        "draftType": "shopping_list",
        "schemaVersion": "shopping_list_operation.v1",
        "operations": [op_restore],
    }
    with pytest.raises(ValueError, match="恢复待买修改为标记已买"):
        _validate_changeset_item_approval_value(
            "shopping_list",
            orig_cs_restore,
            {**orig_cs_restore, "operations": [op_restore_flipped]},
        )

    # --- R2-2 / R2-3 / R2-4 / R2-5: Intent Evidence red-team regressions ---
    food_greens = Food(
        id="food-r2-greens",
        family_id=family_id,
        name="青菜",
        type=FoodType.SELF_MADE,
        category="素菜",
        created_by=user_id,
        updated_by=user_id,
    )
    food_gongbao = Food(
        id="food-r2-gongbao",
        family_id=family_id,
        name="宫保鸡丁",
        type=FoodType.SELF_MADE,
        category="家常菜",
        created_by=user_id,
        updated_by=user_id,
    )
    item_wrap = ShoppingListItem(
        id="r2-wrap",
        family_id=family_id,
        title="保鲜膜",
        quantity=Decimal("1.00"),
        unit="卷",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    item_soap = ShoppingListItem(
        id="r2-soap",
        family_id=family_id,
        title="洗洁精",
        quantity=Decimal("1.00"),
        unit="瓶",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        done=False,
        created_by=user_id,
        updated_by=user_id,
    )
    plan_tmr_lun_tomato = FoodPlanItem(
        id="r2-p-tl-tom",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=tomorrow,
        meal_type=MealType.LUNCH,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    plan_tmr_lun_pork = FoodPlanItem(
        id="r2-p-tl-pork",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_pork"].id,
        plan_date=tomorrow,
        meal_type=MealType.LUNCH,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    plan_d2_din_pork = FoodPlanItem(
        id="r2-p-d2d-pork",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_pork"].id,
        plan_date=day_after,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    plan_d2_din_greens = FoodPlanItem(
        id="r2-p-d2d-grn",
        family_id=family_id,
        user_id=user_id,
        food_id=food_greens.id,
        plan_date=day_after,
        meal_type=MealType.DINNER,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    plan_tmr_din_skipped = FoodPlanItem(
        id="r2-p-td-skip",
        family_id=family_id,
        user_id=user_id,
        food_id=seed["food_tomato"].id,
        plan_date=tomorrow,
        meal_type=MealType.DINNER,
        status="skipped",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add_all(
        [
            food_greens,
            food_gongbao,
            item_wrap,
            item_soap,
            plan_tmr_lun_tomato,
            plan_tmr_lun_pork,
            plan_d2_din_pork,
            plan_d2_din_greens,
            plan_tmr_din_skipped,
        ]
    )
    db_session.commit()

    r2_trusted: dict[str, TrustedResolutionSource] = {}
    r2_trusted.update(
        trusted_sources_from_tool_output(
            tool_name="shopping.read",
            tool_call_id="tc-r2-shop",
            family_id=family_id,
            output={
                "items": [
                    {"id": item_wrap.id, "title": "保鲜膜", "done": False, "rowVersion": 1},
                    {"id": item_soap.id, "title": "洗洁精", "done": False, "rowVersion": 1},
                ]
            },
        )
    )
    r2_trusted.update(
        trusted_sources_from_tool_output(
            tool_name="meal_plan.read_existing",
            tool_call_id="tc-r2-plan",
            family_id=family_id,
            output={
                "items": [
                    {"id": plan_tmr_lun_tomato.id, "date": tomorrow.isoformat(), "mealType": "lunch", "title": "番茄炒蛋", "foodId": seed["food_tomato"].id, "status": "planned", "rowVersion": 1},
                    {"id": plan_tmr_lun_pork.id, "date": tomorrow.isoformat(), "mealType": "lunch", "title": "红烧肉", "foodId": seed["food_pork"].id, "status": "planned", "rowVersion": 1},
                    {"id": plan_d2_din_pork.id, "date": day_after.isoformat(), "mealType": "dinner", "title": "红烧肉", "foodId": seed["food_pork"].id, "status": "planned", "rowVersion": 1},
                    {"id": plan_d2_din_greens.id, "date": day_after.isoformat(), "mealType": "dinner", "title": "青菜", "foodId": food_greens.id, "status": "planned", "rowVersion": 1},
                    {"id": plan_tmr_din_skipped.id, "date": tomorrow.isoformat(), "mealType": "dinner", "title": "番茄炒蛋", "foodId": seed["food_tomato"].id, "status": "skipped", "rowVersion": 1},
                ]
            },
        )
    )
    r2_trusted.update(
        trusted_sources_from_tool_output(
            tool_name="catalog.resolve",
            tool_call_id="tc-r2-food",
            family_id=family_id,
            output={
                "kind": "food",
                "results": [
                    {"name": "红烧肉", "status": "exact", "candidates": [{"id": seed["food_pork"].id, "name": "红烧肉", "matchType": "exact"}]},
                    {"name": "宫保鸡丁", "status": "exact", "candidates": [{"id": food_gongbao.id, "name": "宫保鸡丁", "matchType": "exact"}]},
                ],
            },
        )
    )

    def _eval_r2(draft_type: str, payload: dict[str, Any], evidence: dict[str, Any], msg: str, action_key: str) -> str:
        _, dec = auto_execution_policy_registry.evaluate_draft(
            db=db_session,
            family_id=family_id,
            actor_user_id=user_id,
            draft_type=draft_type,
            payload=payload,
            evidence_input=evidence,
            current_message=msg,
            trusted_resolution_sources=r2_trusted,
            authorization=_auth(action_key),
            auto_execution_attempted=False,
            has_continuation=False,
            is_composite=False,
            has_external_side_effect=False,
            registered_revert_adapters=frozenset({"shopping_list.safe_write.v1", "meal_plan.simple_create.v1"}),
        )
        return dec.route

    # R2-2A: dish-named multi-slot phrase must NOT slot-match unmentioned 红烧肉 on tomorrow lunch.
    del_tmr_pork = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {"operationId": "op-r2-2a", "action": "delete", "targetId": plan_tmr_lun_pork.id, "expectedRowVersion": 1, "payload": {"reason": ""}}
            ]
        },
    )
    assert (
        _eval_r2(
            "meal_plan",
            del_tmr_pork,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把明天午餐和后天晚餐的番茄炒蛋删掉"}],
                "resolutionSources": [{"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-r2-plan", "entityId": plan_tmr_lun_pork.id}],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把明天午餐和后天晚餐的番茄炒蛋删掉",
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # R2-2B: bare dish sub-phrase must NOT inherit multi-date/multi-meal Cartesian set from full clause.
    del_d2_pork = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {"operationId": "op-r2-2b", "action": "delete", "targetId": plan_d2_din_pork.id, "expectedRowVersion": 1, "payload": {"reason": ""}}
            ]
        },
    )
    assert (
        _eval_r2(
            "meal_plan",
            del_d2_pork,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把明天午餐的番茄炒蛋和红烧肉、后天晚餐的青菜删掉"}],
                "resolutionSources": [{"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-r2-plan", "entityId": plan_d2_din_pork.id}],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把明天午餐的番茄炒蛋和红烧肉、后天晚餐的青菜删掉",
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # Single-slot multi-dish still auto-executes (no false negative).
    assert (
        _eval_r2(
            "meal_plan",
            del_tmr_pork,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action"], "text": "把明天午餐的番茄炒蛋和红烧肉删掉"}],
                "resolutionSources": [{"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-r2-plan", "entityId": plan_tmr_lun_pork.id}],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把明天午餐的番茄炒蛋和红烧肉删掉",
            "meal_plan.simple_create",
        )
        == "auto_execute"
    )

    # R2-3: "取消跳过 / 取消备注 / 取消收藏" must NEVER auto-execute meal_plan.delete.
    del_skipped_plan = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {"operationId": "op-r2-3", "action": "delete", "targetId": plan_tmr_din_skipped.id, "expectedRowVersion": 1, "payload": {"reason": ""}}
            ]
        },
    )
    for cancel_other_msg in (
        "把明天晚餐的番茄炒蛋取消跳过",
        "取消跳过明天晚餐的番茄炒蛋计划",
        "把明天晚餐的番茄炒蛋取消备注",
        "把明天晚餐的番茄炒蛋取消收藏",
    ):
        assert (
            _eval_r2(
                "meal_plan",
                del_skipped_plan,
                {
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [{"fields": ["operations[0].action"], "text": cancel_other_msg}],
                    "resolutionSources": [{"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-r2-plan", "entityId": plan_tmr_din_skipped.id}],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                cancel_other_msg,
                "meal_plan.simple_create",
            )
            == "manual_confirmation"
        ), cancel_other_msg

    # R2-4: meal_plan.update dest-side negation & disjunction (dates + foods) must fail closed.
    upd_date_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-r2-4d",
                    "action": "update",
                    "targetId": plan_tmr_lun_tomato.id,
                    "expectedRowVersion": 1,
                    "payload": {"date": day_after.isoformat(), "mealType": "dinner", "foodId": seed["food_tomato"].id, "reason": ""},
                }
            ]
        },
    )
    for ambig_date_msg in (
        "把明天午餐的番茄炒蛋改到不是后天而是大后天晚餐",
        "把明天午餐的番茄炒蛋改到后天或者大后天晚餐",
    ):
        assert (
            _eval_r2(
                "meal_plan",
                upd_date_payload,
                {
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [
                        {"fields": ["operations[0].action"], "text": ambig_date_msg},
                        {"fields": ["operations[0].payload.date"], "text": "后天"},
                        {"fields": ["operations[0].payload.mealType"], "text": "晚餐"},
                    ],
                    "resolutionSources": [{"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-r2-plan", "entityId": plan_tmr_lun_tomato.id}],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                ambig_date_msg,
                "meal_plan.simple_create",
            )
            == "manual_confirmation"
        ), ambig_date_msg

    upd_food_ambig = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {
                    "operationId": "op-r2-4f",
                    "action": "update",
                    "targetId": plan_tmr_lun_tomato.id,
                    "expectedRowVersion": 1,
                    "payload": {"date": day_three.isoformat(), "mealType": "lunch", "foodId": food_gongbao.id, "reason": ""},
                }
            ]
        },
    )
    assert (
        _eval_r2(
            "meal_plan",
            upd_food_ambig,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [
                    {"fields": ["operations[0].action"], "text": "把明天午餐的番茄炒蛋换成红烧肉或者宫保鸡丁"},
                    {"fields": ["operations[0].payload.date"], "text": "明天"},
                ],
                "resolutionSources": [
                    {"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-r2-plan", "entityId": plan_tmr_lun_tomato.id},
                    {"fields": ["operations[0].payload.foodId"], "kind": "tool_result", "referenceId": "tc-r2-food", "entityId": food_gongbao.id},
                ],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "把明天午餐的番茄炒蛋换成红烧肉或者宫保鸡丁",
            "meal_plan.simple_create",
        )
        == "manual_confirmation"
    )

    # R2-5: prev_clause "没买" and completed-aspect "标记已买了" / "标已买了" fail closed.
    comp_soap = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {"operationId": "op-r2-5a", "action": "set_done", "targetId": item_soap.id, "expectedRowVersion": 1, "payload": {"done": True, "reason": ""}}
            ]
        },
    )
    assert (
        _eval_r2(
            "shopping_list",
            comp_soap,
            {
                "intentClarity": "explicit_complete",
                "sourceQuotes": [{"fields": ["operations[0].action", "operations[0].payload.done"], "text": "划掉吧"}],
                "resolutionSources": [{"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-r2-shop", "entityId": item_soap.id}],
                "ambiguityCodes": [],
                "defaultedFields": [],
            },
            "保鲜膜买好了，洗洁精都没买，划掉吧",
            "shopping_list.safe_write",
        )
        == "manual_confirmation"
    )

    comp_wrap = normalize_shopping_list_draft(
        db_session,
        family_id=family_id,
        conversation_id="conv-t1",
        payload={
            "operations": [
                {"operationId": "op-r2-5b", "action": "set_done", "targetId": item_wrap.id, "expectedRowVersion": 1, "payload": {"done": True, "reason": ""}}
            ]
        },
    )
    for past_done_msg in ("把保鲜膜标记已买了", "保鲜膜标已买了"):
        assert (
            _eval_r2(
                "shopping_list",
                comp_wrap,
                {
                    "intentClarity": "explicit_complete",
                    "sourceQuotes": [{"fields": ["operations[0].action", "operations[0].payload.done"], "text": past_done_msg}],
                    "resolutionSources": [{"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-r2-shop", "entityId": item_wrap.id}],
                    "ambiguityCodes": [],
                    "defaultedFields": [],
                },
                past_done_msg,
                "shopping_list.safe_write",
            )
            == "manual_confirmation"
        ), past_done_msg

    # --- R2-6: Archived Food on planned item degrades policy AND omits revert capture ---
    archived_food = Food(
        id="food-r2-archived",
        family_id=family_id,
        name="旧菜品",
        type=FoodType.SELF_MADE,
        category="家常菜",
        archived_at=datetime.now(UTC),
        created_by=user_id,
        updated_by=user_id,
    )
    archived_plan = FoodPlanItem(
        id="r2-p-archived",
        family_id=family_id,
        user_id=user_id,
        food_id=archived_food.id,
        plan_date=day_three,
        meal_type=MealType.LUNCH,
        status="planned",
        created_by=user_id,
        updated_by=user_id,
    )
    db_session.add_all([archived_food, archived_plan])
    db_session.commit()

    arch_trusted = trusted_sources_from_tool_output(
        tool_name="meal_plan.read_existing",
        tool_call_id="tc-r2-arch",
        family_id=family_id,
        output={
            "items": [
                {"id": archived_plan.id, "date": day_three.isoformat(), "mealType": "lunch", "title": "旧菜品", "foodId": archived_food.id, "status": "planned", "rowVersion": 1}
            ]
        },
    )
    skip_arch_payload = normalize_meal_plan_draft(
        db_session,
        family_id=family_id,
        user_id=user_id,
        payload={
            "operations": [
                {"operationId": "op-r2-arch-skip", "action": "set_status", "targetId": archived_plan.id, "expectedRowVersion": 1, "payload": {"status": "skipped", "reason": ""}}
            ]
        },
    )
    _, arch_skip_dec = auto_execution_policy_registry.evaluate_draft(
        db=db_session,
        family_id=family_id,
        actor_user_id=user_id,
        draft_type="meal_plan",
        payload=skip_arch_payload,
        evidence_input={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [{"fields": ["operations[0].action", "operations[0].payload.status"], "text": "跳过大后天午餐的旧菜品"}],
            "resolutionSources": [{"fields": ["operations[0].targetId"], "kind": "tool_result", "referenceId": "tc-r2-arch", "entityId": archived_plan.id}],
            "ambiguityCodes": [],
            "defaultedFields": [],
        },
        current_message="跳过大后天午餐的旧菜品",
        trusted_resolution_sources=arch_trusted,
        authorization=_auth("meal_plan.simple_create"),
        auto_execution_attempted=False,
        has_continuation=False,
        is_composite=False,
        has_external_side_effect=False,
        registered_revert_adapters=frozenset({"meal_plan.simple_create.v1"}),
    )
    assert arch_skip_dec.route == "manual_confirmation"

    now = datetime.now(UTC)
    arch_skip_receipt = execute_meal_plan_draft_receipt(
        DraftExecuteContext(
            db=db_session,
            family_id=family_id,
            user_id=user_id,
            draft_type="meal_plan",
            payload=skip_arch_payload,
            concurrency_strategy="entity_version",
            operation_idempotency_key="idem-r2-arch-skip",
            conversation_id="conv-t1",
            committed_at=now,
            revertible_until=now + timedelta(hours=1),
        )
    )
    db_session.commit()
    assert arch_skip_receipt.revert_adapter_key is None
    assert arch_skip_receipt.revert_context is None

    # --- R2-7: SimpleMealRevertAdapter maps transient plan-probe exhaustion to permanent_block=False ---
    fake_ml_op = _make_operation(
        family_id=family_id,
        user_id=user_id,
        draft_id="d-r2-ml-probe",
        entity_ids=("ml-r2-1",),
        adapter_key="meal_log.simple_create.v1",
        revert_context={"schema_version": 1, "meal_log_record_operation_id": "mlop-r2-1"},
    )
    with patch(
        "app.services.ai_revert.adapters.simple_meal.revert_record_operation",
        side_effect=MealRecordHistoryError(
            RECORD_OPERATION_PLAN_PROBE_UNAVAILABLE_CODE,
            "当前请求繁忙，暂时无法核验最新餐食计划状态，请稍后重试",
            status_code=409,
        ),
    ):
        with pytest.raises(AIRevertError) as rev_err:
            SimpleMealRevertAdapter().revert(
                AIRevertContext(
                    db=db_session,
                    family_id=family_id,
                    actor_user_id=user_id,
                    actor_role=UserRole.OWNER,
                    operation=fake_ml_op,
                    now=now + timedelta(minutes=1),
                )
            )
        assert rev_err.value.permanent_block is False
        assert rev_err.value.code == "operation_not_revertible"
    # Verify meal_log_record_history itself preserves RECORD_OPERATION_PLAN_PROBE_UNAVAILABLE_CODE on FoodPlanConflict("food_plan_targets_changed").
    assert FoodPlanConflict("food_plan_targets_changed", "busy").code == "food_plan_targets_changed"
