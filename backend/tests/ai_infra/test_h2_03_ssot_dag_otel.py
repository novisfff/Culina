"""PR-H2-03 comprehensive tests:
1. Pydantic v2 Draft Schema SSOT + Strict Mode lossless compiler & strict-null stripping.
2. Generic `$ref` DAG Changesets (`bundle_kind = "generic_ref_dag"`) — out-of-order staging,
   4-entity atomic commit (`ingredient_profile -> recipe -> meal_plan + shopping_list`),
   AgentLoopEngine end-to-end flow, cycle / missing ref / deselected dependency / standalone rejection,
   and mid-DAG savepoint full rollback.
3. M2 Convergence — `Membership.food_avoidances` / `food_preferences` in `family.read_context`
   & `kitchen.read_planning_snapshot`, plus strict `archived_at` isolation.
4. Optional OpenTelemetry GenAI Semantic Conventions exporter (redacted, fail-open) &
   Owner-only `GET /api/ai/runs/{run_id}/trace/otel`.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.ai.evals.benchmark_loader import collect_tool_catalog_audit
from app.ai.observability.otel import (
    OTEL_GENAI_SCHEMA_URL,
    OtelGenAIExporter,
)
from app.ai.observability.tracer import AIRunTracer
from app.ai.runtime.provider import BaseChatProvider, ChatProviderResult
from app.ai.runtime.single_turn import (
    ModelCapabilities,
    ModelStreamEvent,
    SingleTurnModelProvider,
    SingleTurnRequest,
    SingleTurnResult,
    SingleTurnToolCall,
)
from app.ai.runtime.tooling import (
    chat_tool_definition_to_model_tool,
    is_strict_tool_schema_compatible,
)
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.family_context import execute_family_read_context
from app.ai.tools.catalog.inventory import (
    inventory_read_available_items,
    inventory_read_low_stock_items,
)
from app.ai.tools.catalog.kitchen import kitchen_read_planning_snapshot
from app.ai.tools.registry import build_workspace_tool_registry
from app.core.enums import (
    AIConversationVisibility,
    FoodType,
    IngredientQuantityTrackingMode,
    InventoryStatus,
    InventoryTargetType,
    MealType,
    MembershipStatus,
    UserRole,
)
from app.core.utils import create_id, utcnow
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIRunChangeset,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    MealLog,
    MealLogFood,
    Membership,
    Recipe,
    ShoppingListItem,
    User,
)
from app.services.ai_contracts.drafts import (
    DRAFT_CONTRACT_REGISTRY,
    RecipeBaseDraftModel,
    export_draft_json_schema,
    strip_strict_mode_nulls,
    try_compile_strict_json_schema,
    validate_draft_envelope,
)
from app.services.ai_operations.changeset_dag import (
    BUNDLE_KIND_GENERIC_REF_DAG,
    CHANGESET_APPROVAL_TYPE_DAG,
)
from app.services.ai_operations.drafts import normalize_ai_draft_payload
from app.services.ai_operations.staging_changeset import StagingChangesetService

from ._support import AIAgentInfraTestCase, patch_ai_workspace_provider

CHANGESET_HEADERS = {"X-Culina-AI-Draft-Contracts": "recipe_cook_operation.v2,changeset_bundle.v1"}


def _sample_recipe_steps() -> list[dict[str, Any]]:
    return [
        {
            "title": "准备食材",
            "text": "把白味噌用温水调开，嫩豆腐切小块，海带芽泡发洗净备用。",
            "icon": "bowl",
            "summary": "备齐配料并化开味噌",
            "estimated_minutes": 5,
            "tip": "味噌不要用沸水直接冲开，以免失去香气。",
            "key_points": ["温水化开味噌", "豆腐切均匀小块"],
        },
        {
            "title": "煮制汤底",
            "text": "锅中加清水大火烧开后转小火，下入海带芽和豆腐块煮 4 分钟至食材热透。",
            "icon": "pan",
            "summary": "小火煮出鲜味",
            "estimated_minutes": 5,
            "tip": "保持微沸即可，避免豆腐煮碎。",
            "key_points": ["转小火防碎", "煮约 4 分钟"],
        },
        {
            "title": "调入味噌出锅",
            "text": "关小火缓缓倒入化开的白味噌，搅拌均匀后微微起泡即关火盛碗。",
            "icon": "plate",
            "summary": "关火前调入味噌保留鲜香",
            "estimated_minutes": 3,
            "tip": "加入味噌后不要大火久沸。",
            "key_points": ["微泡即关火", "趁热享用"],
        },
    ]


class _ScriptedGenericDagProvider(BaseChatProvider, SingleTurnModelProvider):
    """Drives AgentLoopEngine through multi-skill Generic `$ref` DAG staging and submission."""

    model_name = "scripted-h2-03-dag-model"

    def __init__(self, *, plan_date: str) -> None:
        self.plan_date = plan_date
        self.round_count = 0

    @property
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            protocol="openai_chat",
            supports_vision=False,
            supports_strict_tools=False,
            supports_prompt_cache=False,
            supports_temperature=True,
            reasoning_mode="none",
            max_context_tokens=128000,
            max_output_tokens=4096,
        )

    @property
    def trace_protocol_name(self) -> str:
        return "openai_chat"

    def stream_turn(self, request: SingleTurnRequest):
        self.round_count += 1
        if self.round_count == 1:
            calls = [
                SingleTurnToolCall(
                    id="dag_call_inject",
                    name="skill.inject",
                    model_name="skill_inject",
                    args={"skills": ["ingredient_profile", "recipe_draft", "meal_plan"]},
                )
            ]
        elif self.round_count == 2:
            calls = [
                SingleTurnToolCall(
                    id="dag_call_ing",
                    name="ingredient_profile.create_draft",
                    model_name="ingredient_profile_create_draft",
                    args={
                        "stageInChangeset": True,
                        "tempRefKey": "ing_miso",
                        "draft": {
                            "draftType": "ingredient_profile",
                            "schemaVersion": "ingredient_profile_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-miso-create",
                                    "action": "create",
                                    "payload": {
                                        "name": "赤味噌",
                                        "category": "调味",
                                        "default_unit": "g",
                                        "quantity_tracking_mode": "track_quantity",
                                        "default_storage": "冷藏",
                                        "default_expiry_mode": "none",
                                    },
                                }
                            ],
                        },
                    },
                )
            ]
        elif self.round_count == 3:
            calls = [
                SingleTurnToolCall(
                    id="dag_call_recipe",
                    name="recipe.create_draft",
                    model_name="recipe_create_draft",
                    args={
                        "stageInChangeset": True,
                        "tempRefKey": "rec_miso",
                        "dependsOnRefs": ["ing_miso"],
                        "draft": {
                            "draftType": "recipe",
                            "schemaVersion": "recipe_operation.v1",
                            "action": "create",
                            "payload": {
                                "title": "赤味噌豆腐汤",
                                "servings": 2,
                                "prep_minutes": 15,
                                "difficulty": "easy",
                                "ingredient_items": [
                                    {
                                        "ingredient_id": "$ref:ing_miso",
                                        "ingredient_name": "赤味噌",
                                        "quantity": 30,
                                        "unit": "g",
                                        "note": "温水化开",
                                    }
                                ],
                                "steps": _sample_recipe_steps(),
                                "tips": "加入味噌后不要久沸。",
                                "scene_tags": ["汤羹", "快手菜"],
                            },
                        },
                    },
                )
            ]
        elif self.round_count == 4:
            calls = [
                SingleTurnToolCall(
                    id="dag_call_plan",
                    name="meal_plan.create_draft",
                    model_name="meal_plan_create_draft",
                    args={
                        "stageInChangeset": True,
                        "dependsOnRefs": ["rec_miso"],
                        "draft": {
                            "draftType": "meal_plan",
                            "schemaVersion": "meal_plan_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-dag-plan-1",
                                    "action": "create",
                                    "payload": {
                                        "date": self.plan_date,
                                        "mealType": "dinner",
                                        "title": "赤味噌豆腐汤",
                                        "foodId": "$ref:rec_miso",
                                        "recipeId": "$ref:rec_miso",
                                        "reason": "新建菜谱后顺手排进晚餐",
                                    },
                                }
                            ],
                        },
                    },
                )
            ]
        elif self.round_count == 5:
            calls = [
                SingleTurnToolCall(
                    id="dag_call_submit",
                    name="changeset.submit",
                    model_name="changeset_submit",
                    args={"title": "新建食材、菜谱与晚餐联动方案"},
                )
            ]
        else:
            calls = []
        result = SingleTurnResult(
            text="" if calls else "已为你准备好联动方案单，请确认。",
            tool_calls=calls,
            protocol="openai_chat",
        )
        yield ModelStreamEvent(kind="turn_completed", result=result)

    def generate_text(self, *args, **kwargs):
        return ChatProviderResult(text="ok", status="completed", model=self.model_name)

    def generate_json(self, *args, **kwargs):
        return ChatProviderResult(text="{}", status="completed", model=self.model_name)

    def run_with_tools(self, *args, **kwargs):
        return ChatProviderResult(text="ok", status="completed", model=self.model_name)


class TestPRH203SSOTDagM2AndOtel(AIAgentInfraTestCase):
    # ------------------------------------------------------------------
    # Pillar 1: Pydantic v2 Draft Schema SSOT & Strict Mode Compiler
    # ------------------------------------------------------------------

    def test_pillar1_all_nine_draft_contracts_ssot_and_budget(self) -> None:
        expected_draft_types = {
            "shopping_list",
            "meal_plan",
            "meal_log",
            "ingredient_profile",
            "food_profile",
            "inventory_intake",
            "inventory_operation",
            "recipe",
            "recipe_cook",
            "family_memory",
        }
        self.assertEqual(set(DRAFT_CONTRACT_REGISTRY.keys()), expected_draft_types)

        for draft_type, model_cls in DRAFT_CONTRACT_REGISTRY.items():
            exported = export_draft_json_schema(model_cls)
            self.assertEqual(exported["type"], "object", draft_type)
            self.assertIs(exported["additionalProperties"], False, draft_type)
            self.assertNotIn("$defs", str(exported), f"{draft_type} leaked unresolved $defs")

        audit = collect_tool_catalog_audit()
        self.assertEqual(audit.draftToolCount, 10)
        # PR 3 expanded aggregate catalog budget (<= 56,000 across all 10 draft tools) after eliminating
        # opaque `payload -> {"type": "object"}` collapsing and adding Chinese descriptions across all fields;
        # per-turn dynamic skill injection only exposes 1-2 draft tools at a time.
        self.assertLessEqual(audit.draftSchemaChars, 56000)

        valid = validate_draft_envelope(
            "meal_plan",
            {
                "draftType": "meal_plan",
                "schemaVersion": "meal_plan_operation.v1",
                "operations": [
                    {
                        "operationId": "op-p1-1",
                        "action": "create",
                        "payload": {
                            "date": "2026-07-20",
                            "mealType": "dinner",
                            "title": "番茄炒蛋",
                            "foodId": "$ref:recipe_1",
                        },
                    }
                ],
            },
        )
        self.assertEqual(valid["draftType"], "meal_plan")

        with self.assertRaises(ValueError):
            validate_draft_envelope(
                "meal_plan",
                {
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "unexpectedKey": 123,
                },
            )
        with self.assertRaises(ValueError):
            validate_draft_envelope(
                "meal_plan",
                {
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-p1-bad",
                            "action": "create",
                            "payload": {
                                "date": "2026-07-20",
                                "mealType": "midnight_invalid",
                                "title": "番茄炒蛋",
                                "foodId": "food-1",
                            },
                        }
                    ],
                },
            )

    def test_pillar1_strict_mode_lossless_compilation_and_null_stripping(self) -> None:
        registry = build_workspace_tool_registry()
        closed_tools = [
            "kitchen.read_planning_snapshot",
            "family.read_context",
            "food.search",
            "recipe.search",
            "ingredient.search",
            "inventory.read",
            "catalog.resolve",
            "shopping.read",
            "changeset.submit",
            "changeset.remove_item",
            "skill.inject",
        ]
        for tool_name in closed_tools:
            defn = registry.get(tool_name)
            strict_model_tool = chat_tool_definition_to_model_tool(defn, strict=True)
            func_spec = strict_model_tool["function"]
            self.assertIs(func_spec.get("strict"), True, f"{tool_name} should compile to strict=True")
            self.assertTrue(
                is_strict_tool_schema_compatible(func_spec["parameters"]),
                f"{tool_name} compiled schema must pass strict compatibility validator",
            )

        recipe_base_strict = try_compile_strict_json_schema(export_draft_json_schema(RecipeBaseDraftModel))
        self.assertIsNotNone(recipe_base_strict)
        assert recipe_base_strict is not None
        self.assertTrue(is_strict_tool_schema_compatible(recipe_base_strict))

        update_item_tool = chat_tool_definition_to_model_tool(
            registry.get("changeset.update_item"),
            strict=True,
        )
        self.assertNotIn("strict", update_item_tool["function"])
        self.assertEqual(
            update_item_tool["function"]["parameters"]["properties"]["payload"]["type"],
            "object",
        )
        self.assertNotIn("additionalProperties", update_item_tool["function"]["parameters"]["properties"]["payload"])

        schema = {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "string"},
                "limit": {"type": "integer"},
                "category": {"type": ["string", "null"]},
            },
        }
        cleaned = strip_strict_mode_nulls({"id": "abc", "limit": None, "category": None}, schema)
        self.assertEqual(cleaned, {"id": "abc", "category": None})
        kept_required_null = strip_strict_mode_nulls({"id": None, "limit": None}, schema)
        self.assertEqual(kept_required_null, {"id": None})

    # ------------------------------------------------------------------
    # Pillar 2: Generic `$ref` DAG Changesets
    # ------------------------------------------------------------------

    def _create_conversation_and_run(self) -> tuple[str, str]:
        conv_id = create_id("ai_conv")
        run_id = create_id("ai_run")
        with self.SessionLocal() as db:
            db.add(
                AIConversation(
                    id=conv_id,
                    family_id=self.family.id,
                    owner_user_id=self.user.id,
                    visibility=AIConversationVisibility.FAMILY,
                    prompt="DAG Test",
                    response="",
                    context={"workspace": True},
                    title="DAG Test",
                    summary="",
                    status="active",
                    created_by=self.user.id,
                )
            )
            db.add(
                AIAgentRun(
                    id=run_id,
                    family_id=self.family.id,
                    conversation_id=conv_id,
                    agent_key="workspace_orchestrator",
                    feature_key="ai_workspace_chat",
                    intent="general_chat",
                    input_summary="DAG Test",
                    context_summary={"runMetrics": {}},
                    output_summary="",
                    status="running",
                    model="scripted-model",
                    input={},
                    output={},
                    tool_calls=[],
                    created_by=self.user.id,
                )
            )
            db.commit()
        return conv_id, run_id

    def test_pillar2_generic_ref_dag_out_of_order_four_entity_atomic_commit(self) -> None:
        conv_id, run_id = self._create_conversation_and_run()
        plan_date = (date.today() + timedelta(days=2)).isoformat()

        # Stage ALL 4 drafts intentionally OUT OF ORDER:
        # 1. meal_plan -> depends on $ref:recipe_miso
        # 2. shopping_list -> depends on $ref:ing_miso
        # 3. recipe ($ref:recipe_miso) -> depends on $ref:ing_miso
        # 4. ingredient_profile ($ref:ing_miso) -> root producer
        with self.SessionLocal() as db:
            r_plan = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-dag-ooo-plan",
                            "action": "create",
                            "payload": {
                                "date": plan_date,
                                "mealType": "dinner",
                                "title": "白味噌豆腐汤",
                                "foodId": "$ref:recipe_miso",
                                "recipeId": "$ref:recipe_miso",
                                "reason": "刚创建的菜谱直接入排期",
                            },
                        }
                    ],
                },
                depends_on_refs=["recipe_miso"],
            )
            self.assertEqual(r_plan["bundleKind"], BUNDLE_KIND_GENERIC_REF_DAG)
            self.assertEqual(r_plan["dryRunStatus"], "warning")

            r_shop = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-dag-ooo-shop",
                            "action": "create",
                            "payload": {
                                "title": "白味噌",
                                "ingredient_id": "$ref:ing_miso",
                                "quantity": 250,
                                "unit": "g",
                                "reason": "做味噌汤用",
                            },
                        }
                    ],
                },
                depends_on_refs=["ing_miso"],
            )
            self.assertEqual(r_shop["bundleKind"], BUNDLE_KIND_GENERIC_REF_DAG)

            r_recipe = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="recipe",
                payload={
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "白味噌豆腐汤",
                        "servings": 2,
                        "prep_minutes": 15,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {
                                "ingredient_id": "$ref:ing_miso",
                                "ingredient_name": "白味噌",
                                "quantity": 30,
                                "unit": "g",
                                "note": "温水化开",
                            }
                        ],
                        "steps": _sample_recipe_steps(),
                        "tips": "关火前下味噌",
                        "scene_tags": ["汤羹"],
                    },
                },
                temp_ref_key="recipe_miso",
                depends_on_refs=["ing_miso"],
            )
            self.assertEqual(r_recipe["tempRefKey"], "recipe_miso")

            r_ing = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="ingredient_profile",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-white-miso",
                            "action": "create",
                            "payload": {
                                "name": "白味噌",
                                "category": "调味",
                                "default_unit": "g",
                                "quantity_tracking_mode": "track_quantity",
                                "default_storage": "冷藏",
                                "default_expiry_mode": "none",
                            },
                        }
                    ],
                },
                temp_ref_key="ing_miso",
            )
            self.assertEqual(r_ing["tempRefKey"], "ing_miso")

            changeset, approval, drafts = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
            )
            db.commit()
            approval_id = approval.id
            changeset_version = int(changeset.version)
            initial_values = approval.initial_values
            self.assertEqual(approval.approval_type, CHANGESET_APPROVAL_TYPE_DAG)
            self.assertEqual(changeset.bundle_kind, BUNDLE_KIND_GENERIC_REF_DAG)
            self.assertEqual(len(drafts), 4)
            items_by_type = {item["draftType"]: item for item in initial_values["changeset"]["items"]}
            self.assertEqual(items_by_type["ingredient_profile"]["tempRefKey"], "ing_miso")
            self.assertEqual(items_by_type["recipe"]["tempRefKey"], "recipe_miso")
            self.assertEqual(items_by_type["recipe"]["dependsOnRefs"], ["ing_miso"])
            self.assertEqual(items_by_type["meal_plan"]["dependsOnRefs"], ["recipe_miso"])
            self.assertEqual(items_by_type["shopping_list"]["dependsOnRefs"], ["ing_miso"])

        decision_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": changeset_version,
                "values": initial_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(decision_resp.status_code, 200, decision_resp.text)
        body = decision_resp.json()
        self.assertEqual(body["approval"]["status"], "approved")
        self.assertEqual(body["changeset"]["status"], "committed")
        self.assertEqual(body["operation_result"]["revert_availability"], "unsupported")
        self.assertEqual(len(body["operations"]), 4)

        with self.SessionLocal() as db:
            ing = db.scalar(select(Ingredient).where(Ingredient.family_id == self.family.id, Ingredient.name == "白味噌"))
            self.assertIsNotNone(ing)
            assert ing is not None

            recipe = db.scalar(select(Recipe).where(Recipe.family_id == self.family.id, Recipe.title == "白味噌豆腐汤"))
            self.assertIsNotNone(recipe)
            assert recipe is not None
            self.assertEqual([item.ingredient_id for item in recipe.ingredient_items], [ing.id])

            synced_food = db.scalar(
                select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe.id)
            )
            self.assertIsNotNone(synced_food)
            assert synced_food is not None

            plan = db.scalar(
                select(FoodPlanItem).where(
                    FoodPlanItem.family_id == self.family.id,
                    FoodPlanItem.food_id == synced_food.id,
                    FoodPlanItem.plan_date == date.fromisoformat(plan_date),
                )
            )
            self.assertIsNotNone(plan)

            shop = db.scalar(
                select(ShoppingListItem).where(
                    ShoppingListItem.family_id == self.family.id,
                    ShoppingListItem.ingredient_id == ing.id,
                )
            )
            self.assertIsNotNone(shop)
            assert shop is not None
            self.assertEqual(shop.title, "白味噌")

        replay_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{approval_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": changeset_version,
                "values": initial_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(replay_resp.status_code, 200, replay_resp.text)
        with self.SessionLocal() as db:
            ing_rows = list(db.scalars(select(Ingredient).where(Ingredient.family_id == self.family.id, Ingredient.name == "白味噌")))
            self.assertEqual(len(ing_rows), 1)

    def test_pillar2_generic_ref_dag_orchestrator_end_to_end(self) -> None:
        plan_date = (date.today() + timedelta(days=3)).isoformat()
        provider = _ScriptedGenericDagProvider(plan_date=plan_date)

        with patch_ai_workspace_provider(provider):
            resp = self.client.post(
                "/api/ai/chat",
                json={"message": "帮我新建赤味噌食材、赤味噌豆腐汤菜谱，并安排到晚餐"},
                headers=CHANGESET_HEADERS,
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["run"]["status"], "waiting_approval")
        approvals = data["included"]["approvals"]
        self.assertEqual(len(approvals), 1)
        approval = approvals[0]
        self.assertEqual(approval["approval_type"], CHANGESET_APPROVAL_TYPE_DAG)
        self.assertEqual(len(approval["initial_values"]["changeset"]["items"]), 3)

        decision_resp = self.client.post(
            f"/api/ai/conversations/{data['conversation_id']}/approvals/{approval['id']}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": approval["changeset_version"],
                "values": approval["initial_values"],
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(decision_resp.status_code, 200, decision_resp.text)
        with self.SessionLocal() as db:
            ing = db.scalar(select(Ingredient).where(Ingredient.family_id == self.family.id, Ingredient.name == "赤味噌"))
            recipe = db.scalar(select(Recipe).where(Recipe.family_id == self.family.id, Recipe.title == "赤味噌豆腐汤"))
            self.assertIsNotNone(ing)
            self.assertIsNotNone(recipe)
            assert ing is not None and recipe is not None
            synced_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe.id))
            self.assertIsNotNone(synced_food)
            assert synced_food is not None
            plan = db.scalar(select(FoodPlanItem).where(FoodPlanItem.family_id == self.family.id, FoodPlanItem.food_id == synced_food.id))
            self.assertIsNotNone(plan)

    def test_pillar2_dag_rejects_cycles_missing_refs_deselected_deps_and_standalone_refs(self) -> None:
        # 1. Cycle detection: food_a -> rec_b -> food_a
        conv_id, run_id = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="food_profile",
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "create",
                    "payload": {
                        "name": "环形食物A",
                        "type": "readyMade",
                        "category": "零食",
                        "recipe_id": "$ref:rec_b",
                    },
                },
                temp_ref_key="food_a",
                depends_on_refs=["rec_b"],
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="recipe",
                payload={
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "环形菜谱B",
                        "servings": 2,
                        "prep_minutes": 15,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {
                                "ingredient_id": "ingredient-tomato",
                                "ingredient_name": "番茄",
                                "quantity": 1,
                                "unit": "个",
                                "note": "",
                            }
                        ],
                        "steps": _sample_recipe_steps(),
                        "tips": "",
                        "scene_tags": ["家常菜"],
                    },
                },
                temp_ref_key="rec_b",
                depends_on_refs=["food_a"],
            )
            with self.assertRaises(ValueError) as ctx:
                StagingChangesetService.submit_changeset_for_approval(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conv_id,
                    run_id=run_id,
                )
            self.assertIn("cycle_detected", str(ctx.exception))
            db.rollback()

        # 2. Missing ref rejected on submit
        conv_id2, run_id2 = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id2,
                run_id=run_id2,
                message_id=None,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {"operationId": "op-ghost-1", "action": "create", "payload": {"title": "幽灵食材", "ingredient_id": "$ref:nonexistent_ing", "quantity": 1, "unit": "g"}}
                    ],
                },
            )
            with self.assertRaises(ValueError) as ctx:
                StagingChangesetService.submit_changeset_for_approval(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conv_id2,
                    run_id=run_id2,
                )
            self.assertIn("missing_ref", str(ctx.exception))
            db.rollback()

        # 3. Deselected upstream dependency -> HTTP 409 `deselected_dependency` (approval stays pending)
        conv_id3, run_id3 = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id3,
                run_id=run_id3,
                message_id=None,
                draft_type="ingredient_profile",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-kelp",
                            "action": "create",
                            "payload": {
                                "name": "昆布",
                                "category": "干货",
                                "default_unit": "g",
                                "quantity_tracking_mode": "track_quantity",
                                "default_storage": "常温",
                                "default_expiry_mode": "none",
                            },
                        }
                    ],
                },
                temp_ref_key="ing_kelp",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id3,
                run_id=run_id3,
                message_id=None,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {"operationId": "op-kelp-1", "action": "create", "payload": {"title": "昆布", "ingredient_id": "$ref:ing_kelp", "quantity": 50, "unit": "g"}}
                    ],
                },
                depends_on_refs=["ing_kelp"],
            )
            cs3, app3, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id3,
                run_id=run_id3,
            )
            db.commit()
            app3_id = app3.id
            cs3_ver = int(cs3.version)
            broken_values = app3.initial_values
            for item in broken_values["changeset"]["items"]:
                if item["draftType"] == "ingredient_profile":
                    item["selected"] = False

        resp_desel = self.client.post(
            f"/api/ai/conversations/{conv_id3}/approvals/{app3_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs3_ver,
                "values": broken_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(resp_desel.status_code, 409, resp_desel.text)
        detail = resp_desel.json()["detail"]
        self.assertEqual(detail["code"], "changeset_commit_conflict")
        self.assertEqual(detail["conflicts"][0]["code"], "deselected_dependency")
        with self.SessionLocal() as db:
            refreshed_app = db.get(AIApprovalRequest, app3_id)
            self.assertEqual(refreshed_app.status, "pending")
            self.assertIsNone(db.scalar(select(Ingredient).where(Ingredient.family_id == self.family.id, Ingredient.name == "昆布")))

        # 4. Standalone draft (non-changeset) MUST reject `$ref:` tokens!
        with self.SessionLocal() as db:
            with self.assertRaises(ValueError):
                normalize_ai_draft_payload(
                    db,
                    draft_type="shopping_list",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conv_id3,
                    payload={
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {"operationId": "op-kelp-standalone", "action": "create", "payload": {"title": "昆布", "ingredient_id": "$ref:ing_kelp", "quantity": 50, "unit": "g"}}
                        ],
                    },
                )

    def test_pillar2_mid_dag_downstream_failure_rolls_back_upstream_entities(self) -> None:
        conv_id, run_id = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="food_profile",
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "create",
                    "payload": {
                        "name": "自制回滚菜肴",
                        "type": "selfMade",
                        "category": "热菜",
                    },
                },
                temp_ref_key="food_rb",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-rb-shop-1",
                            "action": "create",
                            "payload": {
                                "title": "自制回滚菜肴",
                                "food_id": "$ref:food_rb",
                                "quantity": 1,
                                "unit": "份",
                            },
                        }
                    ],
                },
                depends_on_refs=["food_rb"],
            )
            cs, app, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
            )
            db.commit()
            app_id = app.id
            cs_id = cs.id
            cs_ver = int(cs.version)
            init_vals = app.initial_values

        resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{app_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_ver,
                "values": init_vals,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(resp.status_code, 409, resp.text)
        with self.SessionLocal() as db:
            self.assertIsNone(
                db.scalar(select(Food).where(Food.family_id == self.family.id, Food.name == "自制回滚菜肴"))
            )
            self.assertIsNone(
                db.scalar(select(ShoppingListItem).where(ShoppingListItem.family_id == self.family.id, ShoppingListItem.title == "自制回滚菜肴"))
            )
            self.assertEqual(db.get(AIApprovalRequest, app_id).status, "pending")
            self.assertEqual(db.get(AIRunChangeset, cs_id).status, "pending_approval")

    # ------------------------------------------------------------------
    # Pillar 3: M2 Member Dietary Context & Archive Isolation Convergence
    # ------------------------------------------------------------------

    def test_pillar3_m2_member_dietary_context_and_archive_isolation(self) -> None:
        today = date.today()
        with self.SessionLocal() as db:
            family = db.get(Family, self.family.id)
            assert family is not None
            family.food_preferences = ["清淡", "少油"]
            family.food_avoidances = ["花生"]

            owner_membership = db.get(Membership, self.membership.id)
            assert owner_membership is not None
            owner_membership.food_preferences = ["少油", "海鲜"]
            owner_membership.food_avoidances = ["香菜"]

            invited_user = User(
                id=create_id("user"),
                username=f"invited_{create_id('u')[:6]}",
                display_name="未加入成员",
                email="invited_h203@example.com",
                avatar_seed="inv",
            )
            db.add(invited_user)
            db.flush()
            db.add(
                Membership(
                    id=create_id("mem"),
                    family_id=self.family.id,
                    user_id=invited_user.id,
                    role=UserRole.MEMBER,
                    status=MembershipStatus.INVITED,
                    food_preferences=["重辣"],
                    food_avoidances=["大蒜"],
                )
            )

            archived_ing = Ingredient(
                id=create_id("ing"),
                family_id=self.family.id,
                name="已归档老干妈",
                category="调味",
                default_unit="g",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                default_storage="常温",
                default_low_stock_threshold=Decimal("50"),
                archived_at=utcnow(),
            )
            db.add(archived_ing)
            db.flush()
            db.add(
                InventoryItem(
                    id=create_id("inv"),
                    family_id=self.family.id,
                    target_type=InventoryTargetType.INGREDIENT.value,
                    ingredient_id=archived_ing.id,
                    quantity=Decimal("10"),
                    unit="g",
                    low_stock_threshold=Decimal("50"),
                    purchase_date=today,
                    expiry_date=today + timedelta(days=2),
                    storage_location="常温",
                    status=InventoryStatus.FRESH,
                )
            )

            archived_food = Food(
                id=create_id("food"),
                family_id=self.family.id,
                name="已归档即食拉面",
                type=FoodType.INSTANT,
                category="主食",
                default_unit="盒",
                default_storage="常温",
                default_low_stock_threshold=Decimal("2"),
                archived_at=utcnow(),
            )
            db.add(archived_food)
            db.flush()
            db.add(
                InventoryItem(
                    id=create_id("inv"),
                    family_id=self.family.id,
                    target_type=InventoryTargetType.FOOD.value,
                    food_id=archived_food.id,
                    quantity=Decimal("1"),
                    unit="盒",
                    low_stock_threshold=Decimal("2"),
                    purchase_date=today,
                    storage_location="常温",
                    status=InventoryStatus.FRESH,
                )
            )
            db.add(
                FoodPlanItem(
                    id=create_id("plan"),
                    family_id=self.family.id,
                    plan_date=today + timedelta(days=1),
                    meal_type=MealType.LUNCH,
                    food_id=archived_food.id,
                    status="planned",
                )
            )
            db.commit()

            ctx = ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="",
                run_id="run-m2-check",
            )
            fam = execute_family_read_context(ctx, {})
            # Aligned with M2-05b SSOT (`collect_effective_family_dietary_context`):
            # `preferences`/`avoidances` & `effectivePreferences`/`effectiveAvoidances` merge Family + ACTIVE Memberships.
            self.assertEqual(fam["preferences"], ["清淡", "少油", "海鲜"])
            self.assertEqual(fam["avoidances"], ["花生", "香菜"])
            self.assertEqual(fam["effectivePreferences"], ["清淡", "少油", "海鲜"])
            self.assertEqual(fam["effectiveAvoidances"], ["花生", "香菜"])
            self.assertEqual(len(fam["members"]), 1)
            self.assertEqual(fam["members"][0]["foodPreferences"], ["少油", "海鲜"])
            self.assertEqual(fam["members"][0]["foodAvoidances"], ["香菜"])

            avail = inventory_read_available_items(ctx, {"limit": 50})
            avail_names = {item["name"] for item in avail["items"]}
            self.assertNotIn("已归档老干妈", avail_names)
            self.assertNotIn("已归档即食拉面", avail_names)

            low = inventory_read_low_stock_items(ctx, {"limit": 50})
            low_names = {item["name"] for item in low["items"]}
            self.assertNotIn("已归档老干妈", low_names)
            self.assertNotIn("已归档即食拉面", low_names)

            snap = kitchen_read_planning_snapshot(ctx, {})
            self.assertEqual(snap["family"]["effectiveAvoidances"], ["花生", "香菜"])
            snap_inv_names = {
                item["name"]
                for bucket in ("expiringItems", "lowStockItems", "availableHighlights")
                for item in snap["inventory"][bucket]
            }
            self.assertNotIn("已归档老干妈", snap_inv_names)
            self.assertNotIn("已归档即食拉面", snap_inv_names)

            archived_plan = next(
                (p for p in snap["upcomingPlans"] if p["title"] == "已归档即食拉面"),
                None,
            )
            self.assertIsNotNone(archived_plan)
            assert archived_plan is not None
            self.assertIs(archived_plan["foodArchived"], True)
            self.assertIsNone(archived_plan["foodId"])
            self.assertIsNone(archived_plan["recipeId"])

    # ------------------------------------------------------------------
    # Pillar 4: Optional OpenTelemetry GenAI Exporter & Owner Endpoint
    # ------------------------------------------------------------------

    def test_pillar4_otel_genai_exporter_redaction_fail_open_and_owner_endpoint(self) -> None:
        conv_id, run_id = self._create_conversation_and_run()
        exported: list[dict[str, Any]] = []
        exporter = OtelGenAIExporter(
            enabled=True,
            service_name="culina-ai-test",
            capture_content=False,
            sink=exported.append,
        )

        with self.SessionLocal() as db:
            tracer = AIRunTracer(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conv_id,
                user_id=self.user.id,
                otel_exporter=exporter,
            )
            with tracer.start_span(
                "run",
                "orchestrator_run",
                input_summary={"promptText": "这是敏感隐私用户输入", "model": "gpt-5-mini"},
            ) as run_span:
                with tracer.start_span(
                    "orchestrator_round",
                    "round_1",
                    parent_span_id=run_span.span_id,
                    round_index=1,
                    input_summary={"model": "gpt-5-mini"},
                ) as round_span:
                    round_span.set_output_summary(
                        {
                            "model": "gpt-5-mini",
                            "responseText": "敏感回复正文",
                            "tokenUsage": {
                                "inputTokens": 1200,
                                "outputTokens": 240,
                                "cachedTokens": 900,
                            },
                        }
                    )
                    tracer.record_event(
                        "tool_call",
                        "kitchen.read_planning_snapshot",
                        parent_span_id=round_span.span_id,
                        round_index=1,
                        payload={
                            "toolCallId": "call_snap_1",
                            "inputKeys": ["expiringDays", "secret prompt leaked as key"],
                        },
                    )
                    tracer.record_event(
                        "tool_call",
                        "food.read_by_id",
                        status="failed",
                        parent_span_id=round_span.span_id,
                        round_index=1,
                        error_code="unknown_entity_id",
                        error_message="食物不存在",
                    )
                    bad_span = tracer.start_span(
                        "tool_call",
                        "food.search",
                        parent_span_id=round_span.span_id,
                        round_index=1,
                    )
                    bad_span.finish(
                        status="failed",
                        error_code="free form sensitive exception text leaked",
                        exception_type="ValueError",
                    )

            from app.models.domain import AIRunLLMExchange

            exchange = AIRunLLMExchange(
                id=create_id("llm_ex"),
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conv_id,
                trace_id=tracer.trace_id,
                span_id=round_span.span_id,
                provider_round=1,
                attempt_index=1,
                mode="responses_stream",
                model="gpt-5-mini",
                request_messages=[{"role": "user", "content": "极其隐私的家庭内容"}],
                request_tools=[],
                request_options={"provider": "openai"},
                response_message={"finish_reason": "stop"},
                response_text="极其隐私的回复正文",
                input_tokens=1200,
                output_tokens=240,
                total_tokens=1440,
                cached_tokens=900,
                token_usage={"inputTokens": 1200, "outputTokens": 240, "cachedTokens": 900},
                status="completed",
                started_at=utcnow(),
                ended_at=utcnow(),
                duration_ms=420,
            )
            db.add(exchange)
            db.commit()
            exporter.export_exchange(exchange)

        by_op = {rec["attributes"]["gen_ai.operation.name"]: rec for rec in exported}
        self.assertIn("invoke_agent", by_op)
        self.assertIn("chat", by_op)
        self.assertIn("execute_tool", by_op)
        chat_attrs = by_op["chat"]["attributes"]
        self.assertEqual(by_op["chat"]["kind"], "CLIENT")
        self.assertEqual(chat_attrs["gen_ai.request.model"], "gpt-5-mini")
        self.assertEqual(chat_attrs["gen_ai.usage.input_tokens"], 1200)
        self.assertEqual(chat_attrs["gen_ai.usage.output_tokens"], 240)
        self.assertEqual(chat_attrs["gen_ai.usage.cache_read_input_tokens"], 900)
        serialized_dump = str(exported)
        self.assertNotIn("这是敏感隐私用户输入", serialized_dump)
        self.assertNotIn("敏感回复正文", serialized_dump)
        self.assertNotIn("极其隐私的家庭内容", serialized_dump)
        self.assertNotIn("极其隐私的回复正文", serialized_dump)
        self.assertNotIn("secret prompt leaked as key", serialized_dump)
        self.assertNotIn("free form sensitive exception text leaked", serialized_dump)

        failed_free_text = next(
            rec for rec in exported if rec["attributes"].get("gen_ai.tool.name") == "food.search"
        )
        self.assertEqual(failed_free_text["attributes"]["error.type"], "ValueError")
        self.assertNotIn("culina.error.code", failed_free_text["attributes"])
        self.assertNotIn("description", failed_free_text["status"])

        failed_tool = next(
            rec for rec in exported if rec["attributes"].get("gen_ai.tool.name") == "food.read_by_id"
        )
        self.assertEqual(failed_tool["status"]["code"], "ERROR")
        self.assertEqual(failed_tool["attributes"]["error.type"], "unknown_entity_id")

        def _boom(_record: dict[str, Any]) -> None:
            raise RuntimeError("otel collector down")

        broken_exporter = OtelGenAIExporter(enabled=True, sink=_boom)
        with self.SessionLocal() as db:
            tracer2 = AIRunTracer(
                db=db,
                family_id=self.family.id,
                run_id=run_id,
                conversation_id=conv_id,
                user_id=self.user.id,
                otel_exporter=broken_exporter,
            )
            with tracer2.start_span("tool_call", "family.read_context"):
                pass

        # Owner -> HTTP 200
        owner_resp = self.client.get(f"/api/ai/runs/{run_id}/trace/otel")
        self.assertEqual(owner_resp.status_code, 200, owner_resp.text)
        otel_body = owner_resp.json()
        self.assertEqual(otel_body["runId"], run_id)
        self.assertEqual(otel_body["schemaUrl"], OTEL_GENAI_SCHEMA_URL)
        self.assertGreaterEqual(len(otel_body["spans"]), 4)
        self.assertTrue(
            any(
                span["attributes"].get("gen_ai.usage.cache_read_input_tokens") == 900
                for span in otel_body["spans"]
            )
        )

        # Same-family regular member -> HTTP 403!
        member_user, member_membership = self.create_family_member(user_id="user-otel-member")
        self.authenticate_as(member_user.id, member_membership.id)
        forbidden_resp = self.client.get(f"/api/ai/runs/{run_id}/trace/otel")
        self.assertEqual(forbidden_resp.status_code, 403)

        # Outsider owner from another family -> HTTP 404!
        with self.SessionLocal() as db:
            outsider_user = User(
                id="user-otel-outsider",
                username="outsider-otel",
                display_name="外家主理人",
                avatar_seed="",
                is_active=True,
            )
            outsider_membership = Membership(
                id="membership-otel-outsider",
                family_id=self.other_family.id,
                user_id=outsider_user.id,
                role=UserRole.OWNER,
                status=MembershipStatus.ACTIVE,
            )
            db.add_all([outsider_user, outsider_membership])
            db.commit()
        self.authenticate_as("user-otel-outsider", "membership-otel-outsider")
        not_found_resp = self.client.get(f"/api/ai/runs/{run_id}/trace/otel")
        self.assertEqual(not_found_resp.status_code, 404)

    # ------------------------------------------------------------------
    # Round 1 Audit Regression Tests
    # ------------------------------------------------------------------

    def test_r1_strict_compiler_edge_cases_and_food_tag_max_length(self) -> None:
        from app.services.ai_contracts.drafts.base import (
            strip_strict_mode_nulls,
            try_compile_strict_json_schema,
        )

        # 1. Dict-valued additionalProperties fails closed without TypeError.
        subschema_open = {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "additionalProperties": {"type": "string"},
        }
        self.assertIsNone(try_compile_strict_json_schema(subschema_open))

        # 2. Omitted additionalProperties (open object) fails closed instead of silently closing.
        omitted_ap = {
            "type": "object",
            "properties": {"id": {"type": "string"}},
        }
        self.assertIsNone(try_compile_strict_json_schema(omitted_ap))

        # 3. strip_strict_mode_nulls strips strict-mode padding nulls inside arrays of anyOf objects
        # while preserving explicitly nullable fields.
        union_schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["items"],
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "anyOf": [
                            {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["kind"],
                                "properties": {
                                    "kind": {"type": "string", "enum": ["create"]},
                                    "title": {"type": "string"},
                                    "note": {"type": ["string", "null"]},
                                },
                            },
                            {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["kind", "targetId"],
                                "properties": {
                                    "kind": {"type": "string", "enum": ["delete"]},
                                    "targetId": {"type": "string"},
                                },
                            },
                        ]
                    },
                }
            },
        }
        cleaned = strip_strict_mode_nulls(
            {"items": [{"kind": "create", "title": None, "note": None}]},
            union_schema,
        )
        self.assertEqual(cleaned, {"items": [{"kind": "create", "note": None}]})

        # 4. FoodProfileDraftModel restores 40-char per-tag limit on flavor_tags / scene_tags.
        with self.assertRaises(ValueError):
            validate_draft_envelope(
                "food_profile",
                {
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "create",
                    "payload": {
                        "name": "椒盐排骨",
                        "type": "selfMade",
                        "category": "热菜",
                        "flavor_tags": ["超" * 41],
                    },
                },
            )

    def test_r1_dag_attr_mismatch_replay_order_stale_deps_and_attachment_guard(self) -> None:
        from app.ai.tools.catalog.changeset import changeset_update_item
        from app.ai.workflows.runner_support.attachments import InvalidCurrentAttachmentError
        from app.models.domain import MediaAsset

        plan_date = (date.today() + timedelta(days=3)).isoformat()

        # 1. `$ref:r.recipe_id` on `meal_plan.foodId` is rejected at DAG validation time.
        conv_bad, run_bad = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            base_ing = Ingredient(
                id=create_id("ing"),
                family_id=self.family.id,
                name="基础鸡腿肉",
                category="肉类",
                default_unit="g",
                default_storage="冷藏",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(base_ing)
            db.flush()
            base_ing_id = base_ing.id
            base_ing_name = base_ing.name
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_bad,
                run_id=run_bad,
                message_id=None,
                draft_type="recipe",
                payload={
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "香菇滑鸡",
                        "servings": 2,
                        "prep_minutes": 20,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {"ingredient_id": base_ing_id, "ingredient_name": base_ing_name, "quantity": 100, "unit": "g", "note": ""}
                        ],
                        "steps": [
                            {"title": "步骤一", "text": "洗净切块", "icon": "bowl", "summary": "切块", "estimated_minutes": 5, "tip": "", "key_points": ["洗净"]},
                            {"title": "步骤二", "text": "大火翻炒", "icon": "pan", "summary": "翻炒", "estimated_minutes": 10, "tip": "", "key_points": ["大火"]},
                            {"title": "步骤三", "text": "装盘出锅", "icon": "plate", "summary": "出锅", "estimated_minutes": 5, "tip": "", "key_points": ["装盘"]},
                        ],
                        "tips": "",
                        "scene_tags": ["晚餐"],
                    },
                },
                temp_ref_key="rec_bad_attr",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_bad,
                run_id=run_bad,
                message_id=None,
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-bad-attr",
                            "action": "create",
                            "payload": {"date": plan_date, "mealType": "dinner", "title": "香菇滑鸡", "foodId": "$ref:rec_bad_attr.recipe_id"},
                        }
                    ],
                },
            )
            with self.assertRaisesRegex(ValueError, "incompatible_ref_type"):
                StagingChangesetService.submit_changeset_for_approval(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conv_bad,
                    run_id=run_bad,
                )

        # 2. Reverse-staged DAG idempotent replay keeps exact topological execution order & representative IDs,
        # and `changeset.update_item` enforces attachment ownership + clears stale payload-derived deps!
        conv_rev, run_rev = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            real_ing = Ingredient(
                id=create_id("ing"),
                family_id=self.family.id,
                name="现成生抽",
                category="调味",
                default_unit="ml",
                default_storage="常温",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(real_ing)
            from app.core.enums import MediaSource

            other_media = MediaAsset(
                id=create_id("media"),
                family_id=self.family.id,
                entity_type="recipe",
                entity_id="some-other-recipe",
                url="/media/test/other-recipe.jpg",
                file_path="test/other-recipe.jpg",
                source=MediaSource.UPLOAD,
                size_bytes=1234,
                name="other.jpg",
                alt="other",
                created_by=self.user.id,
            )
            db.add(other_media)
            db.flush()

            # Stage consumer FIRST (seq=1), producer SECOND (seq=2)
            r_shop = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_rev,
                run_id=run_rev,
                message_id=None,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {"operationId": "op-truffle-1", "action": "create", "payload": {"title": "黑松露酱", "ingredient_id": "$ref:ing_truffle", "quantity": 1, "unit": "瓶"}}
                    ],
                },
            )
            r_ing = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_rev,
                run_id=run_rev,
                message_id=None,
                draft_type="ingredient_profile",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-truffle",
                            "action": "create",
                            "payload": {
                                "name": "黑松露酱",
                                "category": "调味",
                                "default_unit": "瓶",
                                "default_storage": "冷藏",
                                "default_expiry_mode": "none",
                            },
                        }
                    ],
                },
                temp_ref_key="ing_truffle",
            )
            # `changeset.update_item` MUST block cross-entity stale media_id!
            tool_ctx = ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_rev,
                run_id=run_rev,
                current_message_attachments=[],
            )
            with self.assertRaises(InvalidCurrentAttachmentError):
                changeset_update_item(
                    tool_ctx,
                    {
                        "itemDraftId": r_ing["itemDraftId"],
                        "payload": {
                            "draftType": "ingredient_profile",
                            "schemaVersion": "ingredient_profile_operation.v1",
                            "operations": [
                                {
                                    "operationId": "op-truffle",
                                    "action": "create",
                                    "payload": {
                                        "name": "黑松露酱",
                                        "category": "调味",
                                        "default_unit": "瓶",
                                        "default_storage": "冷藏",
                                        "default_expiry_mode": "none",
                                        "media_ids": [other_media.id],
                                    },
                                }
                            ],
                        },
                    },
                )

            # Replacing `$ref:ing_truffle` with real ingredient_id clears stale payload-derived dep!
            updated_shop = changeset_update_item(
                tool_ctx,
                {
                    "itemDraftId": r_shop["itemDraftId"],
                    "payload": {
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {"operationId": "op-real-ing-1", "action": "create", "payload": {"title": real_ing.name, "ingredient_id": real_ing.id, "quantity": 1, "unit": "ml"}}
                        ],
                    },
                },
            )
            self.assertEqual(updated_shop["dependsOnRefs"], [])

            # Restore `$ref:ing_truffle` so we test reverse-staged topological replay!
            restored_shop = changeset_update_item(
                tool_ctx,
                {
                    "itemDraftId": r_shop["itemDraftId"],
                    "payload": {
                        "draftType": "shopping_list",
                        "schemaVersion": "shopping_list_operation.v1",
                        "operations": [
                            {"operationId": "op-truffle-restore-1", "action": "create", "payload": {"title": "黑松露酱", "ingredient_id": "$ref:ing_truffle", "quantity": 1, "unit": "瓶"}}
                        ],
                    },
                },
            )
            self.assertEqual(restored_shop["dependsOnRefs"], ["ing_truffle"])

            cs_rev, app_rev, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_rev,
                run_id=run_rev,
            )
            db.commit()
            app_rev_id = app_rev.id
            cs_rev_ver = int(cs_rev.version)
            init_rev = app_rev.initial_values

        first_resp = self.client.post(
            f"/api/ai/conversations/{conv_rev}/approvals/{app_rev_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_rev_ver,
                "values": init_rev,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(first_resp.status_code, 200, first_resp.text)
        first_body = first_resp.json()
        # Producer (ingredient_profile, seq=2) ran FIRST before consumer (shopping_list, seq=1)!
        self.assertEqual(first_body["draft"]["draft_type"], "ingredient_profile")

        replay_resp = self.client.post(
            f"/api/ai/conversations/{conv_rev}/approvals/{app_rev_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_rev_ver,
                "values": init_rev,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(replay_resp.status_code, 200, replay_resp.text)
        replay_body = replay_resp.json()
        self.assertEqual(replay_body["draft"]["id"], first_body["draft"]["id"])
        self.assertEqual(replay_body["operation"]["id"], first_body["operation"]["id"])
        self.assertEqual(
            [op["id"] for op in replay_body["operations"]],
            [op["id"] for op in first_body["operations"]],
        )

    def test_r2_deferred_inventory_intake_approval_and_frontend_edit_commit(self) -> None:
        import copy
        from app.services.ai_contracts.drafts.base import _make_nullable

        # P3-b: _make_nullable wraps bare $ref / allOf schemas cleanly.
        self.assertEqual(
            _make_nullable({"$ref": "#/$defs/Item"}),
            {"anyOf": [{"$ref": "#/$defs/Item"}, {"type": "null"}]},
        )

        # P1: Deferred `$ref:` inventory_intake with explicit null expected*RowVersion, missing
        # food storageLocation, and frontend-materialized edits commits cleanly via HTTP 200.
        intake_date = date.today().isoformat()
        conv_id, run_id = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="ingredient_profile",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-quinoa",
                            "action": "create",
                            "payload": {
                                "name": "有机藜麦",
                                "category": "粮油",
                                "default_unit": "g",
                                "default_storage": "常温",
                                "default_expiry_mode": "none",
                            },
                        }
                    ],
                },
                temp_ref_key="ing_quinoa",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="food_profile",
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "create",
                    "payload": {
                        "name": "速食燕麦杯",
                        "type": "instant",
                        "category": "主食",
                        "default_unit": "盒",
                        "default_storage": "常温",
                    },
                },
                temp_ref_key="food_oats",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="inventory_intake",
                payload={
                    "draftType": "inventory_intake",
                    "schemaVersion": "inventory_intake.v1",
                    "sourceType": "manual_text",
                    "intakeDate": intake_date,
                    "intakeDateSource": "family_today",
                    "items": [
                        {
                            "lineId": "line-quinoa",
                            "sourceLineId": "src-quinoa",
                            "sourceText": "有机藜麦 500g",
                            "sourceKind": "direct",
                            "action": "stock_only",
                            "title": "有机藜麦",
                            "targetKind": "exact_ingredient",
                            "targetId": "$ref:ing_quinoa",
                            "expectedIngredientRowVersion": None,
                            "enteredQuantity": 500,
                            "enteredUnit": "g",
                            "storageLocation": "常温",
                        },
                        {
                            "lineId": "line-oats",
                            "sourceLineId": "src-oats",
                            "sourceText": "速食燕麦杯 3盒",
                            "sourceKind": "direct",
                            "action": "stock_only",
                            "title": "速食燕麦杯",
                            "targetKind": "food",
                            "targetId": "$ref:food_oats",
                            "expectedFoodRowVersion": None,
                            "enteredQuantity": 3,
                            "enteredUnit": "盒",
                        },
                    ],
                    "ignoredItems": [],
                },
            )
            cs, app, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
            )
            db.commit()
            app_id = app.id
            cs_ver = int(cs.version)
            edited_values = copy.deepcopy(app.initial_values)

        # Simulate frontend `inventoryIntakeDraftFromRecord` editing quantity + notes while keeping null row versions & {} before.
        intake_item = next(
            entry for entry in edited_values["changeset"]["items"] if entry["draftType"] == "inventory_intake"
        )
        intake_item["payload"]["items"][0]["enteredQuantity"] = 600
        intake_item["payload"]["items"][0]["notes"] = "前端微调数量"
        intake_item["payload"]["items"][0]["before"] = {}
        intake_item["payload"]["items"][0]["expectedIngredientRowVersion"] = None
        intake_item["payload"]["items"][1]["before"] = {}
        intake_item["payload"]["items"][1]["expectedFoodRowVersion"] = None

        resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{app_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_ver,
                "values": edited_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["changeset"]["status"], "committed")
        self.assertEqual(len(body["operations"]), 3)

        with self.SessionLocal() as db:
            quinoa = db.scalar(select(Ingredient).where(Ingredient.family_id == self.family.id, Ingredient.name == "有机藜麦"))
            oats = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.name == "速食燕麦杯"))
            self.assertIsNotNone(quinoa)
            self.assertIsNotNone(oats)
            assert quinoa is not None and oats is not None
            quinoa_inv = db.scalar(
                select(InventoryItem).where(
                    InventoryItem.family_id == self.family.id,
                    InventoryItem.ingredient_id == quinoa.id,
                )
            )
            oats_inv = db.scalar(
                select(InventoryItem).where(
                    InventoryItem.family_id == self.family.id,
                    InventoryItem.food_id == oats.id,
                )
            )
            self.assertIsNotNone(quinoa_inv)
            self.assertIsNotNone(oats_inv)
            assert quinoa_inv is not None and oats_inv is not None
            self.assertEqual(quinoa_inv.quantity, Decimal("600"))
            self.assertEqual(oats_inv.quantity, Decimal("3"))
            self.assertEqual(oats_inv.storage_location, "常温")

    def test_pr5a_changeset_deferred_omitted_operation_id_and_pure_create_edits(self) -> None:
        """PR 5a regression:
        1) Deferred `$ref:` meal_plan & shopping_list sub-drafts omitting optional `operationId`
           receive deterministic `operationId` during staging and commit cleanly.
        2) Pure-create `shopping_list` / `meal_plan` sub-drafts inside a changeset permit adding
           create operations without `operationId` at approval time, while rejecting injected
           mutations or targetId/version baseline tampering with HTTP 409.
        """
        import copy

        today = date.today().isoformat()
        conv_id, run_id = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="food_profile",
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "create",
                    "payload": {
                        "name": "即食西兰花沙拉",
                        "type": "readyMade",
                        "category": "轻食",
                        "suitable_meal_types": ["dinner"],
                    },
                },
                temp_ref_key="food_broc",
            )
            mp_receipt = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "date": today,
                                "mealType": "dinner",
                                "foodId": "$ref:food_broc",
                                "title": "即食西兰花沙拉",
                            },
                        }
                    ],
                },
                depends_on_refs=["food_broc"],
            )
            self.assertEqual(mp_receipt["dryRunStatus"], "valid", mp_receipt)
            shop_receipt = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="shopping_list",
                payload={
                    "draftType": "shopping_list",
                    "schemaVersion": "shopping_list_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "title": "西兰花",
                                "quantity": 1,
                                "unit": "颗",
                            },
                        }
                    ],
                },
            )
            self.assertEqual(shop_receipt["dryRunStatus"], "valid", shop_receipt)
            cs, app, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
            )
            db.commit()
            app_id = app.id
            cs_ver = int(cs.version)
            base_values = copy.deepcopy(app.initial_values)

        # Verify staging populated deterministic operationId on deferred meal_plan child.
        mp_entry_base = next(
            item for item in base_values["changeset"]["items"] if item["draftType"] == "meal_plan"
        )
        self.assertEqual(mp_entry_base["payload"]["operations"][0]["operationId"], "op-1")

        # Tampered pure-create child injecting delete/targetId MUST fail closed with 409.
        tampered_values = copy.deepcopy(base_values)
        tampered_shop = next(
            item for item in tampered_values["changeset"]["items"] if item["draftType"] == "shopping_list"
        )
        tampered_shop["payload"]["operations"].append(
            {"action": "delete", "targetId": "shop-tamper", "payload": {}}
        )
        tampered_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{app_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_ver,
                "values": tampered_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(tampered_resp.status_code, 409, tampered_resp.text)
        self.assertEqual(
            tampered_resp.json()["detail"]["conflicts"][0]["code"],
            "approval_value_invalid",
        )

        # Adding a new pure-create shopping item (without operationId, matching frontend editor)
        # alongside the deferred `$ref:` meal_plan child MUST commit atomically.
        edited_values = copy.deepcopy(base_values)
        edited_shop = next(
            item for item in edited_values["changeset"]["items"] if item["draftType"] == "shopping_list"
        )
        edited_shop["payload"]["operations"].append(
            {
                "action": "create",
                "payload": {
                    "title": "大蒜",
                    "ingredientId": None,
                    "foodId": None,
                    "quantity": 1,
                    "unit": "头",
                    "quantityMode": "track_quantity",
                    "reason": "前端新增",
                },
            }
        )
        ok_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{app_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_ver,
                "values": edited_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(ok_resp.status_code, 200, ok_resp.text)
        self.assertEqual(ok_resp.json()["changeset"]["status"], "committed")
        with self.SessionLocal() as db:
            food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.name == "即食西兰花沙拉"))
            self.assertIsNotNone(food)
            assert food is not None
            plan = db.scalar(
                select(FoodPlanItem).where(
                    FoodPlanItem.family_id == self.family.id,
                    FoodPlanItem.food_id == food.id,
                )
            )
            self.assertIsNotNone(plan)
            shop_titles = set(
                db.scalars(
                    select(ShoppingListItem.title).where(ShoppingListItem.family_id == self.family.id)
                ).all()
            )
            self.assertTrue({"西兰花", "大蒜"} <= shop_titles)

    def test_pr5b_ingredient_profile_operations_dag_single_and_multi_refs(self) -> None:
        """PR 5b regression:
        1) Single-element ingredient_profile operations[] omitting operationId receives deterministic
           op-1 and supports unindexed `$ref:<key>` in downstream recipe_operation.v1.
        2) Multi-element ingredient_profile operations[] supports indexed `$ref:<key>.0` / `.1`
           and rejects unindexed `$ref:<key>` ambiguity.
        """
        import copy

        conv_id, run_id = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            ing_receipt = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="ingredient_profile",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "name": "日式柚子醋",
                                "category": "调味",
                                "default_unit": "ml",
                                "default_storage": "冷藏",
                                "default_expiry_mode": "none",
                            },
                        }
                    ],
                },
                temp_ref_key="ing_ponzu",
            )
            self.assertEqual(ing_receipt["dryRunStatus"], "valid", ing_receipt)
            rec_receipt = StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="recipe",
                payload={
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "柚子醋拌菠菜",
                        "servings": 2,
                        "prep_minutes": 10,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {
                                "ingredient_id": "$ref:ing_ponzu",
                                "ingredient_name": "日式柚子醋",
                                "quantity": 15,
                                "unit": "ml",
                                "note": "",
                            }
                        ],
                        "steps": _sample_recipe_steps(),
                        "tips": "",
                        "scene_tags": ["快手"],
                    },
                },
                depends_on_refs=["ing_ponzu"],
            )
            self.assertEqual(rec_receipt["dryRunStatus"], "valid", rec_receipt)
            cs, app, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
            )
            db.commit()
            app_id = app.id
            cs_ver = int(cs.version)
            init_vals = copy.deepcopy(app.initial_values)

        ing_entry = next(i for i in init_vals["changeset"]["items"] if i["draftType"] == "ingredient_profile")
        self.assertTrue(str(ing_entry["payload"]["operations"][0].get("operationId") or "").startswith("ai_op_item-"))
        resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{app_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_ver,
                "values": init_vals,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        with self.SessionLocal() as db:
            ponzu = db.scalar(select(Ingredient).where(Ingredient.family_id == self.family.id, Ingredient.name == "日式柚子醋"))
            recipe = db.scalar(select(Recipe).where(Recipe.family_id == self.family.id, Recipe.title == "柚子醋拌菠菜"))
            self.assertIsNotNone(ponzu)
            self.assertIsNotNone(recipe)
            assert ponzu is not None and recipe is not None
            self.assertEqual([ri.ingredient_id for ri in recipe.ingredient_items], [ponzu.id])

        # Multi-element ingredient_profile operations[] -> indexed $ref:ing_pair.0 & .1 commit cleanly
        conv2, run2 = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv2,
                run_id=run2,
                message_id=None,
                draft_type="ingredient_profile",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "name": "木鱼花",
                                "category": "干货",
                                "default_unit": "g",
                                "default_storage": "常温",
                                "default_expiry_mode": "none",
                            },
                        },
                        {
                            "action": "create",
                            "payload": {
                                "name": "味淋",
                                "category": "调味",
                                "default_unit": "ml",
                                "default_storage": "常温",
                                "default_expiry_mode": "none",
                            },
                        },
                    ],
                },
                temp_ref_key="ing_pair",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv2,
                run_id=run2,
                message_id=None,
                draft_type="recipe",
                payload={
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "木鱼花高汤",
                        "servings": 2,
                        "prep_minutes": 15,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {"ingredient_id": "$ref:ing_pair.0", "ingredient_name": "木鱼花", "quantity": 10, "unit": "g", "note": ""},
                            {"ingredient_id": "$ref:ing_pair.1", "ingredient_name": "味淋", "quantity": 20, "unit": "ml", "note": ""},
                        ],
                        "steps": _sample_recipe_steps(),
                        "tips": "",
                        "scene_tags": ["汤羹"],
                    },
                },
                depends_on_refs=["ing_pair"],
            )
            cs2, app2, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv2,
                run_id=run2,
            )
            db.commit()
            app2_id = app2.id
            cs2_ver = int(cs2.version)
            init2 = copy.deepcopy(app2.initial_values)

        resp2 = self.client.post(
            f"/api/ai/conversations/{conv2}/approvals/{app2_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs2_ver,
                "values": init2,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(resp2.status_code, 200, resp2.text)
        with self.SessionLocal() as db:
            bonito = db.scalar(select(Ingredient).where(Ingredient.family_id == self.family.id, Ingredient.name == "木鱼花"))
            mirin = db.scalar(select(Ingredient).where(Ingredient.family_id == self.family.id, Ingredient.name == "味淋"))
            dashi = db.scalar(select(Recipe).where(Recipe.family_id == self.family.id, Recipe.title == "木鱼花高汤"))
            self.assertIsNotNone(bonito)
            self.assertIsNotNone(mirin)
            self.assertIsNotNone(dashi)
            assert bonito is not None and mirin is not None and dashi is not None
            self.assertEqual({ri.ingredient_id for ri in dashi.ingredient_items}, {bonito.id, mirin.id})

    def test_dag_food_profile_intake_meal_plan_meal_log_deduct_stock_atomic_commit_and_rollback(self) -> None:
        import copy

        today_str = date.today().isoformat()
        conv_id, run_id = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            # Stage intentionally out of stock order: meal_log BEFORE inventory_intake,
            # verifying Kahn's implicit `inventory_intake -> meal_log(deductStock=True)` edge.
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="food_profile",
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "create",
                    "payload": {
                        "name": "空刻意面",
                        "type": "readyMade",
                        "category": "主食",
                        "suitable_meal_types": ["lunch", "dinner"],
                        "default_unit": "份",
                        "default_storage": "冷藏",
                    },
                },
                temp_ref_key="food_kongke",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "date": today_str,
                                "mealType": "dinner",
                                "title": "空刻意面",
                                "foodId": "$ref:food_kongke",
                                "reason": "今晚安排空刻意面",
                            },
                        }
                    ],
                },
                temp_ref_key="plan_kongke",
                depends_on_refs=["food_kongke"],
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="meal_log",
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "create",
                    "payload": {
                        "date": today_str,
                        "mealType": "dinner",
                        "planItemId": "$ref:plan_kongke",
                        "foods": [
                            {
                                "foodId": "$ref:food_kongke",
                                "servings": 2,
                                "deductStock": True,
                                "stockQuantity": "2",
                                "stockUnit": "份",
                            }
                        ],
                        "notes": "今晚吃了两份空刻意面",
                    },
                },
                depends_on_refs=["food_kongke", "plan_kongke"],
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="inventory_intake",
                payload={
                    "draftType": "inventory_intake",
                    "schemaVersion": "inventory_intake.v1",
                    "sourceType": "manual_text",
                    "intakeDate": today_str,
                    "intakeDateSource": "family_today",
                    "items": [
                        {
                            "sourceKind": "direct",
                            "action": "stock_only",
                            "targetKind": "food",
                            "targetId": "$ref:food_kongke",
                            "enteredQuantity": "5",
                            "enteredUnit": "份",
                            "storageLocation": "冷藏",
                            "inventoryStatus": "fresh",
                        }
                    ],
                    "ignoredItems": [],
                },
                depends_on_refs=["food_kongke"],
            )
            cs, app_req, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
            )
            db.commit()
            self.assertEqual(cs.bundle_kind, BUNDLE_KIND_GENERIC_REF_DAG)
            app_id = app_req.id
            cs_ver = int(cs.version)
            initial_values = copy.deepcopy(app_req.initial_values)

        # 1) Failure in final meal_log (deducting 9 > 5 stocked) rolls back ALL 4 drafts atomically!
        bad_values = copy.deepcopy(initial_values)
        for item in bad_values["changeset"]["items"]:
            if item["draftType"] == "meal_log":
                item["payload"]["payload"]["foods"][0]["stockQuantity"] = "9"
        fail_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{app_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_ver,
                "values": bad_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(fail_resp.status_code, 409, fail_resp.text)
        with self.SessionLocal() as db:
            self.assertIsNone(
                db.scalar(select(Food).where(Food.family_id == self.family.id, Food.name == "空刻意面"))
            )
            self.assertEqual(
                list(db.scalars(select(MealLog).where(MealLog.family_id == self.family.id))),
                [],
            )
            refreshed_app = db.get(AIApprovalRequest, app_id)
            assert refreshed_app is not None
            self.assertEqual(refreshed_app.status, "pending")

        # 2) Valid approval commits all 4 items atomically: Food + 5 stocked - 2 deducted = 3 left + cooked plan + MealLog
        ok_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{app_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_ver,
                "values": initial_values,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(ok_resp.status_code, 200, ok_resp.text)
        ok_body = ok_resp.json()
        self.assertEqual(ok_body["operation_result"]["revert_availability"], "unsupported")
        self.assertIn("meal_log", ok_body["cache_scopes"])
        self.assertIn("meal_plan", ok_body["cache_scopes"])
        self.assertIn("inventory", ok_body["cache_scopes"])
        with self.SessionLocal() as db:
            food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.name == "空刻意面"))
            assert food is not None
            batches = list(
                db.scalars(
                    select(InventoryItem).where(
                        InventoryItem.family_id == self.family.id,
                        InventoryItem.food_id == food.id,
                    )
                )
            )
            self.assertEqual(len(batches), 1)
            self.assertEqual(batches[0].quantity, Decimal("5.00"))
            self.assertEqual(batches[0].consumed_quantity, Decimal("2.00"))
            plans = list(
                db.scalars(
                    select(FoodPlanItem).where(
                        FoodPlanItem.family_id == self.family.id,
                        FoodPlanItem.food_id == food.id,
                    )
                )
            )
            self.assertEqual(len(plans), 1)
            meals = list(db.scalars(select(MealLog).where(MealLog.family_id == self.family.id)))
            self.assertEqual(len(meals), 1)
            self.assertEqual(plans[0].status, "cooked")
            self.assertEqual(plans[0].meal_log_id, meals[0].id)
            entries = list(db.scalars(select(MealLogFood).where(MealLogFood.meal_log_id == meals[0].id)))
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].food_id, food.id)
            self.assertEqual(entries[0].servings, Decimal("2.00"))

    def test_dag_meal_plan_to_meal_log_atomic_commit_and_reverse_one_hour_revert(self) -> None:
        import copy

        target_day = (date.today() + timedelta(days=3)).isoformat()
        conv_id, run_id = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "date": target_day,
                                "mealType": "dinner",
                                "title": "番茄小炒",
                                "foodId": "food-tomato",
                                "reason": "安排并记录晚餐",
                            },
                        }
                    ],
                },
                temp_ref_key="plan_dinner",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="meal_log",
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "create",
                    "payload": {
                        "date": target_day,
                        "mealType": "dinner",
                        "planItemId": "$ref:plan_dinner",
                        "foods": [{"foodId": "food-tomato", "servings": 1}],
                        "notes": "安排并记已吃",
                    },
                },
                depends_on_refs=["plan_dinner"],
            )
            cs, app_req, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
            )
            db.commit()
            cs_id = cs.id
            app_id = app_req.id
            cs_ver = int(cs.version)
            init_vals = copy.deepcopy(app_req.initial_values)

        commit_resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{app_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_ver,
                "values": init_vals,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(commit_resp.status_code, 200, commit_resp.text)
        commit_body = commit_resp.json()
        self.assertEqual(commit_body["operation_result"]["revert_availability"], "available")

        with self.SessionLocal() as db:
            plans = list(
                db.scalars(
                    select(FoodPlanItem).where(
                        FoodPlanItem.family_id == self.family.id,
                        FoodPlanItem.plan_date == date.fromisoformat(target_day),
                    )
                )
            )
            meals = list(
                db.scalars(
                    select(MealLog).where(
                        MealLog.family_id == self.family.id,
                        MealLog.date == date.fromisoformat(target_day),
                    )
                )
            )
            self.assertEqual(len(plans), 1)
            self.assertEqual(len(meals), 1)
            self.assertEqual(plans[0].status, "cooked")
            self.assertEqual(plans[0].meal_log_id, meals[0].id)
            plan_id = plans[0].id
            meal_id = meals[0].id

        # 1-hour reverse-order atomic revert deletes BOTH MealLog and FoodPlanItem!
        revert_resp = self.client.post(
            f"/api/ai/changesets/{cs_id}/revert",
            json={"client_request_id": "revert-plan-to-log-1"},
        )
        self.assertEqual(revert_resp.status_code, 200, revert_resp.text)
        revert_body = revert_resp.json()
        self.assertEqual(revert_body["status"], "reverted")
        self.assertIn("meal_log", revert_body["cache_scopes"])
        self.assertIn("meal_plan", revert_body["cache_scopes"])
        with self.SessionLocal() as db:
            self.assertIsNone(db.get(MealLog, meal_id))
            self.assertIsNone(db.get(FoodPlanItem, plan_id))

        # External modification to the chained FoodPlanItem blocks revert fail-closed!
        target_day2 = (date.today() + timedelta(days=4)).isoformat()
        conv2, run2 = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv2,
                run_id=run2,
                message_id=None,
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "date": target_day2,
                                "mealType": "lunch",
                                "title": "番茄小炒",
                                "foodId": "food-tomato",
                            },
                        }
                    ],
                },
                temp_ref_key="plan_lunch",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv2,
                run_id=run2,
                message_id=None,
                draft_type="meal_log",
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "create",
                    "payload": {
                        "date": target_day2,
                        "mealType": "lunch",
                        "planItemId": "$ref:plan_lunch",
                        "foods": [{"foodId": "food-tomato", "servings": 1}],
                    },
                },
                depends_on_refs=["plan_lunch"],
            )
            cs2, app2, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv2,
                run_id=run2,
            )
            db.commit()
            cs2_id = cs2.id
            app2_id = app2.id
            cs2_ver = int(cs2.version)
            init2 = copy.deepcopy(app2.initial_values)

        commit2 = self.client.post(
            f"/api/ai/conversations/{conv2}/approvals/{app2_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs2_ver,
                "values": init2,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(commit2.status_code, 200, commit2.text)
        with self.SessionLocal() as db:
            tampered_plan = db.scalar(
                select(FoodPlanItem).where(
                    FoodPlanItem.family_id == self.family.id,
                    FoodPlanItem.plan_date == date.fromisoformat(target_day2),
                )
            )
            assert tampered_plan is not None
            tampered_plan.note = "用户之后改了计划备注"
            db.commit()
            tampered_plan_id = tampered_plan.id
            tampered_meal_id = tampered_plan.meal_log_id
            assert tampered_meal_id is not None

        blocked_resp = self.client.post(
            f"/api/ai/changesets/{cs2_id}/revert",
            json={"client_request_id": "revert-plan-to-log-tampered"},
        )
        self.assertEqual(blocked_resp.status_code, 409, blocked_resp.text)
        with self.SessionLocal() as db:
            self.assertIsNotNone(db.get(FoodPlanItem, tampered_plan_id))
            self.assertIsNotNone(db.get(MealLog, tampered_meal_id))

    def test_dag_meal_plan_multi_op_indexed_ref_and_non_create_meal_log_rejection(self) -> None:
        import copy

        target_day = (date.today() + timedelta(days=5)).isoformat()
        conv_id, run_id = self._create_conversation_and_run()
        with self.SessionLocal() as db:
            with self.assertRaisesRegex(ValueError, "action=create"):
                StagingChangesetService.stage_draft_item(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id=conv_id,
                    run_id=run_id,
                    message_id=None,
                    draft_type="meal_log",
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "rate_food",
                        "targetId": "meal-fake",
                        "payload": {"foodEntryRatings": [{"id": "entry-1", "rating": 5}]},
                    },
                )

            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="meal_plan",
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "date": target_day,
                                "mealType": "lunch",
                                "title": "番茄小炒",
                                "foodId": "food-tomato",
                            },
                        },
                        {
                            "action": "create",
                            "payload": {
                                "date": target_day,
                                "mealType": "dinner",
                                "title": "番茄小炒",
                                "foodId": "food-tomato",
                            },
                        },
                    ],
                },
                temp_ref_key="plans_pair",
            )
            StagingChangesetService.stage_draft_item(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
                message_id=None,
                draft_type="meal_log",
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "create",
                    "payload": {
                        "date": target_day,
                        "mealType": "dinner",
                        "planItemId": "$ref:plans_pair.1",
                        "foods": [{"foodId": "food-tomato", "servings": 1}],
                    },
                },
                depends_on_refs=["plans_pair"],
            )
            cs, app_req, _ = StagingChangesetService.submit_changeset_for_approval(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conv_id,
                run_id=run_id,
            )
            db.commit()
            app_id = app_req.id
            cs_ver = int(cs.version)
            init_vals = copy.deepcopy(app_req.initial_values)

        resp = self.client.post(
            f"/api/ai/conversations/{conv_id}/approvals/{app_id}/decision",
            json={
                "decision": "approved",
                "draft_version": 1,
                "changeset_version": cs_ver,
                "values": init_vals,
            },
            headers=CHANGESET_HEADERS,
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        with self.SessionLocal() as db:
            plans = list(
                db.scalars(
                    select(FoodPlanItem).where(
                        FoodPlanItem.family_id == self.family.id,
                        FoodPlanItem.plan_date == date.fromisoformat(target_day),
                    )
                )
            )
            by_meal = {p.meal_type: p for p in plans}
            self.assertEqual(by_meal[MealType.LUNCH].status, "planned")
            self.assertIsNone(by_meal[MealType.LUNCH].meal_log_id)
            self.assertEqual(by_meal[MealType.DINNER].status, "cooked")
            self.assertIsNotNone(by_meal[MealType.DINNER].meal_log_id)
