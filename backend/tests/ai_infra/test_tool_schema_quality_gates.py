"""Permanent CI contract quality gates for Culina AI tools, schemas, and skills (PR 4).

Automatically executed in `npm run backend:test:ai`, `npm run backend:quality`, and
GitHub Actions `Backend AI` to prevent silent regression across:
  Gate 1: Tool, property, and enum Chinese description clarity.
  Gate 2: Explicit opt-in Strict Mode matrix, <= 5 nesting depth, and null-safety.
  Gate 3: Draft Input Schema purity (zero $defs/$ref, zero blackbox payload, zero
          server-only leak, zero snake/camel sibling dupes) + AST layer boundary.
  Gate 4: Skill catalog, runtime allowlists, zero deprecated refs, and 11-handoff
          carrier/continuation zero-drift.
  Gate 5: End-to-end envelope inference and consolidated tool contract smoke.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.services.ai_contracts.errors import ToolExecutionError
from app.ai.observability import error_codes
from app.services.ai_contracts.errors import ApprovalRequired
from app.ai.runtime.tool_loop import _IMAGE_PRESERVING_PREREAD_TOOLS
from app.ai.tools.argument_repair import repair_tool_arguments
from app.ai.runtime.tooling import (
    build_model_tool_parameters,
    chat_tool_definition_to_model_tool,
    is_strict_tool_schema_compatible,
    responses_tool_definition_to_model_tool,
)
from app.ai.skills import SkillContext, build_workspace_skill_registry
from app.ai.skills.state_schemas import CONTINUATION_STATE_ADAPTERS
from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.ai.tools.validation import validate_json_value
from app.ai.workflows.orchestrator.context_assembler import visible_tools
from app.ai.workflows.orchestrator.draft_capture import prepare_tool_payload
from app.ai.workflows.orchestrator.profiles import (
    COOKING_ASSISTANT_PROFILE,
    MAIN_WORKSPACE_PROFILE,
)
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.ai.workflows.orchestrator.tools import OrchestratorToolGateway
from app.core.enums import (
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryStatus,
    InventoryTargetType,
    MediaSource,
)
from app.models.domain import (
    Food,
    Ingredient,
    InventoryItem,
    MediaAsset,
    ShoppingListItem,
)
from app.services.ai_auto_execution import intent_evidence
from app.services.ai_contracts.drafts import (
    DRAFT_CONTRACT_REGISTRY,
    MAX_STRICT_SCHEMA_DEPTH,
    schema_object_nesting_depth,
    strip_strict_mode_nulls,
    try_compile_strict_json_schema,
)
from app.services.ai_operations.changeset_dag import ELIGIBLE_REF_PRODUCER_DRAFT_TYPES
from app.services.ai_operations.inventory_intake import normalize_inventory_intake_draft
from app.services.ai_operations.registry_types import DraftNormalizeContext

from ._support import AIAgentInfraTestCase
from .test_layer_boundaries import _python_files, collect_forbidden_imports

_BACKEND_APP_DIR = Path(__file__).resolve().parents[2] / "app"
_DRAFTS_DIR = _BACKEND_APP_DIR / "services" / "ai_contracts" / "drafts"
_SKILLS_CATALOG_DIR = _BACKEND_APP_DIR / "ai" / "skills" / "catalog"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_EXPECTED_TOTAL_TOOL_COUNT = 37
_EXPECTED_DRAFT_TOOL_COUNT = 10

# Only the 5 compact leaf keys inside INTENT_EVIDENCE_SCHEMA are exempt from per-property
# descriptions (to keep INTENT_EVIDENCE_SCHEMA under its 1,800-char serialized ceiling).
_INTENT_EVIDENCE_EXEMPT_LEAF_KEYS = frozenset(
    {"entityId", "fields", "referenceId", "rowVersion", "text"}
)

# Explicit reviewed allowlist for tools that opt OUT of OpenAI/Gemini Strict Mode.
# Any new tool must either be Strict-Mode-compatible (`allow_strict_mode=True`) or be
# explicitly reviewed and added here with justification.
_REVIEWED_NON_STRICT_TOOL_ALLOWLIST = frozenset(
    {
        "changeset.update_item",
        "human.request_input",
        "meal_plan.recommend_today",
        "food_profile.create_draft",
        "ingredient_profile.create_draft",
        "inventory.create_intake_draft",
        "meal_log.create_draft",
        "meal_plan.create_draft",
        "recipe.create_draft",
        "shopping.create_draft",
    }
)

# Server-computed / read-only fields that must NEVER appear at any depth in model-facing
# draft input schemas.
_FORBIDDEN_SERVER_ONLY_FIELDS_ANY_DEPTH = frozenset(
    {
        "before",
        "impact",
        "batchOptions",
        "previewItems",
        "shortages",
        "inventoryBoundaries",
        "stockDefaultUnit",
        "stockConversionRatio",
        "stockCurrentQuantity",
        "stockAfterQuantity",
    }
)

# Server-computed at draft root only (`recipe.steps[].summary` is a valid user-editable step field).
_FORBIDDEN_SERVER_ONLY_FIELDS_DRAFT_ROOT = frozenset({"summary"})

# Exact 14 retired tools + 4 retired built-in scripts + skill.run_script from PR #230
# that must NEVER reappear anywhere in backend/app/ai/skills/catalog/.
_DEPRECATED_TOOL_AND_SCRIPT_NAMES = frozenset(
    {
        "inventory.read_summary",
        "inventory.read_available_items",
        "inventory.read_expiring_items",
        "inventory.read_expired_items",
        "inventory.read_low_stock_items",
        "inventory.create_unit_conversion_operation_draft",
        "ingredient.resolve_candidates",
        "ingredient.batch_resolve",
        "food.batch_resolve",
        "purchasable.resolve_candidates",
        "shopping.read_by_id",
        "shopping.read_pending",
        "meal_plan.read_by_id",
        "meal_log.read_by_id",
        "script.lint_recipe_draft",
        "script.expand_meal_slots",
        "script.validate_meal_plan",
        "script.render_plan_preview",
        "skill.run_script",
    }
)


def _camel_to_snake(name: str) -> str:
    return re.sub(r"([A-Z])", lambda match: f"_{match.group(1).lower()}", name)


def _schema_has_object_type(node: dict[str, Any]) -> bool:
    schema_type = node.get("type")
    if schema_type == "object":
        return True
    if isinstance(schema_type, list) and "object" in schema_type:
        return True
    for combinator in ("anyOf", "oneOf", "allOf"):
        branches = node.get(combinator)
        if isinstance(branches, list) and any(
            isinstance(branch, dict) and _schema_has_object_type(branch) for branch in branches
        ):
            return True
    return False


def _schema_declares_properties(node: dict[str, Any]) -> bool:
    props = node.get("properties")
    if isinstance(props, dict) and len(props) > 0:
        return True
    for combinator in ("anyOf", "oneOf", "allOf"):
        branches = node.get(combinator)
        if isinstance(branches, list) and any(
            isinstance(branch, dict) and _schema_declares_properties(branch) for branch in branches
        ):
            return True
    return False


def _node_is_direct_object_type(node: dict[str, Any]) -> bool:
    schema_type = node.get("type")
    if schema_type == "object":
        return True
    if isinstance(schema_type, list) and "object" in schema_type:
        return True
    return False


def _has_blackbox_object_branch(node: dict[str, Any]) -> bool:
    """Return True if any union (`anyOf`/`oneOf`) object branch or direct object node lacks named properties."""
    for combinator in ("anyOf", "oneOf"):
        branches = node.get(combinator)
        if isinstance(branches, list):
            if any(isinstance(branch, dict) and _has_blackbox_object_branch(branch) for branch in branches):
                return True
    all_of = node.get("allOf")
    if isinstance(all_of, list) and all_of:
        dict_branches = [branch for branch in all_of if isinstance(branch, dict)]
        if any(_schema_has_object_type(branch) for branch in dict_branches):
            if not any(_schema_declares_properties(branch) for branch in dict_branches):
                return True
    if _node_is_direct_object_type(node):
        props = node.get("properties")
        if not (isinstance(props, dict) and len(props) > 0):
            return True
    return False


def _schema_is_closed_named_object(node: dict[str, Any]) -> bool:
    if _has_blackbox_object_branch(node):
        return False
    if _node_is_direct_object_type(node):
        return node.get("additionalProperties") is False
    for combinator in ("anyOf", "oneOf"):
        branches = node.get(combinator)
        if isinstance(branches, list):
            object_branches = [
                branch for branch in branches if isinstance(branch, dict) and _schema_has_object_type(branch)
            ]
            if object_branches:
                return all(_schema_is_closed_named_object(branch) for branch in object_branches)
    return False


def _collect_property_names(node: Any) -> set[str]:
    names: set[str] = set()
    if not isinstance(node, dict):
        return names
    props = node.get("properties")
    if isinstance(props, dict):
        for key, value in props.items():
            names.add(key)
            names.update(_collect_property_names(value))
    items = node.get("items")
    if isinstance(items, dict):
        names.update(_collect_property_names(items))
    for combinator in ("anyOf", "oneOf", "allOf"):
        branches = node.get(combinator)
        if isinstance(branches, list):
            for branch in branches:
                names.update(_collect_property_names(branch))
    return names


class ToolSchemaQualityGatesTestCase(AIAgentInfraTestCase):
    """Permanent automated CI gates for AI tools, draft schemas, and skills."""

    def _make_executor(self, db) -> ToolExecutor:
        return ToolExecutor(
            registry=build_workspace_tool_registry(),
            context=ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-pr4-gates",
                run_id="run-pr4-gates",
            ),
        )

    # ------------------------------------------------------------------
    # Gate 1: Tool, Property, and Enum Chinese Description Clarity
    # ------------------------------------------------------------------

    def test_gate1_tool_description_and_enum_clarity(self) -> None:
        registry = build_workspace_tool_registry()
        definitions = sorted(registry.list(), key=lambda d: d.name)

        self.assertEqual(
            len(definitions),
            _EXPECTED_TOTAL_TOOL_COUNT,
            f"Expected {_EXPECTED_TOTAL_TOOL_COUNT} registered tools; update gate if intentionally changed.",
        )
        draft_defs = [d for d in definitions if d.side_effect == "draft"]
        self.assertEqual(len(draft_defs), _EXPECTED_DRAFT_TOOL_COUNT)

        total_props = 0
        described_props = 0
        unexpected_missing_props: list[str] = []
        total_enums = 0
        described_enums = 0
        missing_enums: list[str] = []

        def walk_schema(node: Any, path: str, *, in_intent_evidence: bool) -> None:
            nonlocal total_props, described_props, total_enums, described_enums
            if not isinstance(node, dict):
                return
            props = node.get("properties")
            if isinstance(props, dict):
                for key, sub in props.items():
                    if not isinstance(sub, dict):
                        continue
                    sub_path = f"{path}.{key}"
                    child_in_intent = in_intent_evidence or key == "intentEvidence"
                    total_props += 1
                    has_desc = bool(str(sub.get("description") or "").strip())
                    if has_desc:
                        described_props += 1
                    elif not (child_in_intent and key in _INTENT_EVIDENCE_EXEMPT_LEAF_KEYS):
                        unexpected_missing_props.append(sub_path)

                    items_node = sub.get("items")
                    has_enum = "enum" in sub or (isinstance(items_node, dict) and "enum" in items_node)
                    if has_enum:
                        total_enums += 1
                        item_has_desc = isinstance(items_node, dict) and bool(
                            str(items_node.get("description") or "").strip()
                        )
                        if has_desc or item_has_desc:
                            described_enums += 1
                        else:
                            missing_enums.append(sub_path)

                    walk_schema(sub, sub_path, in_intent_evidence=child_in_intent)

            items = node.get("items")
            if isinstance(items, dict):
                walk_schema(items, f"{path}[]", in_intent_evidence=in_intent_evidence)
            for combinator in ("anyOf", "oneOf", "allOf"):
                branches = node.get(combinator)
                if isinstance(branches, list):
                    for idx, branch in enumerate(branches):
                        walk_schema(branch, f"{path}.{combinator}[{idx}]", in_intent_evidence=in_intent_evidence)

        for defn in definitions:
            raw_desc = str(defn.description or "").strip()
            min_len = 80 if defn.side_effect == "draft" else 8
            self.assertGreaterEqual(
                len(raw_desc),
                min_len,
                f"Tool {defn.name!r} description too short ({len(raw_desc)} < {min_len}): {raw_desc!r}",
            )
            self.assertRegex(
                raw_desc,
                _CJK_RE,
                f"Tool {defn.name!r} description must be clear Simplified Chinese: {raw_desc!r}",
            )
            _, parameters = build_model_tool_parameters(defn)
            walk_schema(parameters, defn.name, in_intent_evidence=False)

        self.assertGreater(total_props, 0)
        coverage = described_props / total_props
        # PR 5b removed ~40 redundant top-level duplicate properties from single-track draft
        # schemas, reducing total_props while the 24 exempt compact INTENT_EVIDENCE leaf keys
        # remain fixed; non-exempt coverage stays strictly 100% via unexpected_missing_props == [].
        self.assertGreaterEqual(
            coverage,
            0.94,
            f"Model-facing property description coverage dropped to {coverage:.2%} ({described_props}/{total_props})",
        )
        self.assertEqual(
            unexpected_missing_props,
            [],
            f"Undocumented model-facing properties outside INTENT_EVIDENCE allowlist: {unexpected_missing_props}",
        )
        self.assertGreater(total_enums, 0)
        self.assertEqual(
            described_enums,
            total_enums,
            f"All enum properties must carry descriptions; missing: {missing_enums}",
        )

    # ------------------------------------------------------------------
    # Gate 2: Strict Mode Opt-in Matrix, Depth <= 5, and Null-Safety
    # ------------------------------------------------------------------

    def test_gate2_strict_mode_opt_in_matrix_depth_and_null_safety(self) -> None:
        registry = build_workspace_tool_registry()
        definitions = sorted(registry.list(), key=lambda d: d.name)

        non_strict_names = frozenset(d.name for d in definitions if not d.allow_strict_mode)
        self.assertEqual(
            non_strict_names,
            _REVIEWED_NON_STRICT_TOOL_ALLOWLIST,
            "allow_strict_mode=False tool set drifted from reviewed allowlist.",
        )

        strict_defs = [d for d in definitions if d.allow_strict_mode]
        self.assertEqual(len(strict_defs), _EXPECTED_TOTAL_TOOL_COUNT - len(_REVIEWED_NON_STRICT_TOOL_ALLOWLIST))

        for defn in strict_defs:
            _, parameters = build_model_tool_parameters(defn)
            compiled = try_compile_strict_json_schema(parameters)
            self.assertIsNotNone(compiled, f"Strict-enabled tool {defn.name!r} failed strict compilation.")
            assert compiled is not None
            self.assertTrue(
                is_strict_tool_schema_compatible(compiled),
                f"Strict-enabled tool {defn.name!r} failed is_strict_tool_schema_compatible.",
            )
            depth = schema_object_nesting_depth(compiled)
            self.assertLessEqual(
                depth,
                MAX_STRICT_SCHEMA_DEPTH,
                f"Strict-enabled tool {defn.name!r} nesting depth {depth} > {MAX_STRICT_SCHEMA_DEPTH}.",
            )
            chat_tool = chat_tool_definition_to_model_tool(defn, strict=True)
            responses_tool = responses_tool_definition_to_model_tool(defn, strict=True)
            self.assertIs(chat_tool["function"].get("strict"), True, f"{defn.name} chat strict must be True")
            self.assertIs(responses_tool.get("strict"), True, f"{defn.name} responses strict must be True")

        for defn in definitions:
            if defn.allow_strict_mode:
                continue
            chat_tool = chat_tool_definition_to_model_tool(defn, strict=True)
            responses_tool = responses_tool_definition_to_model_tool(defn, strict=True)
            self.assertFalse(
                bool(chat_tool["function"].get("strict")),
                f"Non-strict tool {defn.name!r} must NOT emit strict=True in Chat format.",
            )
            self.assertIs(
                responses_tool.get("strict"),
                False,
                f"Non-strict tool {defn.name!r} must emit strict=False in Responses format.",
            )

        # Also verify runtime-rewritten schemas returned by visible_tools() (e.g. dynamic
        # skill.inject / ui.propose_actions rewriting and continuation exposure): no strict-enabled
        # tool may silently lose strict compatibility at runtime.
        skill_registry = build_workspace_skill_registry()
        injection_manager = SkillInjectionManager(skill_registry)
        runtime_profiles = [
            (MAIN_WORKSPACE_PROFILE, [s.manifest.key for s in skill_registry.list()]),
            (COOKING_ASSISTANT_PROFILE, ["cooking_assistant"]),
        ]
        for profile, active_skills in runtime_profiles:
            runtime_state = OrchestratorRunState(
                active_skill_keys=active_skills,
                profile_key=profile.key,
                response_style=profile.response_style,
                capability_policy=profile.capability_policy,
                base_budget_config=profile.budget_config,
                budget_config=profile.budget_config,
                injection_history=[],
                trace_round_index=0,
                message_id=f"msg-pr4-strict-{profile.key}",
                part_id=f"part-pr4-strict-{profile.key}",
                historical_tool_signatures=[],
            )
            runtime_tools = visible_tools(
                registry.list(),
                injection_manager=injection_manager,
                state=runtime_state,
            )
            for rt_defn in runtime_tools:
                if rt_defn.allow_strict_mode:
                    _, rt_params = build_model_tool_parameters(rt_defn)
                    rt_compiled = try_compile_strict_json_schema(rt_params)
                    self.assertIsNotNone(
                        rt_compiled,
                        f"Runtime visible_tools() ({profile.key}) broke strict compilation for {rt_defn.name!r} "
                        f"(expose_continuation={rt_defn.expose_continuation}).",
                    )
                    assert rt_compiled is not None
                    self.assertTrue(
                        is_strict_tool_schema_compatible(rt_compiled),
                        f"Runtime visible_tools() ({profile.key}) broke strict compatibility for {rt_defn.name!r}.",
                    )
                    rt_depth = schema_object_nesting_depth(rt_compiled)
                    self.assertLessEqual(
                        rt_depth,
                        MAX_STRICT_SCHEMA_DEPTH,
                        f"Runtime visible_tools() ({profile.key}) depth {rt_depth} > {MAX_STRICT_SCHEMA_DEPTH} for {rt_defn.name!r}.",
                    )
                    rt_chat = chat_tool_definition_to_model_tool(rt_defn, strict=True)
                    rt_resp = responses_tool_definition_to_model_tool(rt_defn, strict=True)
                    self.assertIs(rt_chat["function"].get("strict"), True)
                    self.assertIs(rt_resp.get("strict"), True)
                else:
                    rt_chat = chat_tool_definition_to_model_tool(rt_defn, strict=True)
                    rt_resp = responses_tool_definition_to_model_tool(rt_defn, strict=True)
                    self.assertFalse(bool(rt_chat["function"].get("strict")))
                    self.assertIs(rt_resp.get("strict"), False)

        # strip_strict_mode_nulls strips placeholder None on non-nullable optional fields
        # while preserving explicit None on genuinely nullable fields.
        sample_schema = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "notes": {"type": "string"},
                "explicitNullable": {"type": ["string", "null"]},
                "nested": {
                    "type": "object",
                    "properties": {"tag": {"type": "string"}},
                },
            },
            "required": ["name"],
        }
        stripped = strip_strict_mode_nulls(
            {"name": "鸡蛋", "notes": None, "explicitNullable": None, "nested": {"tag": None}},
            sample_schema,
        )
        self.assertEqual(stripped, {"name": "鸡蛋", "explicitNullable": None, "nested": {}})

        # Live null-safety invariant check: M1-02B shopping explicit unbind vs omit,
        # and food_profile update media_ids=None preserve vs [] clear.
        with self.SessionLocal() as db:
            ing = Ingredient(
                id="ing-pr4-null-egg",
                family_id=self.family.id,
                name="鸡蛋",
                category="蛋奶",
                default_unit="个",
                default_storage="冷藏",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY.value,
                default_expiry_mode=IngredientExpiryMode.MANUAL_DATE.value,
            )
            food = Food(
                id="food-pr4-milk",
                family_id=self.family.id,
                name="鲜牛奶",
                type=FoodType.PACKAGED.value,
                category="饮品",
                default_unit="盒",
                default_storage="冷藏",
            )
            media = MediaAsset(
                id="media-pr4-1",
                family_id=self.family.id,
                name="milk.jpg",
                url="/media/test/pr4-milk.jpg",
                file_path="test/pr4-milk.jpg",
                source=MediaSource.UPLOAD,
                size_bytes=128,
                entity_type="food",
                entity_id=food.id,
            )
            shop_item = ShoppingListItem(
                id="shop-pr4-1",
                family_id=self.family.id,
                title="鸡蛋",
                quantity=Decimal("6"),
                unit="个",
                ingredient_id=ing.id,
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([ing, media, food, shop_item])
            db.commit()

            executor = self._make_executor(db)

            # Omitting ingredientId preserves existing binding; explicit null unbinds (M1-02B)
            shop_keep = executor.call(
                "shopping.create_draft",
                {
                    "draft": {
                        "operations": [
                            {
                                "action": "update",
                                "targetId": shop_item.id,
                                "expectedRowVersion": int(shop_item.row_version),
                                "payload": {"title": "土鸡蛋", "quantity": 12, "unit": "个"},
                            }
                        ]
                    }
                },
            )
            self.assertEqual(shop_keep["draft"]["operations"][0]["payload"]["ingredient_id"], ing.id)

            shop_unbind = executor.call(
                "shopping.create_draft",
                {
                    "draft": {
                        "operations": [
                            {
                                "action": "update",
                                "targetId": shop_item.id,
                                "expectedRowVersion": int(shop_item.row_version),
                                "payload": {
                                    "title": "散装鸡蛋",
                                    "quantity": 12,
                                    "unit": "个",
                                    "ingredientId": None,
                                },
                            }
                        ]
                    }
                },
            )
            self.assertIsNone(shop_unbind["draft"]["operations"][0]["payload"]["ingredient_id"])

            # food_profile update: media_ids=None preserves bound media; explicit [] clears
            food_preserve = executor.call(
                "food_profile.create_draft",
                {
                    "draft": {
                        "action": "update",
                        "targetId": food.id,
                        "expectedRowVersion": int(food.row_version),
                        "payload": {
                            "name": "巴氏鲜牛奶",
                            "type": FoodType.PACKAGED.value,
                            "category": "饮品",
                            "media_ids": None,
                        },
                    }
                },
            )
            self.assertEqual(food_preserve["draft"]["payload"]["media_ids"], [media.id])

            food_clear = executor.call(
                "food_profile.create_draft",
                {
                    "draft": {
                        "action": "update",
                        "targetId": food.id,
                        "expectedRowVersion": int(food.row_version),
                        "payload": {
                            "name": "巴氏鲜牛奶",
                            "type": FoodType.PACKAGED.value,
                            "category": "饮品",
                            "media_ids": [],
                        },
                    }
                },
            )
            self.assertEqual(food_clear["draft"]["payload"]["media_ids"], [])

    # ------------------------------------------------------------------
    # Gate 3: Draft Input Schema Purity & AST Layer Boundary
    # ------------------------------------------------------------------

    def test_gate3_draft_input_schema_purity_and_ast_boundary(self) -> None:
        registry = build_workspace_tool_registry()
        draft_defs = sorted(
            (d for d in registry.list() if d.side_effect == "draft"),
            key=lambda d: d.name,
        )
        self.assertEqual(len(draft_defs), _EXPECTED_DRAFT_TOOL_COUNT)

        defs_or_ref_hits: list[str] = []
        blackbox_payload_hits: list[str] = []
        duplicate_alias_hits: list[str] = []
        forbidden_field_hits: list[str] = []

        def inspect_node(node: Any, path: str) -> None:
            if not isinstance(node, dict):
                return
            for bad_kw in ("$defs", "$ref"):
                if bad_kw in node:
                    defs_or_ref_hits.append(f"{path}:{bad_kw}")
            props = node.get("properties")
            if isinstance(props, dict):
                by_snake: dict[str, list[str]] = {}
                for key, sub in props.items():
                    by_snake.setdefault(_camel_to_snake(key), []).append(key)
                    if key in _FORBIDDEN_SERVER_ONLY_FIELDS_ANY_DEPTH:
                        forbidden_field_hits.append(f"{path}.{key}")
                    if key == "payload" and isinstance(sub, dict) and _schema_has_object_type(sub):
                        if _has_blackbox_object_branch(sub):
                            blackbox_payload_hits.append(f"{path}.payload")
                    inspect_node(sub, f"{path}.{key}")
                for snake, keys in by_snake.items():
                    if len(keys) > 1:
                        duplicate_alias_hits.append(f"{path}: {keys} (snake={snake})")
            items = node.get("items")
            if isinstance(items, dict):
                inspect_node(items, f"{path}[]")
            for combinator in ("anyOf", "oneOf", "allOf"):
                branches = node.get(combinator)
                if isinstance(branches, list):
                    for idx, branch in enumerate(branches):
                        inspect_node(branch, f"{path}.{combinator}[{idx}]")

        expected_row_version_tools = {
            "food_profile.create_draft",
            "ingredient_profile.create_draft",
            "recipe.create_draft",
            "meal_log.create_draft",
            "meal_plan.create_draft",
            "shopping.create_draft",
        }
        expected_plan_item_row_version_tools = {
            "meal_log.create_draft",
            "recipe.create_cook_draft",
        }

        for defn in draft_defs:
            _, params = build_model_tool_parameters(defn)
            root_props = params.get("properties") or {}
            draft_node = root_props.get("draft")
            self.assertIsInstance(draft_node, dict, f"{defn.name} must wrap draft under properties.draft")
            assert isinstance(draft_node, dict)

            inspect_node(params, defn.name)

            draft_root_props = draft_node.get("properties") or {}
            draft_root_required = set(draft_node.get("required") or [])
            for root_forbidden in _FORBIDDEN_SERVER_ONLY_FIELDS_DRAFT_ROOT:
                if root_forbidden in draft_root_props:
                    forbidden_field_hits.append(f"{defn.name}.draft.{root_forbidden}")

            # draftType / schemaVersion must be optional and must not put None into enum
            for env_key in ("draftType", "schemaVersion"):
                self.assertNotIn(
                    env_key,
                    draft_root_required,
                    f"{defn.name}.draft.{env_key} must NOT be required in model-facing input schema.",
                )
                env_schema = draft_root_props.get(env_key)
                if isinstance(env_schema, dict) and "enum" in env_schema:
                    self.assertNotIn(
                        None,
                        env_schema["enum"],
                        f"{defn.name}.draft.{env_key}.enum must not contain None.",
                    )

            # tempRefKey must only exist on ELIGIBLE_REF_PRODUCER_DRAFT_TYPES
            is_producer = any(dt in ELIGIBLE_REF_PRODUCER_DRAFT_TYPES for dt in (defn.draft_types or ()))
            if is_producer:
                self.assertIn("tempRefKey", root_props, f"{defn.name} must expose tempRefKey")
            else:
                self.assertNotIn("tempRefKey", root_props, f"{defn.name} must NOT expose tempRefKey")

            # Positive presence assertions for essential non-server inputs
            all_draft_keys = _collect_property_names(draft_node)
            if defn.name in expected_row_version_tools:
                self.assertIn("expectedRowVersion", all_draft_keys, f"{defn.name} missing expectedRowVersion")
            if defn.name in expected_plan_item_row_version_tools:
                self.assertIn(
                    "expectedPlanItemRowVersion",
                    all_draft_keys,
                    f"{defn.name} missing expectedPlanItemRowVersion",
                )
            if defn.name == "inventory.create_intake_draft":
                source_ref = draft_root_props.get("sourceReference")
                self.assertIsInstance(source_ref, dict)
                assert isinstance(source_ref, dict)
                self.assertTrue(
                    _schema_is_closed_named_object(source_ref),
                    "inventory.create_intake_draft.sourceReference must be a closed named object "
                    "(non-empty properties and additionalProperties=False).",
                )
            if defn.name == "recipe.create_draft":
                self.assertIn(
                    "summary",
                    all_draft_keys,
                    "recipe.create_draft steps[].summary must remain available as a user-editable step field.",
                )

        self.assertEqual(defs_or_ref_hits, [], f"Found unresolved JSON Schema $defs/$ref: {defs_or_ref_hits}")
        self.assertEqual(blackbox_payload_hits, [], f"Found blackbox payload objects: {blackbox_payload_hits}")
        self.assertEqual(duplicate_alias_hits, [], f"Found snake/camel sibling duplicates: {duplicate_alias_hits}")
        self.assertEqual(forbidden_field_hits, [], f"Found forbidden server-only fields: {forbidden_field_hits}")

        # AST boundary check: reuse full layer-boundary AST scanner (covers subpackages,
        # relative imports, `from app import ai`, and dynamic `importlib.import_module`).
        draft_py_files = _python_files(_DRAFTS_DIR)
        self.assertGreater(len(draft_py_files), 0)
        forbidden_imports = collect_forbidden_imports(
            draft_py_files,
            forbidden_prefixes=("app.ai",),
        )
        self.assertEqual(
            forbidden_imports,
            [],
            f"AST boundary violation: drafts layer must never import app.ai.*: {forbidden_imports}",
        )

    # ------------------------------------------------------------------
    # Gate 4: Skill Catalog, Allowlists, Deprecated Refs & Handoff Matrix
    # ------------------------------------------------------------------

    def test_gate4_skill_catalog_allowlists_and_handoff_zero_drift(self) -> None:
        tool_registry = build_workspace_tool_registry()
        skill_registry = build_workspace_skill_registry()
        registered_tools = {d.name for d in tool_registry.list()}
        skills = sorted(skill_registry.list(), key=lambda s: s.manifest.key)
        registered_skill_keys = {s.manifest.key for s in skills}

        self.assertEqual(len(skills), 10)

        # 4.1 Skill manifest tool/script/handoff integrity
        all_handoffs: list[tuple[str, str, Any]] = []
        for skill in skills:
            manifest = skill.manifest
            self.assertFalse(
                hasattr(manifest, "script_files"),
                f"Skill {manifest.key!r} must not expose retired script_files after sandbox removal.",
            )
            for tool_name in manifest.tools:
                self.assertIn(
                    tool_name,
                    registered_tools,
                    f"Skill {manifest.key!r} tools references unknown tool {tool_name!r}.",
                )
            for tool_name in manifest.completion_policy.terminal_tools:
                self.assertIn(
                    tool_name,
                    registered_tools,
                    f"Skill {manifest.key!r} terminal_tools references unknown tool {tool_name!r}.",
                )
            for tool_name in manifest.completion_policy.followup_required_tools:
                self.assertIn(
                    tool_name,
                    registered_tools,
                    f"Skill {manifest.key!r} followup_required_tools references unknown tool {tool_name!r}.",
                )
            for reason_code, policy in manifest.handoffs.items():
                self.assertIn(policy.target_skill, registered_skill_keys)
                self.assertIn(policy.resume_skill, registered_skill_keys)
                self.assertIn(policy.required_draft_type, DRAFT_CONTRACT_REGISTRY)
                self.assertIn(policy.state_schema, CONTINUATION_STATE_ADAPTERS)
                self.assertIn(policy.carrier, {"source", "target"})
                all_handoffs.append((manifest.key, reason_code, policy))

        self.assertEqual(len(all_handoffs), 11, f"Expected 11 declared handoffs; found {len(all_handoffs)}")
        source_carriers = [(k, rc) for k, rc, p in all_handoffs if p.carrier == "source"]
        self.assertEqual(source_carriers, [("food_profile", "plan_after_create")])

        # 4.2 Zero deprecated tool / script references across entire skills catalog
        deprecated_hits: list[str] = []
        for catalog_file in sorted(_SKILLS_CATALOG_DIR.rglob("*")):
            if not catalog_file.is_file():
                continue
            content = catalog_file.read_text(encoding="utf-8", errors="ignore")
            for legacy_name in sorted(_DEPRECATED_TOOL_AND_SCRIPT_NAMES):
                if legacy_name in content:
                    rel = catalog_file.relative_to(_SKILLS_CATALOG_DIR)
                    deprecated_hits.append(f"{rel}: {legacy_name}")
        self.assertEqual(
            deprecated_hits,
            [],
            f"Found deprecated tool/script references in skills catalog: {deprecated_hits}",
        )

        # 4.3 Consolidated tool names present in runtime allowlists & zero retired drift
        self.assertTrue({"inventory.read", "shopping.read"}.issubset(_IMAGE_PRESERVING_PREREAD_TOOLS))
        self.assertTrue({"inventory.read", "shopping.read"}.issubset(intent_evidence._READ_TOOL_NAMES))
        self.assertIn("inventory.read", intent_evidence._IDENTITY_ONLY_TOOL_NAMES)
        self.assertIn("catalog.resolve", intent_evidence._RESOLUTION_TOOL_NAMES)
        self.assertIn("kitchen.read_planning_snapshot", intent_evidence.TRUSTED_EVIDENCE_TOOL_NAMES)
        stale_evidence_tools = sorted(intent_evidence.TRUSTED_EVIDENCE_TOOL_NAMES - registered_tools)
        self.assertEqual(
            stale_evidence_tools,
            [],
            f"intent_evidence references unregistered/retired tools: {stale_evidence_tools}",
        )

        # 4.4 visible_tools() continuation mounting across all 11 handoffs
        injection_manager = SkillInjectionManager(skill_registry)

        def _make_state(active_skill_keys: list[str]) -> OrchestratorRunState:
            return OrchestratorRunState(
                active_skill_keys=active_skill_keys,
                profile_key=MAIN_WORKSPACE_PROFILE.key,
                response_style=MAIN_WORKSPACE_PROFILE.response_style,
                capability_policy=MAIN_WORKSPACE_PROFILE.capability_policy,
                base_budget_config=MAIN_WORKSPACE_PROFILE.budget_config,
                budget_config=MAIN_WORKSPACE_PROFILE.budget_config,
                injection_history=[],
                trace_round_index=0,
                message_id="msg-pr4-handoff",
                part_id="part-pr4-handoff",
                historical_tool_signatures=[],
            )

        for owner_skill, reason_code, policy in all_handoffs:
            active_keys = (
                [owner_skill]
                if policy.carrier == "source"
                else list(dict.fromkeys([owner_skill, policy.target_skill]))
            )
            tools = visible_tools(
                tool_registry.list(),
                injection_manager=injection_manager,
                state=_make_state(active_keys),
            )
            by_name = {t.name: t for t in tools}

            # Compute exact expected continuation state schemas per draft tool for active_keys,
            # then assert BOTH positive mounting on carriers AND negative non-leakage on all other draft tools.
            expected_schemas_by_tool: dict[str, set[str]] = {}
            for active_owner in active_keys:
                owner_manifest = skill_registry.get(active_owner).manifest
                for _, active_policy in owner_manifest.handoffs.items():
                    if active_policy.carrier == "source":
                        for dt_name in owner_manifest.tools:
                            if dt_name in by_name and by_name[dt_name].side_effect == "draft":
                                expected_schemas_by_tool.setdefault(dt_name, set()).add(active_policy.state_schema)
                    else:
                        if active_policy.target_skill not in active_keys:
                            continue
                        target_tools = set(skill_registry.get(active_policy.target_skill).manifest.tools)
                        for t in tools:
                            if (
                                t.name in target_tools
                                and t.side_effect == "draft"
                                and active_policy.required_draft_type in (t.draft_types or ())
                            ):
                                expected_schemas_by_tool.setdefault(t.name, set()).add(active_policy.state_schema)

            self.assertGreater(
                len(expected_schemas_by_tool),
                0,
                f"Handoff {owner_skill}.{reason_code} resolved no carrier draft tool.",
            )
            for draft_tool in (t for t in tools if t.side_effect == "draft"):
                expected_schemas = expected_schemas_by_tool.get(draft_tool.name)
                if expected_schemas:
                    self.assertTrue(
                        draft_tool.expose_continuation,
                        f"Carrier {draft_tool.name} must expose continuation for active_keys={active_keys}.",
                    )
                    self.assertEqual(
                        set(draft_tool.continuation_state_schemas),
                        expected_schemas,
                        f"Carrier {draft_tool.name} continuation_state_schemas mismatch for active_keys={active_keys}.",
                    )
                else:
                    self.assertFalse(
                        draft_tool.expose_continuation,
                        f"Non-carrier draft tool {draft_tool.name} leaked continuation under active_keys={active_keys}.",
                    )
                    self.assertEqual(
                        draft_tool.continuation_state_schemas,
                        (),
                        f"Non-carrier draft tool {draft_tool.name} leaked continuation_state_schemas under active_keys={active_keys}.",
                    )

        # Skill without any source-carrier handoff (e.g. recipe_draft alone) must NOT expose continuation
        recipe_only_tools = {
            t.name: t
            for t in visible_tools(
                tool_registry.list(),
                injection_manager=injection_manager,
                state=_make_state(["recipe_draft"]),
            )
        }
        self.assertFalse(recipe_only_tools["recipe.create_draft"].expose_continuation)

        # Runtime gateway enforcement rejects continuation on a tool with expose_continuation=False
        # using a 100% schema-valid recipe draft (proving the failure is NOT caused by missing draft fields).
        with self.SessionLocal() as db:
            gw_egg = Ingredient(
                id="ing-pr4-gw-egg",
                family_id=self.family.id,
                name="鸡蛋",
                category="蛋奶",
                default_unit="个",
                default_storage="冷藏",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY.value,
                default_expiry_mode=IngredientExpiryMode.MANUAL_DATE.value,
            )
            db.add(gw_egg)
            db.commit()

            valid_recipe_draft = {
                "action": "create",
                "payload": {
                    "title": "测试煎蛋",
                    "servings": 1,
                    "prep_minutes": 5,
                    "difficulty": "easy",
                    "ingredient_items": [
                        {"ingredient_id": gw_egg.id, "ingredient_name": "鸡蛋", "quantity": 2, "unit": "个"}
                    ],
                    "steps": [
                        {"text": "热锅倒油"},
                        {"text": "打入鸡蛋小火煎熟"},
                        {"text": "撒盐出锅装盘"},
                    ],
                },
            }

            # Control check: the exact same draft without continuation passes validation
            # and reaches normal draft-capture suspension (ApprovalRequired).
            control_state = _make_state(["recipe_draft"])
            control_gateway = OrchestratorToolGateway(
                context=SkillContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-pr4-gw-ctrl",
                    run_id="run-pr4-gw-ctrl",
                    conversation=[],
                    current_message="创建菜谱",
                    tool_executor=self._make_executor(db),
                ),
                state=control_state,
                injection_manager=injection_manager,
            )
            control_gateway.refresh_tools()
            with self.assertRaises(ApprovalRequired):
                control_gateway.call_tool("recipe.create_draft", {"draft": valid_recipe_draft})
            self.assertEqual(len(control_state.draft_outputs), 1)
            self.assertEqual(control_state.draft_outputs[0]["draft_type"], "recipe")
            self.assertEqual(control_state.draft_outputs[0]["payload"]["payload"]["title"], "测试煎蛋")

            state = _make_state(["recipe_draft"])
            gateway = OrchestratorToolGateway(
                context=SkillContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-pr4-gw",
                    run_id="run-pr4-gw",
                    conversation=[],
                    current_message="创建菜谱",
                    tool_executor=self._make_executor(db),
                ),
                state=state,
                injection_manager=injection_manager,
            )
            gateway.refresh_tools()

            with self.assertRaises(ToolExecutionError) as exc_ctx:
                gateway.call_tool(
                    "recipe.create_draft",
                    {
                        "draft": valid_recipe_draft,
                        "continuation": {
                            "workflowId": "wf-pr4-mismatch",
                            "stepKey": "step-1",
                            "reasonCode": "missing_ingredient",
                            "nextSkillKey": "ingredient_profile",
                            "resumeSkillKey": "recipe_draft",
                            "requiredDraftType": "ingredient_profile",
                            "stateSchema": "recipe_missing_ingredient.v1",
                            "state": {
                                "recipeTitle": "测试煎蛋",
                                "currentIngredient": "番茄",
                                "pendingIngredientNames": [],
                                "completedIngredientIds": [],
                            },
                        },
                    },
                )
            self.assertEqual(exc_ctx.exception.code, error_codes.TOOL_INPUT_VALIDATION_FAILED)
            self.assertIn("continuation", str(exc_ctx.exception))
            self.assertEqual(
                (state.quality_summary.get("runMetrics") or {}).get("continuationRejectedCount"),
                1,
            )

    # ------------------------------------------------------------------
    # Gate 5: End-to-End Envelope Inference & Consolidated Tool Smoke
    # ------------------------------------------------------------------

    def test_gate5_end_to_end_draft_envelope_and_consolidated_tool_smoke(self) -> None:
        registry = build_workspace_tool_registry()
        today = date.today()
        today_str = today.isoformat()

        # 5.1 All 10 draft tools accept minimal envelope-free payloads (omitting draftType & schemaVersion)
        # through prepare_tool_payload() + validate_json_value().
        minimal_draft_inputs: dict[str, dict[str, Any]] = {
            "shopping.create_draft": {
                "draft": {
                    "operations": [{"action": "create", "payload": {"title": "鸡蛋", "quantity": 6, "unit": "个"}}]
                }
            },
            "meal_plan.create_draft": {
                "draft": {
                    "operations": [
                        {
                            "action": "create",
                            "payload": {"date": today_str, "mealType": "dinner", "foodId": "food-1", "title": "番茄炒蛋"},
                        }
                    ]
                }
            },
            "meal_log.create_draft": {
                "draft": {
                    "action": "create",
                    "payload": {"date": today_str, "mealType": "dinner", "foods": [{"foodId": "food-1", "servings": 1}]},
                }
            },
            "ingredient_profile.create_draft": {
                "draft": {
                    "operations": [
                        {
                            "action": "create",
                            "payload": {
                                "name": "番茄",
                                "category": "蔬菜",
                                "default_unit": "个",
                                "default_storage": "冷藏",
                            },
                        }
                    ]
                }
            },
            "food_profile.create_draft": {
                "draft": {
                    "action": "create",
                    "payload": {"name": "酸奶", "type": "packaged", "category": "饮品"},
                }
            },
            "inventory.create_intake_draft": {
                "draft": {
                    "sourceType": "manual_text",
                    "intakeDate": today_str,
                    "intakeDateSource": "family_today",
                    "items": [
                        {
                            "lineId": "line-1",
                            "sourceLineId": "src-1",
                            "sourceText": "鸡蛋6个",
                            "sourceKind": "direct",
                            "action": "stock_only",
                            "title": "鸡蛋",
                            "targetKind": "exact_ingredient",
                            "targetId": "ing-1",
                            "enteredQuantity": 6,
                            "enteredUnit": "个",
                        }
                    ],
                }
            },
            "inventory.create_operation_draft": {
                "draft": {
                    "operations": [
                        {
                            "action": "consume",
                            "targetType": "ingredient",
                            "ingredientId": "ing-1",
                            "quantity": 2,
                            "unit": "个",
                        }
                    ]
                }
            },
            "recipe.create_draft": {
                "draft": {
                    "action": "create",
                    "payload": {
                        "title": "白水煮蛋",
                        "servings": 1,
                        "prep_minutes": 10,
                        "difficulty": "easy",
                        "ingredient_items": [{"ingredient_id": "ing-1", "ingredient_name": "鸡蛋", "quantity": 2, "unit": None}],
                        "steps": [
                            {"text": "鸡蛋洗净冷水下锅"},
                            {"text": "水开后转小火煮 8 分钟"},
                            {"text": "捞出过凉水剥壳装盘"},
                        ],
                    },
                }
            },
            "recipe.create_cook_draft": {
                "draft": {"recipeId": "recipe-1"}
            },
            "family_memory.create_draft": {
                "draft": {"action": "create", "category": "appliance", "content": "家里有空气炸锅"}
            },
        }
        registered_draft_tool_names = {
            d.name for d in registry.list() if d.side_effect == "draft"
        }
        self.assertEqual(set(minimal_draft_inputs.keys()), registered_draft_tool_names)

        for tool_name, raw_payload in minimal_draft_inputs.items():
            defn = registry.get(tool_name)
            prepared = prepare_tool_payload(payload=raw_payload, execution_definition=defn)
            draft_obj = prepared.payload["draft"] if "draft" in prepared.payload else prepared.payload
            self.assertTrue(
                bool(draft_obj.get("draftType")),
                f"{tool_name}: prepare_tool_payload failed to infer draftType",
            )
            self.assertTrue(
                bool(draft_obj.get("schemaVersion")),
                f"{tool_name}: prepare_tool_payload failed to infer schemaVersion",
            )
            validate_json_value(prepared.payload, defn.input_schema, location=tool_name)

        # 5.2 Live SQLite end-to-end smoke for consolidated read tools and key draft contracts
        with self.SessionLocal() as db:
            egg = Ingredient(
                id="ing-pr4-smoke-egg",
                family_id=self.family.id,
                name="鸡蛋",
                category="蛋奶",
                default_unit="个",
                default_storage="冷藏",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY.value,
                default_expiry_mode=IngredientExpiryMode.MANUAL_DATE.value,
                default_low_stock_threshold=Decimal("5"),
            )
            salt = Ingredient(
                id="ing-pr4-smoke-salt",
                family_id=self.family.id,
                name="食盐",
                category="调味料",
                default_unit="克",
                default_storage="常温",
                quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY.value,
                default_expiry_mode=IngredientExpiryMode.MANUAL_DATE.value,
            )
            dumpling = Food(
                id="food-pr4-smoke-dumpling",
                family_id=self.family.id,
                name="速冻水饺",
                type=FoodType.READY_MADE.value,
                category="主食",
                default_unit="袋",
                default_storage="冷冻",
            )
            homemade = Food(
                id="food-pr4-smoke-home",
                family_id=self.family.id,
                name="番茄炒蛋",
                type=FoodType.SELF_MADE.value,
                category="家常菜",
            )
            inv_egg = InventoryItem(
                id="inv-pr4-smoke-egg",
                family_id=self.family.id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=egg.id,
                quantity=Decimal("3"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                low_stock_threshold=Decimal("5"),
                unit="个",
                purchase_date=today,
                expiry_date=today + timedelta(days=1),
                status=InventoryStatus.FRESH,
                storage_location="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            inv_expired = InventoryItem(
                id="inv-pr4-smoke-expired",
                family_id=self.family.id,
                target_type=InventoryTargetType.INGREDIENT.value,
                ingredient_id=egg.id,
                quantity=Decimal("2"),
                consumed_quantity=Decimal("0"),
                disposed_quantity=Decimal("0"),
                unit="个",
                purchase_date=today - timedelta(days=10),
                expiry_date=today - timedelta(days=2),
                status=InventoryStatus.FRESH,
                storage_location="冷藏",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            shop_done = ShoppingListItem(
                id="shop-pr4-smoke-done",
                family_id=self.family.id,
                title="牛奶",
                quantity=Decimal("2"),
                unit="盒",
                done=True,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            shop_open = ShoppingListItem(
                id="shop-pr4-smoke-open",
                family_id=self.family.id,
                ingredient_id=egg.id,
                title="鸡蛋",
                quantity=Decimal("6"),
                unit="个",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            shop_free_open = ShoppingListItem(
                id="shop-pr4-smoke-free-open",
                family_id=self.family.id,
                title="保鲜膜",
                quantity=Decimal("1"),
                unit="卷",
                done=False,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([egg, salt, dumpling, homemade, inv_egg, inv_expired, shop_done, shop_open, shop_free_open])
            db.commit()

            executor = self._make_executor(db)

            # inventory.read across all 5 unified views (summary/available/expiring/expired/low_stock)
            summary_out = executor.call("inventory.read", {"view": "summary"})
            self.assertEqual(summary_out["queryFocus"], "overview")
            self.assertGreaterEqual(summary_out["availableCount"], 1)
            self.assertGreaterEqual(summary_out["expiredCount"], 1)
            avail_out = executor.call("inventory.read", {"view": "available"})
            self.assertEqual(avail_out["queryFocus"], "available")
            self.assertGreaterEqual(len(avail_out["items"]), 1)
            expiring_out = executor.call("inventory.read", {"view": "expiring", "days": 3})
            self.assertEqual(expiring_out["queryFocus"], "expiring")
            self.assertGreaterEqual(len(expiring_out["items"]), 1)
            expired_out = executor.call("inventory.read", {"view": "expired"})
            self.assertEqual(expired_out["queryFocus"], "expired")
            self.assertGreaterEqual(len(expired_out["items"]), 1)
            low_stock_out = executor.call("inventory.read", {"view": "low_stock"})
            self.assertEqual(low_stock_out["queryFocus"], "low_stock")
            self.assertGreaterEqual(len(low_stock_out["items"]), 1)

            # catalog.resolve: 1:1 order preservation (kind=purchasable) + filteredByFoodTypes (kind=food)
            purchasable_res = executor.call(
                "catalog.resolve",
                {
                    "kind": "purchasable",
                    "names": ["鸡蛋", "速冻水饺", "不存在食材"],
                },
            )
            self.assertEqual(len(purchasable_res["results"]), 3)
            self.assertEqual([r["index"] for r in purchasable_res["results"]], [0, 1, 2])
            self.assertEqual([r["name"] for r in purchasable_res["results"]], ["鸡蛋", "速冻水饺", "不存在食材"])
            self.assertEqual(purchasable_res["results"][0]["status"], "exact")
            self.assertEqual(purchasable_res["results"][1]["status"], "exact")
            self.assertEqual(purchasable_res["results"][2]["status"], "missing")

            food_filtered = executor.call(
                "catalog.resolve",
                {
                    "kind": "food",
                    "names": ["速冻水饺", "番茄炒蛋"],
                    "foodTypes": [FoodType.READY_MADE.value],
                },
            )
            self.assertTrue(food_filtered.get("filteredByFoodTypes"))
            self.assertEqual(food_filtered["results"][0]["status"], "exact")
            self.assertEqual(food_filtered["results"][1]["status"], "missing")

            # shopping.read(ids=...): returns completed item + missingIds
            shop_read = executor.call("shopping.read", {"ids": [shop_done.id, "shop-missing-id"]})
            self.assertEqual([item["id"] for item in shop_read["items"]], [shop_done.id])
            self.assertTrue(shop_read["items"][0]["done"])
            self.assertEqual(shop_read["missingIds"], ["shop-missing-id"])

            # recipe.create_draft: unit=None + step with only text
            recipe_out = executor.call(
                "recipe.create_draft",
                {
                    "draft": {
                        "action": "create",
                        "payload": {
                            "title": "水煮蛋",
                            "servings": 1,
                            "prep_minutes": 10,
                            "difficulty": "easy",
                            "ingredient_items": [
                                {"ingredient_id": egg.id, "ingredient_name": "鸡蛋", "quantity": 2, "unit": None}
                            ],
                            "steps": [
                                {"text": "鸡蛋洗净冷水下锅"},
                                {"text": "水开后煮 8 分钟即可"},
                                {"text": "过凉水剥壳装盘"},
                            ],
                        },
                    }
                },
            )
            self.assertEqual(recipe_out["draft"]["payload"]["title"], "水煮蛋")
            self.assertEqual(recipe_out["draft"]["payload"]["steps"][0]["text"], "鸡蛋洗净冷水下锅")
            self.assertEqual(recipe_out["draft"]["payload"]["steps"][0]["summary"], "")

            # shopping.create_draft: set_done(done=False) allowed; catalog-bound set_done(done=True) rejected;
            # pure free-text set_done(done=True) allowed.
            reopen_out = executor.call(
                "shopping.create_draft",
                {
                    "draft": {
                        "operations": [
                            {
                                "action": "set_done",
                                "targetId": shop_done.id,
                                "expectedRowVersion": int(shop_done.row_version),
                                "payload": {"done": False},
                            }
                        ]
                    }
                },
            )
            self.assertIs(reopen_out["draft"]["operations"][0]["payload"]["done"], False)
            free_complete_out = executor.call(
                "shopping.create_draft",
                {
                    "draft": {
                        "operations": [
                            {
                                "action": "set_done",
                                "targetId": shop_free_open.id,
                                "expectedRowVersion": int(shop_free_open.row_version),
                                "payload": {"done": True},
                            }
                        ]
                    }
                },
            )
            self.assertIs(free_complete_out["draft"]["operations"][0]["payload"]["done"], True)
            with self.assertRaises(ToolExecutionError):
                executor.call(
                    "shopping.create_draft",
                    {
                        "draft": {
                            "operations": [
                                {
                                    "action": "set_done",
                                    "targetId": shop_open.id,
                                    "expectedRowVersion": int(shop_open.row_version),
                                    "payload": {"done": True},
                                }
                            ]
                        }
                    },
                )

            # ingredient_profile.create_draft: transition_tracking_mode with named exact_resolution
            # (canonical snake_case + argument_repair camelCase compatibility)
            transition_raw_args = {
                "draft": {
                    "operations": [
                        {
                            "action": "transition_tracking_mode",
                            "targetId": salt.id,
                            "expectedRowVersion": int(salt.row_version),
                            "payload": {
                                "target_mode": IngredientQuantityTrackingMode.TRACK_QUANTITY.value,
                                "exactResolution": {
                                    "confirm_absent": False,
                                    "quantity": 250,
                                    "unit": "克",
                                    "inventory_status": "fresh",
                                    "storage_location": "常温",
                                    "purchase_date": today_str,
                                },
                            },
                        }
                    ]
                }
            }
            repaired_transition = repair_tool_arguments(
                transition_raw_args,
                registry.get("ingredient_profile.create_draft").input_schema,
            )
            transition_out = executor.call(
                "ingredient_profile.create_draft",
                repaired_transition.args,
            )
            self.assertEqual(transition_out["draft"]["operations"][0]["action"], "transition_tracking_mode")
            self.assertEqual(
                transition_out["draft"]["operations"][0]["payload"]["target_mode"],
                IngredientQuantityTrackingMode.TRACK_QUANTITY.value,
            )

            # inventory.create_intake_draft: exact rational conversion via ToolExecutor
            # + legacy intakeDateSource alias normalization in normalizer for continuation replay
            intake_item = {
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
            intake_out = executor.call(
                "inventory.create_intake_draft",
                {
                    "draft": {
                        "sourceType": "manual_text",
                        "intakeDate": today_str,
                        "intakeDateSource": "user_explicit",
                        "items": [intake_item],
                    }
                },
            )
            self.assertEqual(intake_out["draft"]["intakeDateSource"], "user_explicit")
            self.assertEqual(intake_out["draft"]["items"][0]["actualQuantity"], "10")

            legacy_alias_normalized = normalize_inventory_intake_draft(
                DraftNormalizeContext(
                    db=db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    conversation_id="conv-pr4-gates",
                    draft_type="inventory_intake",
                    payload={
                        "sourceType": "manual_text",
                        "intakeDate": today_str,
                        "intakeDateSource": "user",
                        "items": [intake_item],
                    },
                    phase="proposal",
                )
            )
            self.assertEqual(legacy_alias_normalized["intakeDateSource"], "user_explicit")
