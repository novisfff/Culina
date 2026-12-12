from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.ai.skills import SkillContext, build_workspace_skill_registry
from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.ai.workflows.orchestrator.profiles import OrchestratorBudgetConfig, OrchestratorCapabilityPolicy
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.ai.workflows.orchestrator.tools import OrchestratorToolGateway
from app.ai.workflows.runner_support.human_input_resume import effective_intent_message_for_run
from app.core.enums import (
    FoodType,
    IngredientQuantityTrackingMode,
    MealType,
    MembershipStatus,
    UserRole,
)
from app.models.domain import (
    AIAgentRun,
    AIConversation,
    AIRunTapeEntry,
    Family,
    Food,
    MealLog,
    MealLogFood,
    Membership,
    ShoppingListItem,
    User,
)
from app.services.ai_auto_execution.intent_evidence import validate_intent_evidence
from app.services.ai_auto_execution.policies.shopping_safe_write import ShoppingSafeWritePolicy
from app.services.ai_auto_execution.policy_types import (
    AutoExecutionPolicyContext,
    CriticalEvidenceRequirement,
    EffectiveAuthorization,
    TrustedResolutionSource,
)
from app.services.ai_contracts.draft_validation import normalize_shopping_list_draft


def _seed_family_and_run(db: Session, *, suffix: str) -> tuple[Family, User, AIConversation, AIAgentRun]:
    family = Family(id=f"fam-pr6-{suffix}", name=f"PR6 家庭 {suffix}", motto="", location="")
    user = User(
        id=f"user-pr6-{suffix}",
        username=f"pr6_{suffix}",
        display_name="林然",
        avatar_seed="",
        is_active=True,
    )
    membership = Membership(
        id=f"mem-pr6-{suffix}",
        family_id=family.id,
        user_id=user.id,
        role=UserRole.OWNER,
        status=MembershipStatus.ACTIVE,
    )
    conv = AIConversation(
        id=f"conv-pr6-{suffix}",
        family_id=family.id,
        title="PR6 测试会话",
        prompt="",
        response="",
        created_by=user.id,
    )
    run = AIAgentRun(
        id=f"run-pr6-{suffix}",
        family_id=family.id,
        conversation_id=conv.id,
        agent_key="workspace_orchestrator",
        feature_key="ai_workspace",
        created_by=user.id,
        input={"message": "给今天晚餐那顿记录打 4.5 分"},
        status="running",
    )
    db.add_all([family, user, membership, conv, run])
    db.flush()
    return family, user, conv, run


def test_effective_intent_message_for_run_merges_completed_same_run_answers_and_respects_cancel() -> None:
    assert effective_intent_message_for_run("给今天晚餐那顿记录打 4.5 分", []) == "给今天晚餐那顿记录打 4.5 分"

    # Cancelled / pending / empty artifacts must never alter the message.
    ignored_artifacts = [
        {"type": "human.input_result", "status": "cancelled", "payload": {"selectedOptionIds": ["all"], "summary": "两道菜都打 4.5 分"}},
        {"type": "human.input_result", "status": "completed", "payload": {"selectedOptionIds": [], "text": "", "summary": "已提交回答"}},
        {"type": "draft", "status": "completed", "payload": {"summary": "无关草稿"}},
    ]
    assert (
        effective_intent_message_for_run("给今天晚餐那顿记录打 4.5 分", ignored_artifacts)
        == "给今天晚餐那顿记录打 4.5 分"
    )

    completed_artifact = {
        "id": "human_input:req-1",
        "type": "human.input_result",
        "status": "completed",
        "payload": {
            "selectedOptionIds": ["all"],
            "text": "",
            "summary": "两道菜都打 4.5 分",
        },
    }
    combined = effective_intent_message_for_run("给今天晚餐那顿记录打 4.5 分", [completed_artifact])
    assert combined == "给今天晚餐那顿记录打 4.5 分\n两道菜都打 4.5 分"

    # Free-text cancellation in human_input answer must stay visible and fail closed!
    cancel_artifact = {
        "id": "human_input:req-2",
        "type": "human.input_result",
        "status": "completed",
        "payload": {
            "selectedOptionIds": [],
            "text": "算了不用了",
            "summary": "算了不用了",
        },
    }
    cancelled_combined = effective_intent_message_for_run("给今天晚餐那顿记录打 4.5 分", [cancel_artifact])
    denied = validate_intent_evidence(
        evidence={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"fields": ["action", "payload.foodEntryRatings[0].rating"], "text": "给今天晚餐那顿记录打 4.5 分"}
            ],
            "resolutionSources": [],
            "defaultedFields": [],
            "ambiguityCodes": [],
        },
        current_message=cancelled_combined,
        family_id="fam-pr6",
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("4.5"), "rating"),
        ),
        trusted_sources={},
        draft_type="meal_log",
    )
    assert "action" not in denied.verified_fields


def test_tool_gateway_rehydrates_same_run_read_tool_tape_entries_only(model_usage_db: Session, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.ai_auto_execution.intent_evidence.today_for_family",
        lambda _family_id: date(2026, 12, 11),
    )
    db = model_usage_db
    family, user, conv, run = _seed_family_and_run(db, suffix="tape")
    other_family, _, other_conv, other_run = _seed_family_and_run(db, suffix="other")
    same_family_other_run = AIAgentRun(
        id="run-pr6-other-same-fam",
        family_id=family.id,
        conversation_id=conv.id,
        agent_key="workspace_orchestrator",
        feature_key="ai_workspace",
        created_by=user.id,
        input={"message": "旧轮次"},
        status="completed",
    )
    db.add(same_family_other_run)
    food_1 = Food(
        id="food-1",
        family_id=family.id,
        name="测试装牛肉水饺",
        type=FoodType.INSTANT,
        category="主食",
        default_unit="袋",
        default_storage="冷冻",
        row_version=1,
        created_by=user.id,
        updated_by=user.id,
    )
    food_2 = Food(
        id="food-2",
        family_id=family.id,
        name="白味噌豆腐汤",
        type=FoodType.SELF_MADE,
        category="汤羹",
        default_unit="份",
        default_storage="冷藏",
        row_version=1,
        created_by=user.id,
        updated_by=user.id,
    )
    meal_log = MealLog(
        id="meal-17b23de12668",
        family_id=family.id,
        date=date(2026, 12, 11),
        meal_type=MealType.DINNER,
        participant_user_ids=[user.id],
        notes="",
        mood="",
        created_by=user.id,
        updated_by=user.id,
    )
    meal_food_1 = MealLogFood(
        id="meal-food-1",
        meal_log_id=meal_log.id,
        food_id=food_1.id,
        servings=Decimal("1"),
        note="",
    )
    meal_food_2 = MealLogFood(
        id="meal-food-2",
        meal_log_id=meal_log.id,
        food_id=food_2.id,
        servings=Decimal("1"),
        note="",
    )
    db.add_all([food_1, food_2, meal_log, meal_food_1, meal_food_2])
    db.flush()
    meal_log.row_version = 4
    db.flush()

    # 1. Valid same-run completed read tool (meal_log.read_recent)
    db.add(
        AIRunTapeEntry(
            id="tape-meal-read",
            family_id=family.id,
            run_id=run.id,
            conversation_id=conv.id,
            seq=1,
            step_index=1,
            entry_type="tool_result",
            role="tool",
            tool_call_id="call-meal-r1",
            tool_name="meal_log.read_recent",
            content_json={
                "status": "completed",
                "output": {
                    "items": [
                        {
                            "id": "meal-17b23de12668",
                            "rowVersion": 4,
                            "foods": [
                                {"id": "meal-food-1", "foodId": "food-1", "foodName": "测试装牛肉水饺"},
                                {"id": "meal-food-2", "foodId": "food-2", "foodName": "白味噌豆腐汤"},
                            ],
                        }
                    ]
                },
            },
        )
    )
    # 2. Failed read tool in same run -> MUST NOT be trusted
    db.add(
        AIRunTapeEntry(
            id="tape-failed-read",
            family_id=family.id,
            run_id=run.id,
            conversation_id=conv.id,
            seq=2,
            step_index=1,
            entry_type="tool_result",
            role="tool",
            tool_call_id="call-failed-r1",
            tool_name="food.search",
            content_json={
                "status": "failed",
                "output": {"items": [{"id": "food-bad", "name": "不应信任", "rowVersion": 1}]},
            },
        )
    )
    # 3. Completed status but output contains error -> MUST NOT be trusted
    db.add(
        AIRunTapeEntry(
            id="tape-error-output",
            family_id=family.id,
            run_id=run.id,
            conversation_id=conv.id,
            seq=3,
            step_index=1,
            entry_type="tool_result",
            role="tool",
            tool_call_id="call-error-output",
            tool_name="food.search",
            content_json={
                "status": "completed",
                "output": {"error": "failed", "items": [{"id": "food-err", "name": "错误结果", "rowVersion": 1}]},
            },
        )
    )
    # 4. Different run in same family -> MUST NOT be trusted
    db.add(
        AIRunTapeEntry(
            id="tape-other-run",
            family_id=family.id,
            run_id=same_family_other_run.id,
            conversation_id=conv.id,
            seq=1,
            step_index=1,
            entry_type="tool_result",
            role="tool",
            tool_call_id="call-other-run",
            tool_name="food.search",
            content_json={
                "status": "completed",
                "output": {"items": [{"id": "food-old-run", "name": "旧 run 食物", "rowVersion": 1}]},
            },
        )
    )
    # 5. Different family -> MUST NOT be trusted
    db.add(
        AIRunTapeEntry(
            id="tape-other-fam",
            family_id=other_family.id,
            run_id=other_run.id,
            conversation_id=other_conv.id,
            seq=1,
            step_index=1,
            entry_type="tool_result",
            role="tool",
            tool_call_id="call-other-fam",
            tool_name="food.search",
            content_json={
                "status": "completed",
                "output": {"items": [{"id": "food-other-fam", "name": "他家食物", "rowVersion": 1}]},
            },
        )
    )
    db.flush()

    human_input_artifact = {
        "id": "human_input:req-rate-1",
        "type": "human.input_result",
        "status": "completed",
        "payload": {
            "selectedOptionIds": ["all"],
            "text": "",
            "summary": "两道菜都打 4.5 分",
            "request": {
                "id": "req-rate-1",
                "options": [{"id": "all", "label": "两道菜都打 4.5 分"}],
            },
        },
    }
    tool_executor = ToolExecutor(
        build_workspace_tool_registry(),
        ToolContext(
            db=db,
            family_id=family.id,
            user_id=user.id,
            conversation_id=conv.id,
            run_id=run.id,
        ),
    )
    skill_context = SkillContext(
        db=db,
        family_id=family.id,
        user_id=user.id,
        conversation_id=conv.id,
        run_id=run.id,
        conversation=[],
        current_message="给今天晚餐那顿记录打 4.5 分",
        intent_evidence_message=effective_intent_message_for_run(
            "给今天晚餐那顿记录打 4.5 分",
            [human_input_artifact],
        ),
        tool_executor=tool_executor,
        current_run_artifacts=[human_input_artifact],
    )
    budget = OrchestratorBudgetConfig()
    state = OrchestratorRunState(
        active_skill_keys=[],
        profile_key="default",
        response_style="default",
        capability_policy=OrchestratorCapabilityPolicy(),
        base_budget_config=budget,
        budget_config=budget,
        injection_history=[],
        trace_round_index=2,
        message_id="msg-pr6-1",
        part_id="part-pr6-1",
        historical_tool_signatures=[],
    )
    injection_manager = SkillInjectionManager(build_workspace_skill_registry())
    OrchestratorToolGateway(context=skill_context, injection_manager=injection_manager, state=state)

    # Boundary assertions
    assert "call-meal-r1" in state.trusted_resolution_sources
    assert "call-failed-r1" not in state.trusted_resolution_sources
    assert "call-error-output" not in state.trusted_resolution_sources
    assert "call-other-run" not in state.trusted_resolution_sources
    assert "call-other-fam" not in state.trusted_resolution_sources

    # End-to-end TC-20 validation after human_input resume
    validation = validate_intent_evidence(
        evidence={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {
                    "text": "两道菜都打 4.5 分",
                    "fields": ["action", "payload.foodEntryRatings[0].rating", "payload.foodEntryRatings[1].rating"],
                }
            ],
            "resolutionSources": [
                {"kind": "tool_result", "fields": ["targetId"], "entityId": "meal-17b23de12668", "rowVersion": 4, "referenceId": "call-meal-r1"},
                {"kind": "tool_result", "fields": ["payload.foodEntryRatings[0].id"], "entityId": "meal-food-1", "referenceId": "call-meal-r1"},
                {"kind": "tool_result", "fields": ["payload.foodEntryRatings[1].id"], "entityId": "meal-food-2", "referenceId": "call-meal-r1"},
            ],
            "defaultedFields": [],
            "ambiguityCodes": [],
        },
        current_message=skill_context.intent_evidence_message or "",
        family_id=family.id,
        requirements=(
            CriticalEvidenceRequirement("action", "meal_log.rate_food", "explicit_action"),
            CriticalEvidenceRequirement("targetId", "meal-17b23de12668", "entity_id"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].id", "meal-food-1", "entity_id"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[0].rating", Decimal("4.5"), "rating"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[1].id", "meal-food-2", "entity_id"),
            CriticalEvidenceRequirement("payload.foodEntryRatings[1].rating", Decimal("4.5"), "rating"),
        ),
        trusted_sources=state.trusted_resolution_sources,
        draft_type="meal_log",
    )
    assert validation.reason_codes == (), f"Expected TC-20 resume auto-exec evidence pass, got {validation.reason_codes}"


def test_shopping_update_omitting_reason_preserves_existing_and_passes_safe_write_policy(model_usage_db: Session) -> None:
    db = model_usage_db
    family, user, conv, run = _seed_family_and_run(db, suffix="shop")
    item = ShoppingListItem(
        id="shopping-pr6-towel",
        family_id=family.id,
        title="厨房纸",
        quantity=Decimal("1"),
        unit="提",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        reason="厨房日用消耗品，用户指定采购",
        done=False,
        row_version=1,
        created_by=user.id,
        updated_by=user.id,
    )
    db.add(item)
    db.flush()

    policy = ShoppingSafeWritePolicy()

    trusted = {
        "call-shop": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-shop",
            family_id=family.id,
            entity_versions={item.id: 1},
            entity_values={item.id: {"entity_id": item.id, "text": "厨房纸"}},
        )
    }

    def _eval(raw_op_payload: dict[str, Any]):
        normalized = normalize_shopping_list_draft(
            db,
            family_id=family.id,
            conversation_id=conv.id,
            payload={
                "draftType": "shopping_list",
                "schemaVersion": "shopping_list_operation.v1",
                "operations": [
                    {
                        "action": "update",
                        "targetId": item.id,
                        "expectedRowVersion": 1,
                        "payload": raw_op_payload,
                    }
                ],
            },
        )
        reqs = policy.evidence_requirements(
            db=db,
            family_id=family.id,
            actor_user_id=user.id,
            payload=normalized,
        )
        validation = validate_intent_evidence(
            evidence={
                "intentClarity": "explicit_complete",
                "sourceQuotes": [
                    {
                        "text": "把购物清单里的厨房纸改成 2 提",
                        "fields": ["operations[0].action", "operations[0].payload.quantity", "operations[0].payload.unit"],
                    }
                ],
                "resolutionSources": [
                    {
                        "kind": "tool_result",
                        "fields": ["operations[0].targetId"],
                        "entityId": item.id,
                        "rowVersion": 1,
                        "referenceId": "call-shop",
                    }
                ],
                "defaultedFields": [],
                "ambiguityCodes": [],
            },
            current_message="把购物清单里的厨房纸改成 2 提",
            family_id=family.id,
            requirements=reqs,
            trusted_sources=trusted,
            draft_type="shopping_list",
        )
        ctx = AutoExecutionPolicyContext(
            db=db,
            family_id=family.id,
            actor_user_id=user.id,
            draft_type="shopping_list",
            payload=normalized,
            evidence=validation,
            authorization=EffectiveAuthorization(
                enabled=True,
                source="user_override",
                snapshot={"userOverride": True},
                reason_codes=(),
            ),
            auto_execution_attempted=False,
            has_continuation=False,
            registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
        )
        return normalized, policy.evaluate(ctx)

    # Omitting reason preserves existing reason and passes auto-execution policy
    preserved_payload, ok_eval = _eval({"quantity": 2, "unit": "提"})
    assert preserved_payload["operations"][0]["payload"]["reason"] == "厨房日用消耗品，用户指定采购"
    assert ok_eval.allowed is True, f"Expected policy allow when reason preserved, got {ok_eval.reason_codes}"

    # Unrequested reason fabrication still fails closed
    _, denied_eval = _eval({"quantity": 2, "unit": "提", "reason": "用户改为买 2 提"})
    assert denied_eval.allowed is False
    assert "intent_evidence_missing" in denied_eval.reason_codes

    # Stale read snapshot (item mutated & bumped to row_version=2 while paused) MUST fail closed
    # even when the update draft omits expectedRowVersion and re-normalizes against live DB!
    item.title = "擦手纸"
    item.quantity = Decimal("5")
    item.row_version = 2
    db.flush()
    stale_normalized = normalize_shopping_list_draft(
        db,
        family_id=family.id,
        conversation_id=conv.id,
        payload={
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "operations": [
                {
                    "action": "update",
                    "targetId": item.id,
                    "payload": {"quantity": 2, "unit": "提"},
                }
            ],
        },
    )
    stale_reqs = policy.evidence_requirements(
        db=db,
        family_id=family.id,
        actor_user_id=user.id,
        payload=stale_normalized,
    )
    stale_validation = validate_intent_evidence(
        evidence={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {
                    "text": "把购物清单里的厨房纸改成 2 提",
                    "fields": ["operations[0].action", "operations[0].payload.quantity", "operations[0].payload.unit"],
                }
            ],
            "resolutionSources": [
                {
                    "kind": "tool_result",
                    "fields": ["operations[0].targetId"],
                    "entityId": item.id,
                    "referenceId": "call-shop",
                }
            ],
            "defaultedFields": [],
            "ambiguityCodes": [],
        },
        current_message="把购物清单里的厨房纸改成 2 提",
        family_id=family.id,
        requirements=stale_reqs,
        trusted_sources=trusted,
        draft_type="shopping_list",
    )
    stale_eval = policy.evaluate(
        AutoExecutionPolicyContext(
            db=db,
            family_id=family.id,
            actor_user_id=user.id,
            draft_type="shopping_list",
            payload=stale_normalized,
            evidence=stale_validation,
            authorization=EffectiveAuthorization(
                enabled=True,
                source="user_override",
                snapshot={"userOverride": True},
                reason_codes=(),
            ),
            auto_execution_attempted=False,
            has_continuation=False,
            registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
        )
    )
    assert stale_eval.allowed is False
    assert "resolution_source_untrusted" in stale_eval.reason_codes

    # Split-source bypass guard (shopping.delete): citing BOTH stale v1 ("厨房纸")
    # AND fresh v2 ("擦手纸") in the same run MUST still fail closed (`all(...)`,
    # never `any(...)`) even when validate_intent_evidence accepted v1 grounding.
    dual_trusted = {
        **trusted,
        "call-shop-v2": TrustedResolutionSource(
            kind="tool_result",
            reference_id="call-shop-v2",
            family_id=family.id,
            entity_versions={item.id: 2},
            entity_values={item.id: {"entity_id": item.id, "text": "擦手纸"}},
        ),
    }
    delete_normalized = normalize_shopping_list_draft(
        db,
        family_id=family.id,
        conversation_id=conv.id,
        payload={
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "operations": [
                {
                    "action": "delete",
                    "targetId": item.id,
                    "expectedRowVersion": 2,
                    "payload": {"reason": ""},
                }
            ],
        },
    )
    delete_reqs = policy.evidence_requirements(
        db=db,
        family_id=family.id,
        actor_user_id=user.id,
        payload=delete_normalized,
    )
    dual_validation = validate_intent_evidence(
        evidence={
            "intentClarity": "explicit_complete",
            "sourceQuotes": [
                {"text": "把购物清单里的厨房纸删掉", "fields": ["operations[0].action"]},
            ],
            "resolutionSources": [
                {"kind": "tool_result", "fields": ["operations[0].targetId"], "entityId": item.id, "referenceId": "call-shop"},
                {"kind": "tool_result", "fields": ["operations[0].targetId"], "entityId": item.id, "referenceId": "call-shop-v2"},
            ],
            "defaultedFields": [],
            "ambiguityCodes": [],
        },
        current_message="把购物清单里的厨房纸删掉",
        family_id=family.id,
        requirements=delete_reqs,
        trusted_sources=dual_trusted,
        draft_type="shopping_list",
    )
    assert dual_validation.reason_codes == ()
    dual_eval = policy.evaluate(
        AutoExecutionPolicyContext(
            db=db,
            family_id=family.id,
            actor_user_id=user.id,
            draft_type="shopping_list",
            payload=delete_normalized,
            evidence=dual_validation,
            authorization=EffectiveAuthorization(
                enabled=True,
                source="user_override",
                snapshot={"userOverride": True},
                reason_codes=(),
            ),
            auto_execution_attempted=False,
            has_continuation=False,
            registered_revert_adapters=frozenset({"shopping_list.safe_write.v1"}),
        )
    )
    assert dual_eval.allowed is False
    assert "resolution_source_untrusted" in dual_eval.reason_codes


def test_tool_gateway_resets_rehydrated_tape_sources_across_approval_outcome(model_usage_db: Session) -> None:
    db = model_usage_db
    family, user, conv, run = _seed_family_and_run(db, suffix="approval-boundary")
    shop_old = ShoppingListItem(
        id="shop-old",
        family_id=family.id,
        title="旧厨房纸",
        quantity=Decimal("1"),
        unit="提",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        reason="",
        done=False,
        row_version=1,
        created_by=user.id,
        updated_by=user.id,
    )
    shop_fresh = ShoppingListItem(
        id="shop-fresh",
        family_id=family.id,
        title="厨房纸",
        quantity=Decimal("1"),
        unit="提",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        reason="",
        done=False,
        row_version=2,
        created_by=user.id,
        updated_by=user.id,
    )
    shop_mutated = ShoppingListItem(
        id="shop-mutated",
        family_id=family.id,
        title="擦手纸",
        quantity=Decimal("5"),
        unit="提",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        reason="",
        done=False,
        row_version=2,
        created_by=user.id,
        updated_by=user.id,
    )
    db.add_all([shop_old, shop_fresh, shop_mutated])
    db.flush()
    shop_fresh.row_version = 2
    shop_mutated.row_version = 2
    db.flush()
    db.add_all([
        AIRunTapeEntry(
            id="tape-before-approval",
            family_id=family.id,
            run_id=run.id,
            conversation_id=conv.id,
            seq=1,
            step_index=1,
            entry_type="tool_result",
            role="tool",
            tool_call_id="call-before-approval",
            tool_name="shopping.read",
            content_json={
                "status": "completed",
                "output": {"items": [{"id": "shop-old", "title": "旧厨房纸", "rowVersion": 1}]},
            },
        ),
        AIRunTapeEntry(
            id="tape-approval-outcome",
            family_id=family.id,
            run_id=run.id,
            conversation_id=conv.id,
            seq=2,
            step_index=1,
            entry_type="approval_outcome",
            role="user",
            content_json={"approvalId": "appr-1", "decision": "approved"},
        ),
        AIRunTapeEntry(
            id="tape-after-approval",
            family_id=family.id,
            run_id=run.id,
            conversation_id=conv.id,
            seq=3,
            step_index=2,
            entry_type="tool_result",
            role="tool",
            tool_call_id="call-after-approval",
            tool_name="shopping.read",
            content_json={
                "status": "completed",
                "output": {
                    "items": [
                        {"id": "shop-fresh", "title": "厨房纸", "rowVersion": 2},
                        {"id": "shop-mutated", "title": "厨房纸", "rowVersion": 1},
                    ]
                },
            },
        ),
    ])
    db.flush()

    tool_executor = ToolExecutor(
        build_workspace_tool_registry(),
        ToolContext(db=db, family_id=family.id, user_id=user.id, conversation_id=conv.id, run_id=run.id),
    )
    skill_context = SkillContext(
        db=db,
        family_id=family.id,
        user_id=user.id,
        conversation_id=conv.id,
        run_id=run.id,
        conversation=[],
        current_message="把购物清单里的厨房纸改成 2 提",
        tool_executor=tool_executor,
    )
    budget = OrchestratorBudgetConfig()
    state = OrchestratorRunState(
        active_skill_keys=[],
        profile_key="default",
        response_style="default",
        capability_policy=OrchestratorCapabilityPolicy(),
        base_budget_config=budget,
        budget_config=budget,
        injection_history=[],
        trace_round_index=2,
        message_id="msg-pr6-boundary",
        part_id="part-pr6-boundary",
        historical_tool_signatures=[],
    )
    OrchestratorToolGateway(
        context=skill_context,
        injection_manager=SkillInjectionManager(build_workspace_skill_registry()),
        state=state,
    )
    assert "call-before-approval" not in state.trusted_resolution_sources
    assert "call-after-approval" in state.trusted_resolution_sources
    rehydrated = state.trusted_resolution_sources["call-after-approval"]
    assert "shop-fresh" in rehydrated.entity_versions
    assert "shop-mutated" not in rehydrated.entity_versions
