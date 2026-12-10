from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.ai.runtime.tooling import (
    build_model_tool_parameters,
    chat_tool_definition_to_model_tool,
    is_strict_tool_schema_compatible,
    responses_tool_definition_to_model_tool,
)
from app.ai.skills import build_workspace_skill_registry
from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.services.ai_contracts.draft_validation import (
    normalize_food_profile_draft_for_tools,
    normalize_ingredient_profile_draft,
    normalize_inventory_operation_draft,
    normalize_meal_log_draft,
    normalize_meal_plan_draft,
    normalize_recipe_cook_draft,
    normalize_recipe_draft_for_tools,
    normalize_shopping_list_draft,
)
from app.ai.workflows.orchestrator.context_assembler import visible_tools
from app.ai.workflows.orchestrator.draft_capture import prepare_tool_payload
from app.ai.workflows.orchestrator.profiles import MAIN_WORKSPACE_PROFILE
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.core.enums import (
    Difficulty,
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryStatus,
    InventoryTargetType,
    MealType,
    MediaSource,
)
from app.models.domain import (
    Food,
    Ingredient,
    InventoryItem,
    MealLog,
    MealLogFood,
    MediaAsset,
    Recipe,
    RecipeIngredient,
    ShoppingListItem,
)
from app.schemas.recipes import RecipeIngredientIn
from app.services.ai_contracts.drafts import (
    MAX_STRICT_SCHEMA_DEPTH,
    schema_object_nesting_depth,
    try_compile_strict_json_schema,
)
from app.services.ai_contracts.drafts.recipes import RecipeStepDraftModel
from app.services.ai_operations.family_memories import normalize_family_memory_draft
from app.services.ai_operations.inventory_intake import normalize_inventory_intake_draft
from app.services.ai_operations.registry_types import DraftNormalizeContext

from ._support import AIAgentInfraTestCase

_DRAFTS_DIR = Path(__file__).resolve().parents[2] / "app" / "services" / "ai_contracts" / "drafts"

_EXPECTED_NON_STRICT_TOOLS = frozenset(
    {
        "changeset.update_item",
        "human.request_input",
        "meal_plan.recommend_today",
        "inventory.create_intake_draft",
        "meal_plan.create_draft",
        "shopping.create_draft",
        "food_profile.create_draft",
        "ingredient_profile.create_draft",
        "meal_log.create_draft",
        "recipe.create_draft",
    }
)

_SERVER_ONLY_FIELDS_FORBIDDEN_IN_DRAFT_INPUT = frozenset(
    {
        "before",
        "impact",
        "previewItems",
        "shortages",
        "inventoryBoundaries",
        "batchOptions",
        "sourceMeals",
        "alreadyPending",
        "stockDefaultUnit",
        "stockConversionRatio",
        "stockCurrentQuantity",
        "stockAfterQuantity",
        "expectedIngredientRowVersion",
        "expectedFoodRowVersion",
        "expectedStateRowVersion",
        "expectedShoppingItemRowVersion",
        "expectedInventoryItemRowVersion",
        "stateId",
        "plannedQuantity",
        "plannedUnit",
        "actualQuantity",
        "actualUnit",
    }
)


def _walk_schema_keys(node: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            found.update(props.keys())
            for val in props.values():
                found.update(_walk_schema_keys(val))
        if isinstance(node.get("items"), dict):
            found.update(_walk_schema_keys(node["items"]))
        for comb in ("anyOf", "allOf", "oneOf"):
            if isinstance(node.get(comb), list):
                for branch in node[comb]:
                    found.update(_walk_schema_keys(branch))
    elif isinstance(node, list):
        for item in node:
            found.update(_walk_schema_keys(item))
    return found


def _has_schema_ref_or_defs_key(node: Any) -> bool:
    if isinstance(node, dict):
        if "$defs" in node or "$ref" in node or "definitions" in node:
            return True
        return any(_has_schema_ref_or_defs_key(val) for val in node.values())
    if isinstance(node, list):
        return any(_has_schema_ref_or_defs_key(item) for item in node)
    return False


def _contains_blackbox_payload(node: Any, path: str = "") -> list[str]:
    hits: list[str] = []
    if not isinstance(node, dict):
        return hits
    props = node.get("properties")
    if isinstance(props, dict):
        for key, val in props.items():
            sub = f"{path}.{key}" if path else key
            if key == "payload" and isinstance(val, dict):
                if "properties" not in val and "anyOf" not in val and "allOf" not in val:
                    hits.append(sub)
            hits.extend(_contains_blackbox_payload(val, sub))
    if isinstance(node.get("items"), dict):
        hits.extend(_contains_blackbox_payload(node["items"], f"{path}[]"))
    return hits


class PR3SchemaClarityTestCase(AIAgentInfraTestCase):
    def _executor(self, db) -> ToolExecutor:
        return ToolExecutor(
            build_workspace_tool_registry(),
            ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-pr3",
                run_id="run-pr3",
                generation_contracts=("recipe_cook_operation.v2",),
            ),
        )

    def test_ast_boundary_drafts_module_never_imports_app_ai(self) -> None:
        py_files = sorted(_DRAFTS_DIR.glob("*.py"))
        self.assertTrue(py_files)
        for path in py_files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name == "app.ai" or alias.name.startswith("app.ai."),
                            f"{path.name} illegally imports {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(
                        mod == "app.ai" or mod.startswith("app.ai."),
                        f"{path.name} illegally imports from {mod}",
                    )

    def test_draft_input_schemas_strip_server_fields_and_preserve_typed_payloads(self) -> None:
        registry = build_workspace_tool_registry()
        draft_tools = [tool for tool in registry.list() if tool.side_effect == "draft"]
        self.assertEqual(len(draft_tools), 10)

        for tool in draft_tools:
            with self.subTest(tool=tool.name):
                self.assertFalse(
                    _has_schema_ref_or_defs_key(tool.input_schema),
                    f"{tool.name} leaked $defs/$ref keys in JSON Schema",
                )
                draft_schema = tool.input_schema["properties"]["draft"]
                self.assertEqual(
                    _contains_blackbox_payload(draft_schema),
                    [],
                    f"{tool.name} still collapses payload into an opaque object",
                )
                # draftType & schemaVersion are optional with clean enums (no None).
                required = set(draft_schema.get("required") or [])
                self.assertNotIn("draftType", required)
                self.assertNotIn("schemaVersion", required)
                self.assertNotIn(None, draft_schema["properties"]["draftType"]["enum"])
                self.assertNotIn(None, draft_schema["properties"]["schemaVersion"]["enum"])

                keys = _walk_schema_keys(draft_schema)
                leaked = keys & _SERVER_ONLY_FIELDS_FORBIDDEN_IN_DRAFT_INPUT
                self.assertEqual(leaked, set(), f"{tool.name} leaked server-only fields: {leaked}")
                self.assertNotIn(
                    "summary",
                    draft_schema.get("properties") or {},
                    f"{tool.name} leaked top-level server-only summary",
                )

        # Verify critical real input fields were NOT stripped.
        intake_keys = _walk_schema_keys(registry.get("inventory.create_intake_draft").input_schema)
        self.assertIn("sourceReference", intake_keys)
        source_ref_schema = registry.get("inventory.create_intake_draft").input_schema["properties"]["draft"][
            "properties"
        ]["sourceReference"]
        self.assertIs(source_ref_schema["additionalProperties"], False)
        self.assertIn("mediaId", source_ref_schema["properties"])

        cook_keys = _walk_schema_keys(registry.get("recipe.create_cook_draft").input_schema)
        self.assertIn("expectedRowVersion", cook_keys)
        self.assertIn("expectedPlanItemRowVersion", cook_keys)

    def test_opt_in_strict_mode_matrix_and_depth_guard(self) -> None:
        registry = build_workspace_tool_registry()
        tools = sorted(registry.list(), key=lambda d: d.name)
        self.assertEqual(len(tools), 37)

        non_strict_names = {tool.name for tool in tools if not tool.allow_strict_mode}
        self.assertEqual(non_strict_names, _EXPECTED_NON_STRICT_TOOLS)

        strict_names = {tool.name for tool in tools if tool.allow_strict_mode}
        self.assertEqual(len(strict_names), 27)
        self.assertTrue(
            {
                "family_memory.create_draft",
                "recipe.create_cook_draft",
                "inventory.create_operation_draft",
            }.issubset(strict_names)
        )

        for tool in tools:
            chat_tool = chat_tool_definition_to_model_tool(tool, strict=True)
            resp_tool = responses_tool_definition_to_model_tool(tool, strict=True)
            if tool.allow_strict_mode:
                self.assertIs(chat_tool["function"].get("strict"), True, f"{tool.name} failed strict compile")
                self.assertIs(resp_tool["strict"], True, f"{tool.name} failed responses strict compile")
                params = chat_tool["function"]["parameters"]
                self.assertTrue(is_strict_tool_schema_compatible(params), tool.name)
                self.assertLessEqual(schema_object_nesting_depth(params), MAX_STRICT_SCHEMA_DEPTH, tool.name)
            else:
                self.assertNotIn("strict", chat_tool["function"], f"{tool.name} must opt out of strict mode")
                self.assertIs(resp_tool["strict"], False, f"{tool.name} must opt out in responses API")

        # Nesting depth > 5 must fail-closed in both compiler and compatibility check.
        deep_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {"leaf": {"type": "string"}}, "required": ["leaf"]}
        for _ in range(5):
            deep_schema = {"type": "object", "additionalProperties": False, "properties": {"nested": deep_schema}, "required": ["nested"]}
        self.assertEqual(schema_object_nesting_depth(deep_schema), 6)
        self.assertFalse(is_strict_tool_schema_compatible(deep_schema))
        self.assertIsNone(try_compile_strict_json_schema(deep_schema))

    def test_carrier_based_continuation_mounting_in_visible_tools(self) -> None:
        tool_registry = build_workspace_tool_registry()
        skill_registry = build_workspace_skill_registry()
        injection_manager = SkillInjectionManager(skill_registry)

        def _visible(active_keys: list[str]) -> dict[str, Any]:
            state = OrchestratorRunState(
                active_skill_keys=list(active_keys),
                profile_key=MAIN_WORKSPACE_PROFILE.key,
                response_style=MAIN_WORKSPACE_PROFILE.response_style,
                capability_policy=MAIN_WORKSPACE_PROFILE.capability_policy,
                base_budget_config=MAIN_WORKSPACE_PROFILE.budget_config,
                budget_config=MAIN_WORKSPACE_PROFILE.budget_config,
                injection_history=[],
                trace_round_index=0,
                message_id="msg-pr3",
                part_id="part-pr3",
                historical_tool_signatures=[],
            )
            return {
                d.name: d
                for d in visible_tools(
                    tool_registry.list(),
                    injection_manager=injection_manager,
                    state=state,
                )
            }

        # 1. Source carrier: food_profile active exposes continuation narrowed to food_to_meal_plan.v1.
        vis_food = _visible(["food_profile"])
        self.assertTrue(vis_food["food_profile.create_draft"].expose_continuation)
        self.assertEqual(
            vis_food["food_profile.create_draft"].continuation_state_schemas,
            ("food_to_meal_plan.v1",),
        )
        _, food_params = build_model_tool_parameters(vis_food["food_profile.create_draft"])
        self.assertEqual(
            food_params["properties"]["continuation"]["properties"]["stateSchema"]["enum"],
            ["food_to_meal_plan.v1"],
        )

        # 2. Target carrier: recipe_draft alone does NOT expose continuation on recipe.create_draft.
        vis_recipe_only = _visible(["recipe_draft"])
        self.assertFalse(vis_recipe_only["recipe.create_draft"].expose_continuation)
        _, recipe_params = build_model_tool_parameters(vis_recipe_only["recipe.create_draft"])
        self.assertNotIn("continuation", recipe_params["properties"])

        # 3. Target carrier: recipe_draft + ingredient_profile active mounts recipe_missing_ingredient.v1 on ingredient_profile.create_draft.
        vis_recipe_ing = _visible(["recipe_draft", "ingredient_profile"])
        self.assertTrue(vis_recipe_ing["ingredient_profile.create_draft"].expose_continuation)
        self.assertEqual(
            vis_recipe_ing["ingredient_profile.create_draft"].continuation_state_schemas,
            ("recipe_missing_ingredient.v1",),
        )
        self.assertFalse(vis_recipe_ing["recipe.create_draft"].expose_continuation)

        # 4. Strict draft tools without handoffs never mount continuation.
        vis_strict_drafts = _visible(["family_memory", "recipe_cook", "inventory_analysis"])
        for name in ("family_memory.create_draft", "recipe.create_cook_draft", "inventory.create_operation_draft"):
            self.assertFalse(vis_strict_drafts[name].expose_continuation, name)
            self.assertIs(
                chat_tool_definition_to_model_tool(vis_strict_drafts[name], strict=True)["function"].get("strict"),
                True,
                name,
            )

    def test_five_domain_hard_conflict_fixes(self) -> None:
        # 1. RecipeIngredientIn unit=None -> "" and RecipeStepDraftModel defaults.
        ing_in = RecipeIngredientIn(ingredient_name="盐", quantity=1, unit=None)
        self.assertEqual(ing_in.unit, "")
        step = RecipeStepDraftModel(text="热锅倒油爆香蒜末")
        self.assertEqual(step.title, "")
        self.assertEqual(step.icon, "pan")
        self.assertEqual(step.key_points, [])

        with self.SessionLocal() as db:
            egg = self._add_egg_ingredient(db)
            food = Food(
                id="food-pr3-milk",
                family_id=self.family.id,
                name="盒装鲜奶",
                type=FoodType.READY_MADE,
                category="饮品",
                default_unit="盒",
                default_storage="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(food)
            recipe = Recipe(
                id="recipe-pr3-egg",
                family_id=self.family.id,
                title="煎蛋",
                servings=1,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(recipe)
            db.flush()
            db.add(
                RecipeIngredient(
                    id="ri-pr3-egg",
                    recipe_id=recipe.id,
                    ingredient_id=egg.id,
                    ingredient_name=egg.name,
                    quantity=Decimal("2"),
                    unit="个",
                    note="",
                )
            )
            inv_batch = InventoryItem(
                id="inv-pr3-egg-batch",
                family_id=self.family.id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=egg.id,
                quantity=Decimal("6"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                unit="个",
                purchase_date=date.today(),
                status=InventoryStatus.FRESH,
                storage_location="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(inv_batch)
            db.flush()

            executor = self._executor(db)

            # 2. recipe.create_draft: operation itemCount + delete does NOT inject media_ids.
            del_out = executor.call(
                "recipe.create_draft",
                {
                    "draft": {
                        "action": "delete",
                        "targetId": recipe.id,
                        "expectedRowVersion": int(recipe.row_version),
                        "payload": {"reason": "清理旧菜谱"},
                    }
                },
            )
            self.assertEqual(del_out["itemCount"], 1)
            self.assertNotIn("media_ids", del_out["draft"])

            # food_profile set_favorite does NOT inject top-level media_ids.
            fav_out = executor.call(
                "food_profile.create_draft",
                {
                    "draft": {
                        "action": "set_favorite",
                        "targetId": food.id,
                        "payload": {"favorite": True},
                    }
                },
            )
            self.assertNotIn("media_ids", fav_out["draft"])

            # 3. inventory_intake aliases: intakeDateSource & packageConversion sourceQuantity/targetQuantity + omitted items.
            intake_norm = normalize_inventory_intake_draft(
                DraftNormalizeContext(
                    db=db,
                    draft_type="inventory_intake",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-pr3",
                    payload={
                        "sourceType": "manual_text",
                        "intakeDate": date.today().isoformat(),
                        "intakeDateSource": "user",
                        "items": [
                            {
                                "lineId": "line-egg-1",
                                "sourceLineId": "src-egg-1",
                                "sourceText": "买了一盒12个装鸡蛋",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "exact_ingredient",
                                "targetId": egg.id,
                                "enteredQuantity": 1,
                                "enteredUnit": "盒",
                                "packageConversion": {
                                    "sourceQuantity": 1,
                                    "sourceUnit": "盒",
                                    "targetQuantity": 12,
                                    "targetUnit": "个",
                                    "evidence": "1盒12个装",
                                },
                            }
                        ],
                    },
                )
            )
            self.assertEqual(intake_norm["intakeDateSource"], "user_explicit")
            self.assertEqual(float(intake_norm["items"][0]["actualQuantity"]), 12.0)
            self.assertEqual(intake_norm["items"][0]["actualUnit"], "个")

            # Ignored-only drafts without any executable item are rejected at proposal time so AI
            # never emits an un-approvable card; family_business_date alias normalizes to family_today.
            with self.assertRaisesRegex(ValueError, "至少需要一项可执行"):
                normalize_inventory_intake_draft(
                    DraftNormalizeContext(
                        db=db,
                        draft_type="inventory_intake",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        conversation_id="conv-pr3",
                        payload={
                            "sourceType": "receipt_text",
                            "intakeDate": date.today().isoformat(),
                            "intakeDateSource": "family_business_date",
                            "ignoredItems": [
                                {
                                    "sourceLineId": "src-bag-1",
                                    "sourceText": "垃圾袋 1卷",
                                    "displayName": "垃圾袋",
                                    "reasonCode": "non_inventory_item",
                                    "reason": "非食品不入库",
                                }
                            ],
                        },
                    )
                )
            with_alias = normalize_inventory_intake_draft(
                DraftNormalizeContext(
                    db=db,
                    draft_type="inventory_intake",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-pr3",
                    payload={
                        "sourceType": "receipt_text",
                        "intakeDate": date.today().isoformat(),
                        "intakeDateSource": "family_business_date",
                        "items": [
                            {
                                "lineId": "line-milk-1",
                                "sourceLineId": "src-milk-1",
                                "sourceText": "盒装鲜奶 1盒",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "food",
                                "targetId": food.id,
                                "enteredQuantity": 1,
                                "enteredUnit": "盒",
                            }
                        ],
                        "ignoredItems": [
                            {
                                "sourceLineId": "src-bag-1",
                                "sourceText": "垃圾袋 1卷",
                                "displayName": "垃圾袋",
                                "reasonCode": "non_inventory_item",
                                "reason": "非食品不入库",
                            }
                        ],
                    },
                )
            )
            self.assertEqual(with_alias["intakeDateSource"], "family_today")
            self.assertEqual(with_alias["items"][0]["storageLocation"], "冷藏")
            self.assertEqual(len(with_alias["ignoredItems"]), 1)

            # 4. meal_log minimal foods=[{foodId}] & numeric stockQuantity + meal_plan optional title.
            ml_norm = normalize_meal_log_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "create",
                    "payload": {
                        "date": date.today().isoformat(),
                        "mealType": "breakfast",
                        "foods": [{"foodId": food.id, "stockQuantity": 1.0}],
                    },
                },
            )
            self.assertEqual(ml_norm["payload"]["foods"][0]["name"], "盒装鲜奶")
            self.assertEqual(ml_norm["payload"]["foods"][0]["servings"], 1.0)

            mp_norm = normalize_meal_plan_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-opt-title-1",
                            "action": "create",
                            "payload": {"date": date.today().isoformat(), "mealType": "breakfast", "foodId": food.id},
                        }
                    ],
                },
            )
            self.assertEqual(mp_norm["operations"][0]["payload"]["title"], "盒装鲜奶")

            # 5. inventory_operation ingredient disposeAll=True parity + family_memory delete with empty/null content.
            op_norm = normalize_inventory_operation_draft(
                db,
                family_id=self.family.id,
                payload={
                    "operations": [
                        {
                            "action": "dispose",
                            "targetType": "ingredient",
                            "ingredientId": egg.id,
                            "inventoryItemId": inv_batch.id,
                            "disposeAll": True,
                            "reason": "过期清理",
                        }
                    ]
                },
            )
            self.assertEqual(op_norm["operations"][0]["quantity"], 6.0)

            # 6. ingredient_profile camelCase presence_resolution normalization + unified operations min_length=1.
            ing_schema = build_workspace_tool_registry().get("ingredient_profile.create_draft").input_schema[
                "properties"
            ]["draft"]
            self.assertEqual(ing_schema["properties"]["operations"]["minItems"], 1)
            self.assertNotIn(
                "operation_id",
                ing_schema["properties"]["operations"]["items"]["properties"],
            )
            trans_norm = normalize_ingredient_profile_draft(
                db,
                family_id=self.family.id,
                payload={
                    "operations": [
                        {
                            "operationId": "op-pr3-trans",
                            "action": "transition_tracking_mode",
                            "targetId": egg.id,
                            "expectedRowVersion": int(egg.row_version),
                            "payload": {
                                "target_mode": "not_track_quantity",
                                "presence_resolution": {
                                    "availabilityLevel": "sufficient",
                                    "inventoryStatus": "fresh",
                                    "storageLocation": "冷藏",
                                    "notes": "切换为有货无货",
                                },
                            },
                        }
                    ]
                },
            )
            self.assertEqual(
                trans_norm["operations"][0]["payload"]["presence_resolution"]["availability_level"],
                "sufficient",
            )
            self.assertEqual(
                trans_norm["operations"][0]["payload"]["presence_resolution"]["inventory_status"],
                "fresh",
            )

            # 7. recipe_cook omits schemaVersion in proposal phase.
            cook_norm = normalize_recipe_cook_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "recipeId": recipe.id,
                    "servings": 1,
                    "date": date.today().isoformat(),
                    "mealType": "breakfast",
                },
            )
            self.assertEqual(cook_norm["schemaVersion"], "recipe_cook_operation.v2")

    def test_early_envelope_inference_and_create_auto_fold(self) -> None:
        registry = build_workspace_tool_registry()

        # prepare_tool_payload fills draftType & schemaVersion before ToolExecutor validation.
        # PR 5a: meal_plan is single-track meal_plan_operation.v1 regardless of shape.
        mp_def = registry.get("meal_plan.create_draft")
        prepared_create = prepare_tool_payload(
            payload={
                "draft": {
                    "operations": [
                        {"action": "create", "payload": {"date": "2026-12-06", "mealType": "dinner", "foodId": "f1"}}
                    ]
                }
            },
            execution_definition=mp_def,
        )
        self.assertEqual(prepared_create.payload["draft"]["draftType"], "meal_plan")
        self.assertEqual(prepared_create.payload["draft"]["schemaVersion"], "meal_plan_operation.v1")

        prepared_ops = prepare_tool_payload(
            payload={"draft": {"operations": [{"action": "delete", "targetId": "p1", "expectedRowVersion": 1}]}},
            execution_definition=mp_def,
        )
        self.assertEqual(prepared_ops.payload["draft"]["schemaVersion"], "meal_plan_operation.v1")

        # draft_type_from_tool_output falls back to tool_draft_types.
        inj = SkillInjectionManager(build_workspace_skill_registry())
        self.assertEqual(
            inj.draft_type_from_tool_output(
                "inventory.create_intake_draft",
                {"items": []},
                ["inventory_analysis"],
                tool_draft_types=("inventory_intake",),
            ),
            "inventory_intake",
        )

        # PR 5b: single-track food_profile_operation.v1 strictly rejects top-level business fields.
        with self.SessionLocal() as db:
            normalized_create = normalize_food_profile_draft_for_tools(
                db,
                family_id=self.family.id,
                payload={
                    "action": "create",
                    "payload": {
                        "name": "无糖酸奶",
                        "type": "readyMade",
                        "category": "乳品",
                    },
                },
            )
            self.assertEqual(normalized_create["action"], "create")
            self.assertEqual(normalized_create["schemaVersion"], "food_profile_operation.v1")
            self.assertEqual(normalized_create["payload"]["name"], "无糖酸奶")

            with self.assertRaisesRegex(ValueError, "必须放在 payload 内"):
                normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "action": "create",
                        "name": "无糖酸奶",
                        "type": "readyMade",
                        "category": "乳品",
                        "payload": {},
                    },
                )

            with self.assertRaisesRegex(ValueError, "必须放在 payload 内"):
                normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "action": "create",
                        "name": "顶层名",
                        "payload": {"name": "载荷名", "type": "readyMade", "category": "乳品"},
                    },
                )

    def test_strict_null_safety_preserves_shopping_bindings_and_media_ids(self) -> None:
        with self.SessionLocal() as db:
            egg = self._add_egg_ingredient(db)
            salt = Ingredient(
                id="ing-pr3-salt",
                family_id=self.family.id,
                name="食盐",
                category="调味品",
                default_unit="袋",
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                unit_conversions=[],
                default_storage="常温",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            shop = ShoppingListItem(
                id="shop-pr3-strict-null",
                family_id=self.family.id,
                ingredient_id=salt.id,
                title="食盐",
                quantity=Decimal("1"),
                unit="份",
                quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                display_label="快见底了",
                reason="调料快没了",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            food = Food(
                id="food-pr3-media",
                family_id=self.family.id,
                name="燕麦奶",
                type=FoodType.READY_MADE,
                category="饮品",
                default_unit="盒",
                default_storage="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            media = MediaAsset(
                id="media-pr3-existing",
                family_id=self.family.id,
                name="oat-milk.jpg",
                url="/media/test/pr3-existing.jpg",
                file_path="test/pr3-existing.jpg",
                source=MediaSource.UPLOAD,
                size_bytes=1234,
                entity_type="food",
                entity_id=food.id,
            )
            db.add_all([salt, shop, food, media])
            db.flush()

            # Proposal phase: omitting ingredientId/foodId preserves binding, while None on
            # quantityMode/displayLabel preserves existing non-nullable attributes.
            preserved = normalize_shopping_list_draft(
                db,
                family_id=self.family.id,
                conversation_id="conv-pr3",
                phase="proposal",
                payload={
                    "operations": [
                        {
                            "action": "update",
                            "targetId": shop.id,
                            "expectedRowVersion": int(shop.row_version),
                            "payload": {
                                "title": "低钠食盐",
                                "quantityMode": None,
                                "displayLabel": None,
                            },
                        }
                    ]
                },
            )
            op_payload = preserved["operations"][0]["payload"]
            self.assertEqual(op_payload["ingredient_id"], salt.id)
            self.assertEqual(op_payload["quantity_mode"], "not_track_quantity")
            self.assertEqual(op_payload["display_label"], "快见底了")

            # Explicit null/"" on ingredientId/foodId honors M1-02B unbind, and "" resets displayLabel.
            cleared = normalize_shopping_list_draft(
                db,
                family_id=self.family.id,
                conversation_id="conv-pr3",
                phase="proposal",
                payload={
                    "operations": [
                        {
                            "action": "update",
                            "targetId": shop.id,
                            "expectedRowVersion": int(shop.row_version),
                            "payload": {
                                "title": "海盐",
                                "quantity": 1,
                                "unit": "袋",
                                "ingredientId": None,
                                "foodId": None,
                                "displayLabel": "",
                            },
                        }
                    ]
                },
            )
            self.assertIsNone(cleared["operations"][0]["payload"]["ingredient_id"])
            self.assertEqual(cleared["operations"][0]["payload"]["display_label"], "需要补充")

            # media_ids=None on food_profile update preserves existing bound media; explicit [] clears it.
            keep_media = normalize_food_profile_draft_for_tools(
                db,
                family_id=self.family.id,
                payload={
                    "action": "update",
                    "targetId": food.id,
                    "expectedRowVersion": int(food.row_version),
                    "payload": {
                        "name": "燕麦奶（低糖）",
                        "type": "readyMade",
                        "category": "饮品",
                        "media_ids": None,
                    },
                },
            )
            self.assertEqual(keep_media["payload"]["media_ids"], [media.id])

            drop_media = normalize_food_profile_draft_for_tools(
                db,
                family_id=self.family.id,
                payload={
                    "action": "update",
                    "targetId": food.id,
                    "expectedRowVersion": int(food.row_version),
                    "payload": {
                        "name": "燕麦奶（低糖）",
                        "type": "readyMade",
                        "category": "饮品",
                        "media_ids": [],
                    },
                },
            )
            self.assertEqual(drop_media["payload"]["media_ids"], [])

    def test_human_request_input_validation_and_family_memory_delete_empty_content(self) -> None:
        with self.SessionLocal() as db:
            executor = self._executor(db)

            # choice / choice_or_text with empty options fails with TOOL_INPUT_VALIDATION_FAILED.
            for mode in ("choice", "choice_or_text"):
                with self.assertRaises(ToolExecutionError) as ctx:
                    executor.call(
                        "human.request_input",
                        {"question": "请选择要保留的项", "inputMode": mode, "options": []},
                    )
                self.assertEqual(ctx.exception.code, error_codes.TOOL_INPUT_VALIDATION_FAILED)

            # text mode without options succeeds, and 350-char question is accepted.
            long_q = "请补充说明：" + "需要确认您打算安排哪几天的晚餐以及是否沿用上次的忌口设置" * 11
            self.assertGreater(len(long_q), 300)
            self.assertLessEqual(len(long_q), 500)
            out = executor.call(
                "human.request_input",
                {
                    "question": long_q,
                    "inputMode": "text",
                    "resumeHint": {"state": {"draftType": "inventory_intake"}},
                },
            )
            self.assertEqual(out["inputMode"], "text")
            self.assertEqual(out["resumeHint"]["state"]["draftType"], "inventory_intake")

            # family_memory delete accepts empty/null content at schema level.
            fm_schema = build_workspace_tool_registry().get("family_memory.create_draft").input_schema["properties"][
                "draft"
            ]
            self.assertNotIn("minLength", fm_schema["properties"]["content"])
            from app.models.domain import FamilyMemory

            mem = FamilyMemory(
                id="fmem-pr3-del",
                family_id=self.family.id,
                scope="family",
                category="appliance",
                normalized_key="air-fryer",
                content="家里有空气炸锅",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(mem)
            db.flush()
            fm_norm = normalize_family_memory_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-pr3",
                payload={"action": "delete", "targetId": mem.id, "content": ""},
                phase="proposal",
            )
            self.assertEqual(fm_norm["action"], "delete")
            self.assertEqual(fm_norm["targetId"], mem.id)

    def test_r1_cook_draft_servings_default_and_meal_log_rate_food_no_media_injection(self) -> None:
        with self.SessionLocal() as db:
            egg = self._add_egg_ingredient(db)
            food = Food(
                id="food-pr3-r1-dumpling",
                family_id=self.family.id,
                name="速冻水饺",
                type=FoodType.READY_MADE,
                category="主食",
                default_unit="袋",
                default_storage="冷冻",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            recipe = Recipe(
                id="recipe-pr3-r1-egg",
                family_id=self.family.id,
                title="水煮蛋",
                servings=3,
                prep_minutes=10,
                difficulty=Difficulty.EASY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([food, recipe])
            db.flush()
            db.add(
                RecipeIngredient(
                    id="ri-pr3-r1-egg",
                    recipe_id=recipe.id,
                    ingredient_id=egg.id,
                    ingredient_name=egg.name,
                    quantity=Decimal("2"),
                    unit="个",
                    note="",
                )
            )
            meal_log = MealLog(
                id="ml-pr3-r1-rate",
                family_id=self.family.id,
                date=date.today(),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id],
                notes="",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(meal_log)
            db.flush()
            entry = MealLogFood(
                id="mlf-pr3-r1-1",
                meal_log_id=meal_log.id,
                food_id=food.id,
                servings=1.0,
                note="",
            )
            db.add(entry)
            db.add(
                InventoryItem(
                    id="inv-pr3-r1-dumpling",
                    family_id=self.family.id,
                    target_type=InventoryTargetType.FOOD.value,
                    food_id=food.id,
                    quantity=Decimal("5"),
                    consumed_quantity=Decimal("0"),
                    disposed_quantity=Decimal("0"),
                    unit="袋",
                    purchase_date=date.today(),
                    status=InventoryStatus.FROZEN,
                    storage_location="冷冻",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
            )
            db.flush()

            executor = self._executor(db)

            # 1. recipe.create_cook_draft omitting servings AND explicit servings=None both default to recipe.servings.
            for raw_draft in (
                {"recipeId": recipe.id},
                {"recipeId": recipe.id, "servings": None, "date": None, "mealType": None},
            ):
                cook_out = executor.call("recipe.create_cook_draft", {"draft": raw_draft})
                self.assertEqual(cook_out["draft"]["servings"], 3.0)

            # 2. meal_log.create_draft rate_food and update_composition do NOT inject top-level mediaIds.
            rate_out = executor.call(
                "meal_log.create_draft",
                {
                    "draft": {
                        "action": "rate_food",
                        "targetId": meal_log.id,
                        "expectedRowVersion": int(meal_log.row_version),
                        "payload": {"foodEntryRatings": [{"id": entry.id, "rating": 4.5}]},
                    }
                },
            )
            self.assertNotIn("mediaIds", rate_out["draft"])
            self.assertEqual(
                set(rate_out["draft"].keys()),
                {"draftType", "schemaVersion", "action", "targetId", "expectedRowVersion", "before", "payload"},
            )

            comp_out = executor.call(
                "meal_log.create_draft",
                {
                    "draft": {
                        "action": "update_composition",
                        "targetId": meal_log.id,
                        "expectedRowVersion": int(meal_log.row_version),
                        "payload": {
                            "foods": [{"foodId": food.id}],
                            "inventoryAdjustment": "none",
                        },
                    }
                },
            )
            self.assertNotIn("mediaIds", comp_out["draft"])
            self.assertEqual(comp_out["draft"]["payload"]["foods"][0]["servings"], 1.0)

            # 3. meal_log create with deductStock=True and omitted stockUnit defaults to food.default_unit.
            deduct_out = executor.call(
                "meal_log.create_draft",
                {
                    "draft": {
                        "action": "create",
                        "payload": {
                            "date": date.today().isoformat(),
                            "mealType": "dinner",
                            "foods": [{"foodId": food.id, "deductStock": True, "stockQuantity": 1}],
                        },
                    }
                },
            )
            self.assertEqual(deduct_out["draft"]["payload"]["foods"][0]["stockUnit"], "袋")

    def test_r1_nullable_optional_fields_deferred_refs_and_rational_intake_conversion(self) -> None:
        from app.services.ai_contracts.drafts import validate_draft_input_envelope
        from app.services.ai_operations.staging_changeset import run_draft_dry_run

        # 1. Deferred $ref: validation uses Input Draft Models (accepts omitted title, packageConversion sourceQuantity/targetQuantity).
        mp_deferred = {
            "draftType": "meal_plan",
            "schemaVersion": "meal_plan_operation.v1",
            "operations": [
                {
                    "operationId": "op-deferred-1",
                    "action": "create",
                    "payload": {"date": "2026-12-08", "mealType": "dinner", "foodId": "$ref:food_1"},
                }
            ],
        }
        validate_draft_input_envelope("meal_plan", mp_deferred)

        intake_deferred = {
            "draftType": "inventory_intake",
            "schemaVersion": "inventory_intake.v1",
            "sourceType": "manual_text",
            "intakeDate": "2026-12-08",
            "intakeDateSource": "user_explicit",
            "items": [
                {
                    "lineId": "line-1",
                    "sourceLineId": "src-1",
                    "sourceText": "买3盒鸡蛋",
                    "sourceKind": "direct",
                    "action": "stock_only",
                    "targetKind": "exact_ingredient",
                    "targetId": "$ref:ing_1",
                    "enteredQuantity": 3,
                    "enteredUnit": "盒",
                    "packageConversion": {
                        "sourceQuantity": 3,
                        "sourceUnit": "盒",
                        "targetQuantity": 10,
                        "targetUnit": "个",
                        "evidence": "3盒共10个",
                    },
                }
            ],
        }
        validate_draft_input_envelope("inventory_intake", intake_deferred)

        with self.SessionLocal() as db:
            egg = self._add_egg_ingredient(db)

            # run_draft_dry_run with allow_deferred_refs=True succeeds on lean Input models with $ref:.
            dry_mp = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-pr3-r1",
                draft_type="meal_plan",
                payload=mp_deferred,
                allow_deferred_refs=True,
                deferred_producers={"food_1": "food_profile"},
            )
            self.assertEqual(dry_mp.status, "valid", dry_mp.diagnostics)

            dry_intake = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-pr3-r1",
                draft_type="inventory_intake",
                payload=intake_deferred,
                allow_deferred_refs=True,
                deferred_producers={"ing_1": "ingredient_profile"},
            )
            self.assertEqual(dry_intake.status, "valid", dry_intake.diagnostics)

            # 2. Nullable optional fields in recipe, food_profile, ingredient_profile (single + batch + update).
            recipe_norm = normalize_recipe_draft_for_tools(
                db,
                family_id=self.family.id,
                payload={
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "极简炒蛋",
                        "servings": 2,
                        "prep_minutes": 10,
                        "difficulty": "easy",
                        "ingredient_items": [{"ingredient_id": egg.id, "ingredient_name": "鸡蛋", "quantity": 2, "unit": "个"}],
                        "steps": [{"text": "打散鸡蛋"}, {"text": "热油下锅"}, {"text": "翻炒出锅"}],
                        "tips": None,
                        "scene_tags": None,
                        "media_ids": None,
                    },
                },
            )
            self.assertEqual(recipe_norm["payload"]["tips"], "")
            self.assertEqual(recipe_norm["payload"]["scene_tags"], [])

            food_norm = normalize_food_profile_draft_for_tools(
                db,
                family_id=self.family.id,
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "create",
                    "payload": {
                        "name": "无糖豆浆",
                        "type": "readyMade",
                        "category": "饮品",
                        "flavor_tags": None,
                        "scene_tags": None,
                        "suitable_meal_types": None,
                        "source_name": None,
                        "purchase_source": None,
                        "scene": None,
                        "notes": None,
                        "routine_note": None,
                        "favorite": None,
                        "media_ids": None,
                    },
                },
            )
            self.assertEqual(food_norm["payload"]["flavor_tags"], [])
            self.assertFalse(food_norm["payload"]["favorite"])

            ing_norm = normalize_ingredient_profile_draft(
                db,
                family_id=self.family.id,
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-pepper-create",
                            "action": "create",
                            "payload": {
                                "name": "白胡椒粉",
                                "category": "调味品",
                                "default_unit": "瓶",
                                "default_storage": "常温",
                                "quantity_tracking_mode": None,
                                "unit_conversions": None,
                                "default_expiry_mode": None,
                                "notes": None,
                                "media_ids": None,
                            },
                        }
                    ],
                },
            )
            self.assertEqual(ing_norm["operations"][0]["payload"]["quantity_tracking_mode"], "track_quantity")
            self.assertEqual(ing_norm["operations"][0]["payload"]["unit_conversions"], [])

            ing_upd = normalize_ingredient_profile_draft(
                db,
                family_id=self.family.id,
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-egg-update",
                            "action": "update",
                            "targetId": egg.id,
                            "expectedRowVersion": int(egg.row_version),
                            "payload": {
                                "name": "土鸡蛋",
                                "category": "蛋奶",
                                "default_unit": "个",
                                "default_storage": "冷藏",
                                "quantity_tracking_mode": None,
                                "unit_conversions": None,
                                "notes": None,
                                "media_ids": None,
                            },
                        }
                    ],
                },
            )
            self.assertEqual(ing_upd["operations"][0]["payload"]["name"], "土鸡蛋")

            # 3. inventory_intake rational conversion (3 * 10 / 3 == exact "10") across BOTH proposal & approval, plus NaN/Infinity rejection.
            proposal_intake = normalize_inventory_intake_draft(
                DraftNormalizeContext(
                    db=db,
                    draft_type="inventory_intake",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-pr3-r1",
                    phase="proposal",
                    payload={
                        "sourceType": "manual_text",
                        "intakeDate": date.today().isoformat(),
                        "intakeDateSource": "user_explicit",
                        "items": [
                            {
                                "lineId": "line-rat-1",
                                "sourceLineId": "src-rat-1",
                                "sourceText": "3盒共10个鸡蛋",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "targetKind": "exact_ingredient",
                                "targetId": egg.id,
                                "enteredQuantity": 3,
                                "enteredUnit": "盒",
                                "storageLocation": "冷藏",
                                "packageConversion": {
                                    "sourceQuantity": 3,
                                    "sourceUnit": "盒",
                                    "targetQuantity": 10,
                                    "targetUnit": "个",
                                    "evidence": "3盒共10个",
                                },
                            }
                        ],
                    },
                )
            )
            self.assertEqual(proposal_intake["items"][0]["actualQuantity"], "10")
            approval_intake = normalize_inventory_intake_draft(
                DraftNormalizeContext(
                    db=db,
                    draft_type="inventory_intake",
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-pr3-r1",
                    phase="approval",
                    payload=proposal_intake,
                )
            )
            self.assertEqual(approval_intake["items"][0]["actualQuantity"], "10")

            for bad_qty in ("NaN", "Infinity", "-Infinity"):
                with self.assertRaisesRegex(ValueError, "格式不正确"):
                    normalize_inventory_intake_draft(
                        DraftNormalizeContext(
                            db=db,
                            draft_type="inventory_intake",
                            family_id=self.family.id,
                            user_id=self.user.id,
                            conversation_id="conv-pr3-r1",
                            payload={
                                "sourceType": "manual_text",
                                "intakeDate": date.today().isoformat(),
                                "intakeDateSource": "user_explicit",
                                "items": [
                                    {
                                        "lineId": "line-nan-1",
                                        "sourceLineId": "src-nan-1",
                                        "sourceText": "bad qty",
                                        "sourceKind": "direct",
                                        "action": "stock_only",
                                        "targetKind": "exact_ingredient",
                                        "targetId": egg.id,
                                        "enteredQuantity": bad_qty,
                                        "enteredUnit": "个",
                                    }
                                ],
                            },
                        )
                    )

    def test_r1_gateway_enforces_expose_continuation_and_carrier_at_runtime(self) -> None:
        from app.ai.skills.base import SkillContext
        from app.ai.workflows.orchestrator.tools import OrchestratorToolGateway

        tool_registry = build_workspace_tool_registry()
        skill_registry = build_workspace_skill_registry()
        injection_manager = SkillInjectionManager(skill_registry)

        with self.SessionLocal() as db:
            egg = self._add_egg_ingredient(db)
            state = OrchestratorRunState(
                active_skill_keys=["recipe_draft"],
                profile_key=MAIN_WORKSPACE_PROFILE.key,
                response_style=MAIN_WORKSPACE_PROFILE.response_style,
                capability_policy=MAIN_WORKSPACE_PROFILE.capability_policy,
                base_budget_config=MAIN_WORKSPACE_PROFILE.budget_config,
                budget_config=MAIN_WORKSPACE_PROFILE.budget_config,
                injection_history=[],
                trace_round_index=0,
                message_id="msg-carrier-rt",
                part_id="part-carrier-rt",
                historical_tool_signatures=[],
            )
            ctx = SkillContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-carrier-rt",
                run_id="run-carrier-rt",
                conversation=[],
                current_message="帮我创建一道番茄炒蛋菜谱",
                tool_executor=self._executor(db),
            )
            gateway = OrchestratorToolGateway(
                context=ctx,
                state=state,
                injection_manager=injection_manager,
            )
            gateway.refresh_tools()

            # recipe.create_draft has expose_continuation=False; attaching recipe_draft's target-carrier
            # missing_ingredient continuation MUST be rejected at runtime with TOOL_INPUT_VALIDATION_FAILED.
            with self.assertRaises(ToolExecutionError) as exc_ctx:
                gateway.call_tool(
                    "recipe.create_draft",
                    {
                        "draft": {
                            "title": "煎蛋",
                            "servings": 1,
                            "prep_minutes": 10,
                            "difficulty": "easy",
                            "ingredient_items": [{"ingredient_id": egg.id, "ingredient_name": "鸡蛋", "quantity": 2, "unit": "个"}],
                            "steps": [{"text": "打蛋"}, {"text": "热油"}, {"text": "煎熟"}],
                        },
                        "continuation": {
                            "workflowId": "wf-bad-carrier",
                            "stepKey": "step-1",
                            "reasonCode": "missing_ingredient",
                            "nextSkillKey": "ingredient_profile",
                            "resumeSkillKey": "recipe_draft",
                            "requiredDraftType": "ingredient_profile",
                            "stateSchema": "recipe_missing_ingredient.v1",
                            "state": {
                                "missingIngredientNames": ["番茄"],
                                "recipeTitle": "番茄炒蛋",
                            },
                        },
                    },
                )
            self.assertEqual(exc_ctx.exception.code, error_codes.TOOL_INPUT_VALIDATION_FAILED)
            self.assertGreaterEqual(
                (state.quality_summary.get("runMetrics") or {}).get("continuationRejectedCount", 0),
                1,
            )

    def test_round2_audit_fixes_intake_ratio_edit_deferred_conversion_and_food_nulls(self) -> None:
        from app.services.ai_operations.inventory_intake import normalize_inventory_intake_draft
        from app.services.ai_operations.registry_types import DraftNormalizeContext
        from app.services.ai_operations.staging_changeset import run_draft_dry_run

        with self.SessionLocal() as db:
            egg = self._add_egg_ingredient(db)
            milk = Food(
                id="food-milk-r2",
                family_id=self.family.id,
                name="盒装牛奶",
                type=FoodType.PACKAGED.value,
                category="饮品",
                default_unit="盒",
                default_storage="冷藏",
                unit_conversions=[{"unit": "箱", "to_base": 6}],
            )
            db.add(milk)
            db.commit()

            # 1) inventory_intake: user editing packageConversion.ratio in approval overrides stale rational pair
            intake_proposal = normalize_inventory_intake_draft(
                DraftNormalizeContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-r2-intake",
                    draft_type="inventory_intake",
                    payload={
                        "sourceType": "manual_text",
                        "intakeDate": "2026-12-05",
                        "intakeDateSource": "family_today",
                        "items": [
                            {
                                "lineId": "line-1",
                                "sourceLineId": "src-1",
                                "sourceText": "3袋鸡蛋（3袋共10个）",
                                "sourceKind": "direct",
                                "action": "stock_only",
                                "title": "鸡蛋",
                                "targetKind": "exact_ingredient",
                                "targetId": egg.id,
                                "enteredQuantity": 3,
                                "enteredUnit": "袋",
                                "storageLocation": "冷藏",
                                "packageConversion": {
                                    "sourceQuantity": 3,
                                    "sourceUnit": "袋",
                                    "targetQuantity": 10,
                                    "targetUnit": "个",
                                    "evidence": "3袋共10个",
                                },
                            }
                        ],
                    },
                    phase="proposal",
                )
            )
            item0 = intake_proposal["items"][0]
            self.assertEqual(item0["actualQuantity"], "10")
            self.assertEqual(item0["packageConversion"]["sourceQuantity"], "3")
            self.assertEqual(item0["packageConversion"]["targetQuantity"], "10")

            # Untouched approval replay preserves exact rational result ("10")
            untouched_approval = normalize_inventory_intake_draft(
                DraftNormalizeContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-r2-intake",
                    draft_type="inventory_intake",
                    payload=intake_proposal,
                    phase="approval",
                )
            )
            self.assertEqual(untouched_approval["items"][0]["actualQuantity"], "10")

            # User edits ratio to "4" while frontend spreads ...current (keeping stale sourceQuantity/targetQuantity)
            edited_payload = {
                **intake_proposal,
                "items": [
                    {
                        **item0,
                        "packageConversion": {
                            **item0["packageConversion"],
                            "ratio": "4",
                        },
                    }
                ],
            }
            edited_approval = normalize_inventory_intake_draft(
                DraftNormalizeContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-r2-intake",
                    draft_type="inventory_intake",
                    payload=edited_payload,
                    phase="approval",
                )
            )
            edited_item = edited_approval["items"][0]
            self.assertEqual(edited_item["actualQuantity"], "12")
            self.assertEqual(edited_item["packageConversion"]["ratio"], "4")
            self.assertNotIn("sourceQuantity", edited_item["packageConversion"])
            self.assertNotIn("targetQuantity", edited_item["packageConversion"])

            # 2) Deferred $ref: inventory_intake with sourceQuantity/sourceUnit/targetQuantity & omitted envelope
            deferred_intake_input = {
                "sourceType": "manual_text",
                "intakeDate": "2026-12-05",
                "intakeDateSource": "family_today",
                "items": [
                    {
                        "lineId": "line-1",
                        "sourceLineId": "src-1",
                        "sourceText": "3袋鸡蛋",
                        "sourceKind": "direct",
                        "action": "stock_only",
                        "title": "新鸡蛋",
                        "targetKind": "exact_ingredient",
                        "targetId": "$ref:new_ing",
                        "enteredQuantity": 3,
                        "enteredUnit": "袋",
                        "storageLocation": "冷藏",
                        "packageConversion": {
                            "sourceQuantity": 3,
                            "sourceUnit": "袋",
                            "targetQuantity": 10,
                            "targetUnit": "个",
                            "evidence": "3袋共10个",
                        },
                    }
                ],
            }
            staged_dry_run = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-r2-deferred",
                draft_type="inventory_intake",
                payload=deferred_intake_input,
                allow_deferred_refs=True,
                deferred_producers={"new_ing": "ingredient_profile"},
            )
            self.assertEqual(staged_dry_run.status, "valid", staged_dry_run.diagnostics)
            norm_staged = staged_dry_run.normalized_payload
            self.assertEqual(norm_staged["draftType"], "inventory_intake")
            self.assertEqual(norm_staged["schemaVersion"], "inventory_intake.v1")
            staged_conv = norm_staged["items"][0]["packageConversion"]
            self.assertNotIn("sourceUnit", staged_conv)
            self.assertTrue(staged_conv["ratio"].startswith("3.333"))

            # Frontend approval submission materializes output SSOT fields (before / expectedIngredientRowVersion / summary)
            frontend_approval_payload = {
                **norm_staged,
                "summary": {},
                "items": [
                    {
                        **norm_staged["items"][0],
                        "before": {},
                        "expectedIngredientRowVersion": None,
                    }
                ],
            }
            approval_dry_run = run_draft_dry_run(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-r2-deferred",
                draft_type="inventory_intake",
                payload=frontend_approval_payload,
                phase="approval",
                allow_deferred_refs=True,
                deferred_producers={"new_ing": "ingredient_profile"},
            )
            self.assertEqual(approval_dry_run.status, "valid", approval_dry_run.diagnostics)

            # After $ref resolution, approval normalization succeeds cleanly with exact actualQuantity="10"
            resolved_payload = {
                **approval_dry_run.normalized_payload,
                "items": [
                    {
                        **approval_dry_run.normalized_payload["items"][0],
                        "targetId": egg.id,
                    }
                ],
            }
            resolved_approval = normalize_inventory_intake_draft(
                DraftNormalizeContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-r2-deferred",
                    draft_type="inventory_intake",
                    payload=resolved_payload,
                    phase="approval",
                )
            )
            self.assertEqual(resolved_approval["items"][0]["actualQuantity"], "10")

            # 3) food_profile update passing null for default_unit/default_storage/unit_conversions preserves existing values
            executor = self._executor(db)
            food_update_res = executor.call(
                "food_profile.create_draft",
                {
                    "draft": {
                        "action": "update",
                        "targetId": milk.id,
                        "expectedRowVersion": int(milk.row_version),
                        "payload": {
                            "name": "鲜盒装牛奶",
                            "type": FoodType.PACKAGED.value,
                            "category": "饮品",
                            "default_unit": None,
                            "default_storage": None,
                            "unit_conversions": None,
                        },
                    }
                },
            )
            food_patch = food_update_res["draft"]["payload"]
            self.assertEqual(food_patch["name"], "鲜盒装牛奶")
            self.assertNotIn("default_unit", food_patch)
            self.assertNotIn("default_storage", food_patch)
            self.assertNotIn("unit_conversions", food_patch)
