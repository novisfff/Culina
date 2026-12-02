from __future__ import annotations

import ast
from pathlib import Path

from app.ai.skills.registry import build_workspace_skill_registry

BACKEND_DIR = Path(__file__).resolve().parents[2]
APP_DIR = BACKEND_DIR / "app"

BUSINESS_DOMAIN_ORM_MODELS = frozenset(
    {
        "Family",
        "FamilyDietProfile",
        "Food",
        "FoodPlanItem",
        "FoodScene",
        "Ingredient",
        "IngredientInventoryState",
        "InventoryItem",
        "InventoryOperation",
        "MealLog",
        "MealLogFood",
        "Membership",
        "Recipe",
        "RecipeCookLog",
        "RecipeIngredient",
        "RecipeStep",
        "ShoppingListItem",
        "User",
    }
)


def _module_name_for_path(path: Path, *, root: Path = BACKEND_DIR) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_import_from(module_name: str, is_package: bool, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    package_parts = module_name.split(".") if is_package else module_name.split(".")[:-1]
    up = node.level - 1
    if up > len(package_parts):
        base: list[str] = []
    elif up == 0:
        base = package_parts
    else:
        base = package_parts[:-up]
    if node.module:
        return ".".join([*base, node.module]) if base else node.module
    return ".".join(base)


def _matches_prefix(target: str, forbidden_prefixes: tuple[str, ...]) -> bool:
    return any(target == prefix or target.startswith(f"{prefix}.") for prefix in forbidden_prefixes)


def collect_forbidden_imports_from_source(
    source: str,
    *,
    module_name: str,
    is_package: bool,
    forbidden_prefixes: tuple[str, ...],
) -> list[tuple[int, str]]:
    """Inspect all imports in source (including deferred function-body and relative imports)."""
    tree = ast.parse(source, filename=module_name)
    violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _matches_prefix(alias.name, forbidden_prefixes):
                    violations.append((node.lineno, f"import {alias.name}"))
        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_import_from(module_name, is_package, node)
            if _matches_prefix(resolved, forbidden_prefixes):
                imported = ", ".join(alias.name for alias in node.names)
                violations.append((node.lineno, f"from {resolved} import {imported}"))
                continue
            for alias in node.names:
                candidate = f"{resolved}.{alias.name}" if resolved else alias.name
                if _matches_prefix(candidate, forbidden_prefixes):
                    violations.append((node.lineno, f"from {resolved or '.'} import {alias.name}"))
    return sorted(violations)


def collect_forbidden_imports(
    paths: list[Path],
    *,
    forbidden_prefixes: tuple[str, ...],
) -> list[str]:
    violations: list[str] = []
    for path in sorted(paths):
        module_name = _module_name_for_path(path)
        is_package = path.name == "__init__.py"
        hits = collect_forbidden_imports_from_source(
            path.read_text(encoding="utf-8"),
            module_name=module_name,
            is_package=is_package,
            forbidden_prefixes=forbidden_prefixes,
        )
        rel = path.relative_to(BACKEND_DIR)
        for lineno, statement in hits:
            violations.append(f"{rel}:{lineno}: {statement}")
    return violations


def collect_harness_business_orm_violations_from_source(
    source: str,
    *,
    module_name: str,
    is_package: bool,
) -> list[tuple[int, str]]:
    tree = ast.parse(source, filename=module_name)
    violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            resolved = _resolve_import_from(module_name, is_package, node)
            if resolved in {"app.models", "app.models.domain"}:
                for alias in node.names:
                    if alias.name == "*" or alias.name in BUSINESS_DOMAIN_ORM_MODELS:
                        violations.append((node.lineno, f"from {resolved} import {alias.name}"))
    return sorted(violations)


def collect_harness_business_orm_violations(paths: list[Path]) -> list[str]:
    violations: list[str] = []
    for path in sorted(paths):
        module_name = _module_name_for_path(path)
        is_package = path.name == "__init__.py"
        hits = collect_harness_business_orm_violations_from_source(
            path.read_text(encoding="utf-8"),
            module_name=module_name,
            is_package=is_package,
        )
        rel = path.relative_to(BACKEND_DIR)
        for lineno, statement in hits:
            violations.append(f"{rel}:{lineno}: {statement}")
    return violations


def _python_files(target: Path) -> list[Path]:
    if not target.exists():
        return []
    if target.is_file():
        return [target]
    return sorted(path for path in target.rglob("*.py") if "__pycache__" not in path.parts)


def test_ast_guard_detects_top_level_deferred_and_relative_violations() -> None:
    sample = """
from ...ai.errors import AIConflictError
from ... import ai
from ..ai_operations.common import assert_row_version_matches
import app.ai.runtime.provider

def deferred():
    from app.services.ai_operations.common import parse_expected_row_version
    return parse_expected_row_version
"""
    hits = collect_forbidden_imports_from_source(
        sample,
        module_name="app.services.ai_contracts.sample",
        is_package=False,
        forbidden_prefixes=("app.ai", "app.services.ai_operations"),
    )
    assert hits == [
        (2, "from app.ai.errors import AIConflictError"),
        (3, "from app import ai"),
        (4, "from app.services.ai_operations.common import assert_row_version_matches"),
        (5, "import app.ai.runtime.provider"),
        (8, "from app.services.ai_operations.common import parse_expected_row_version"),
    ]


def test_ai_contracts_reexports_preserve_class_and_lock_identity() -> None:
    from app.ai import draft_contracts as ai_draft_contracts
    from app.ai import errors as ai_errors
    from app.ai.workflows import checkpoint as ai_checkpoint
    from app.services.ai_contracts import draft_contracts as contract_draft_contracts
    from app.services.ai_contracts import errors as contract_errors
    from app.services.ai_contracts import locks as contract_locks

    assert ai_errors.AIConflictError is contract_errors.AIConflictError
    assert ai_errors.AIExecutionCancelled is contract_errors.AIExecutionCancelled
    assert ai_errors.AutoExecutionBlockRequired is contract_errors.AutoExecutionBlockRequired
    assert ai_draft_contracts.ClientContractUpgradeRequired is contract_draft_contracts.ClientContractUpgradeRequired
    assert ai_draft_contracts.DraftContractCapabilities is contract_draft_contracts.DraftContractCapabilities
    assert ai_checkpoint._SQLITE_CHECKPOINT_LOCK is contract_locks.SHARED_SQLITE_WRITE_LOCK


def test_ai_contracts_has_no_reverse_imports_into_ai_or_ai_operations() -> None:
    contracts_dir = APP_DIR / "services" / "ai_contracts"
    assert contracts_dir.is_dir(), "backend/app/services/ai_contracts/ must exist"
    files = _python_files(contracts_dir)
    assert files, "backend/app/services/ai_contracts/ must contain contract modules"
    violations = collect_forbidden_imports(
        files,
        forbidden_prefixes=(
            "app.ai",
            "app.services.ai_operations",
            "app.services.ai_auto_execution",
            "app.services.ai_revert",
        ),
    )
    assert violations == [], "Forbidden imports in app.services.ai_contracts:\n" + "\n".join(violations)


def test_ai_service_layers_never_import_app_ai() -> None:
    targets = [
        APP_DIR / "services" / "ai_operations",
        APP_DIR / "services" / "ai_auto_execution",
        APP_DIR / "services" / "ai_revert",
        APP_DIR / "services" / "ai_timeline.py",
        APP_DIR / "services" / "ai_client_projection.py",
        APP_DIR / "services" / "ai_image_enqueue.py",
        APP_DIR / "services" / "media_access_projection.py",
        APP_DIR / "services" / "family_model_settings" / "probe_contracts.py",
    ]
    files: list[Path] = []
    for target in targets:
        files.extend(_python_files(target))
    violations = collect_forbidden_imports(files, forbidden_prefixes=("app.ai",))
    assert violations == [], "Forbidden reverse imports from app.services into app.ai:\n" + "\n".join(violations)


def test_ai_harness_never_imports_business_domain_orm_models() -> None:
    harness_dir = APP_DIR / "ai" / "harness"
    files = _python_files(harness_dir)
    violations = collect_harness_business_orm_violations(files)
    assert violations == [], "Forbidden business ORM imports in app.ai.harness:\n" + "\n".join(violations)


def test_meal_log_skill_exposes_meal_plan_read_tools_and_followup_contract() -> None:
    manifest = build_workspace_skill_registry().get("meal_log").manifest
    assert "meal_plan" in manifest.context_policy
    assert "meal_plan.read_existing" in manifest.tools
    assert "meal_plan.read_by_id" in manifest.tools
    assert "meal_plan.read_existing" in manifest.completion_policy.followup_required_tools
    assert "meal_plan.read_by_id" in manifest.completion_policy.followup_required_tools


def test_ast_harness_guard_detects_business_orm_imports() -> None:
    sample = """
from app.models.domain import AIAgentRun, Food
from ...models.domain import InventoryItem
"""
    hits = collect_harness_business_orm_violations_from_source(
        sample,
        module_name="app.ai.harness.engine",
        is_package=False,
    )
    assert hits == [
        (2, "from app.models.domain import Food"),
        (3, "from app.models.domain import InventoryItem"),
    ]


def test_takeout_dinner_planning_routes_to_meal_plan_without_food_profile_conflict() -> None:
    registry = build_workspace_skill_registry()
    food_profile = registry.get("food_profile").manifest
    meal_plan = registry.get("meal_plan").manifest

    assert "安排外卖晚餐" not in food_profile.route_hints
    assert "外卖安排" not in food_profile.route_hints
    assert "把棒约翰意面安排为今天晚餐" not in food_profile.examples
    assert "把棒约翰意面安排为今天晚餐" not in food_profile.routing.include_examples
    assert "把这个外卖安排为今天晚餐并记录已吃" not in food_profile.examples
    assert "把这个外卖安排为今天晚餐并记录已吃" not in food_profile.routing.include_examples
    assert any(rule.get("with") == "meal_plan" and rule.get("route_to") == "meal_plan" for rule in food_profile.routing.conflict_rules)

    assert "把棒约翰意面安排为今天晚餐" in meal_plan.routing.include_examples
    assert "把这个外卖安排为今天晚餐并记录已吃" in meal_plan.routing.include_examples
    assert any(rule.get("with") == "food_profile" and rule.get("route_to") == "food_profile" for rule in meal_plan.routing.conflict_rules)
