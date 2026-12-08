from __future__ import annotations

import ast
from datetime import date, timedelta
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.ai.skills.registry import build_workspace_skill_registry
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.meal_plan import meal_plan_read_existing
from app.ai.tools.registry import build_workspace_tool_registry
from app.ai.workflows.orchestrator.profiles import (
    MAIN_WORKSPACE_PROFILE,
    profile_with_skill_route_hints,
)
from app.ai.workflows.orchestrator.skill_injection import SkillInjectionManager
from app.core.enums import FoodType, MealType
from app.db.base import Base
from app.models.domain import Family, Food, FoodPlanItem, User

BACKEND_DIR = Path(__file__).resolve().parents[2]
APP_DIR = BACKEND_DIR / "app"

# Explicit allowlist of AI runtime / harness ORM models that `app.ai.harness`
# may import from `app.models.domain`. Every other ORM model (business domain,
# auth, media, search, billing) is forbidden in `app.ai.harness` — all business
# reads must go through Tools and all business writes through `ai_operations`.
AI_HARNESS_ALLOWED_ORM_MODELS = frozenset(
    {
        "AIAgentRun",
        "AIApprovalRequest",
        "AIConversation",
        "AIConversationEvent",
        "AIMessage",
        "AIOperation",
        "AIRunCancelRequest",
        "AIRunChangeset",
        "AIRunEvent",
        "AIRunExecutionLease",
        "AIRunLLMExchange",
        "AIRunSteerMessage",
        "AIRunTapeEntry",
        "AIRunTraceSpan",
        "AITaskDraft",
        "AIUserApproval",
        "FamilyMemory",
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


def _resolve_relative_target(module_name: str, is_package: bool, target: str) -> str:
    if not target.startswith("."):
        return target
    dots = len(target) - len(target.lstrip("."))
    rest = target[dots:]
    package_parts = module_name.split(".") if is_package else module_name.split(".")[:-1]
    up = dots - 1
    if up > len(package_parts):
        base: list[str] = []
    elif up == 0:
        base = package_parts
    else:
        base = package_parts[:-up]
    if rest:
        return ".".join([*base, rest]) if base else rest
    return ".".join(base)


def _matches_prefix(target: str, forbidden_prefixes: tuple[str, ...]) -> bool:
    return any(target == prefix or target.startswith(f"{prefix}.") for prefix in forbidden_prefixes)


def _dynamic_import_aliases(tree: ast.AST) -> tuple[set[str], set[str], set[str], set[str]]:
    """Collect module/function aliases for `importlib`, `import_module`, `builtins`, and `__import__`."""
    importlib_modules: set[str] = set()
    import_module_funcs: set[str] = set()
    builtins_modules: set[str] = {"builtins"}
    builtin_import_funcs: set[str] = {"__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "importlib":
                    importlib_modules.add(alias.asname or "importlib")
                elif alias.name == "builtins":
                    builtins_modules.add(alias.asname or "builtins")
        elif isinstance(node, ast.ImportFrom):
            if node.module == "importlib":
                for alias in node.names:
                    if alias.name == "import_module":
                        import_module_funcs.add(alias.asname or "import_module")
            elif node.module == "builtins":
                for alias in node.names:
                    if alias.name == "__import__":
                        builtin_import_funcs.add(alias.asname or "__import__")
    return importlib_modules, import_module_funcs, builtins_modules, builtin_import_funcs


def _extract_dynamic_import_calls(
    node: ast.Call,
    *,
    module_name: str,
    is_package: bool,
    importlib_modules: set[str],
    import_module_funcs: set[str],
    builtins_modules: set[str],
    builtin_import_funcs: set[str],
) -> list[tuple[str, str]]:
    """Return `[(resolved_target, display), ...]` for `importlib.import_module` or `__import__` calls."""
    callee: str | None = None
    is_builtin_import = False
    if isinstance(node.func, ast.Name):
        if node.func.id in builtin_import_funcs:
            callee = node.func.id
            is_builtin_import = True
        elif node.func.id in import_module_funcs:
            callee = node.func.id
    elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
        if node.func.value.id in importlib_modules and node.func.attr == "import_module":
            callee = f"{node.func.value.id}.import_module"
        elif node.func.value.id in builtins_modules and node.func.attr == "__import__":
            callee = f"{node.func.value.id}.__import__"
            is_builtin_import = True
    if callee is None:
        return []
    first = node.args[0] if node.args else next(
        (kw.value for kw in node.keywords if kw.arg == "name"),
        None,
    )
    if first is None:
        return [("<dynamic>", f"{callee}(<missing-name>)")]
    if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
        return [("<dynamic>", f"{callee}(<non-literal>)")]
    raw_target = first.value.strip()
    if raw_target.startswith("."):
        package_arg = node.args[1] if len(node.args) > 1 else next(
            (kw.value for kw in node.keywords if kw.arg == "package"),
            None,
        )
        if isinstance(package_arg, ast.Constant) and isinstance(package_arg.value, str):
            resolved = _resolve_relative_target(package_arg.value, True, raw_target)
        else:
            resolved = _resolve_relative_target(module_name, is_package, raw_target)
    else:
        resolved = raw_target
    results: list[tuple[str, str]] = [(resolved, f"{callee}({raw_target!r})")]
    if is_builtin_import:
        fromlist_arg = node.args[3] if len(node.args) > 3 else next(
            (kw.value for kw in node.keywords if kw.arg == "fromlist"),
            None,
        )
        if isinstance(fromlist_arg, (ast.Tuple, ast.List)):
            for elt in fromlist_arg.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str) and elt.value.strip():
                    sub = f"{resolved}.{elt.value.strip()}" if resolved else elt.value.strip()
                    results.append((sub, f"{callee}({raw_target!r}, fromlist=({elt.value!r},))"))
    return results


def collect_forbidden_imports_from_source(
    source: str,
    *,
    module_name: str,
    is_package: bool,
    forbidden_prefixes: tuple[str, ...],
) -> list[tuple[int, str]]:
    """Inspect all static & dynamic imports in source (including deferred and relative imports)."""
    tree = ast.parse(source, filename=module_name)
    importlib_modules, import_module_funcs, builtins_modules, builtin_import_funcs = _dynamic_import_aliases(tree)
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
        elif isinstance(node, ast.Call):
            for resolved_target, display in _extract_dynamic_import_calls(
                node,
                module_name=module_name,
                is_package=is_package,
                importlib_modules=importlib_modules,
                import_module_funcs=import_module_funcs,
                builtins_modules=builtins_modules,
                builtin_import_funcs=builtin_import_funcs,
            ):
                if resolved_target == "<dynamic>" or _matches_prefix(resolved_target, forbidden_prefixes):
                    violations.append((node.lineno, display))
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
    """Enforce allowlist-only ORM imports inside `app.ai.harness` (no whole-module or business-table imports)."""
    tree = ast.parse(source, filename=module_name)
    importlib_modules, import_module_funcs, builtins_modules, builtin_import_funcs = _dynamic_import_aliases(tree)
    violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _matches_prefix(alias.name, ("app.models",)):
                    violations.append((node.lineno, f"import {alias.name}"))
        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_import_from(module_name, is_package, node)
            if resolved in {"app.models", "app.models.domain"}:
                for alias in node.names:
                    if alias.name == "*" or alias.name not in AI_HARNESS_ALLOWED_ORM_MODELS:
                        violations.append((node.lineno, f"from {resolved} import {alias.name}"))
            elif _matches_prefix(resolved, ("app.models",)):
                for alias in node.names:
                    violations.append((node.lineno, f"from {resolved} import {alias.name}"))
            else:
                for alias in node.names:
                    candidate = f"{resolved}.{alias.name}" if resolved else alias.name
                    if _matches_prefix(candidate, ("app.models",)):
                        violations.append((node.lineno, f"from {resolved or '.'} import {alias.name}"))
        elif isinstance(node, ast.Call):
            for resolved_target, display in _extract_dynamic_import_calls(
                node,
                module_name=module_name,
                is_package=is_package,
                importlib_modules=importlib_modules,
                import_module_funcs=import_module_funcs,
                builtins_modules=builtins_modules,
                builtin_import_funcs=builtin_import_funcs,
            ):
                if resolved_target == "<dynamic>" or _matches_prefix(resolved_target, ("app.models",)):
                    violations.append((node.lineno, display))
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


def test_ast_guard_detects_top_level_deferred_relative_and_dynamic_violations() -> None:
    sample = """
import importlib
import builtins as bi
from importlib import import_module as load_mod
from ...ai.errors import AIConflictError
from ... import ai
from ..ai_operations.common import assert_row_version_matches
import app.ai.runtime.provider

def deferred():
    from app.services.ai_operations.common import parse_expected_row_version
    importlib.import_module("app.ai.errors")
    importlib.import_module(name="app.ai.errors")
    load_mod("...ai.errors", __package__)
    __import__("app.ai.runtime.provider")
    __import__("app", fromlist=("ai",))
    bi.__import__(name="app.ai.errors")
    return parse_expected_row_version
"""
    hits = collect_forbidden_imports_from_source(
        sample,
        module_name="app.services.ai_contracts.sample",
        is_package=False,
        forbidden_prefixes=("app.ai", "app.services.ai_operations"),
    )
    assert hits == [
        (5, "from app.ai.errors import AIConflictError"),
        (6, "from app import ai"),
        (7, "from app.services.ai_operations.common import assert_row_version_matches"),
        (8, "import app.ai.runtime.provider"),
        (11, "from app.services.ai_operations.common import parse_expected_row_version"),
        (12, "importlib.import_module('app.ai.errors')"),
        (13, "importlib.import_module('app.ai.errors')"),
        (14, "load_mod('...ai.errors')"),
        (15, "__import__('app.ai.runtime.provider')"),
        (16, "__import__('app', fromlist=('ai',))"),
        (17, "bi.__import__('app.ai.errors')"),
    ]


def test_ast_harness_guard_blocks_module_aliases_unlisted_business_tables_and_dynamic_imports() -> None:
    sample = """
import importlib
import app.models.domain as domain
from ...models import domain as rel_domain
from app import models
from app.models import AIAgentRun
from app.models.domain import AIAgentRun, AIRunTapeEntry, Food, InventoryOperationLine, MealLogRecordOperation, MediaAsset
from app.models.auth import AuthSession
importlib.import_module(name="app.models.domain")
"""
    hits = collect_harness_business_orm_violations_from_source(
        sample,
        module_name="app.ai.harness.engine",
        is_package=False,
    )
    assert hits == [
        (3, "import app.models.domain"),
        (4, "from app.models import domain"),
        (5, "from app import models"),
        (7, "from app.models.domain import Food"),
        (7, "from app.models.domain import InventoryOperationLine"),
        (7, "from app.models.domain import MealLogRecordOperation"),
        (7, "from app.models.domain import MediaAsset"),
        (8, "from app.models.auth import AuthSession"),
        (9, "importlib.import_module('app.models.domain')"),
    ]


def test_ai_contracts_reexports_preserve_class_and_lock_identity() -> None:
    from app.ai.images import generation as ai_image_generation
    from app.ai.workflows.runner_support import human_input_resume_claim as ai_resume_claim
    from app.services.ai_contracts import image_requests as contract_image_requests
    from app.services.ai_contracts import locks as contract_locks
    from app.services.ai_contracts import resume_claims as contract_resume_claims

    retired_shims = (
        APP_DIR / "ai" / "draft_contracts.py",
        APP_DIR / "ai" / "errors.py",
        APP_DIR / "ai" / "tools" / "draft_validation.py",
        APP_DIR / "ai" / "workflows" / "conversation_access.py",
        APP_DIR / "ai" / "workflows" / "runner_support" / "run_status.py",
        APP_DIR / "ai" / "workflows" / "runner_support" / "timeline_reducer.py",
        APP_DIR / "ai" / "workflows" / "runner_support" / "timeline_types.py",
        APP_DIR / "services" / "ai_operations" / "common.py",
        APP_DIR / "services" / "ai_operations" / "status.py",
    )
    for shim_path in retired_shims:
        assert not shim_path.exists(), f"Retired pure re-export shim must stay deleted: {shim_path}"

    assert ai_image_generation.ImageGenerationRequest is contract_image_requests.ImageGenerationRequest
    assert ai_resume_claim.StreamResumeClaim is contract_resume_claims.StreamResumeClaim
    from app.services.ai_operations import execution_lease

    sqlite_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    with Session(sqlite_engine) as db:
        assert execution_lease.shared_sqlite_lock(db) is contract_locks.SHARED_SQLITE_WRITE_LOCK


def test_skill_script_sandbox_is_completely_removed() -> None:
    ai_dir = APP_DIR / "ai"
    assert not (ai_dir / "skills" / "scripts.py").exists()
    assert not (ai_dir / "skills" / "script_worker.py").exists()

    for skill_yaml in sorted((ai_dir / "skills" / "catalog").glob("*/skill.yaml")):
        raw = skill_yaml.read_text(encoding="utf-8")
        assert "script_files" not in raw, f"Retired script_files found in {skill_yaml}"

    for py_path in _python_files(ai_dir):
        if py_path == ai_dir / "skills" / "loader.py":
            continue
        source = py_path.read_text(encoding="utf-8")
        assert "SkillScriptExecutor" not in source, f"SkillScriptExecutor leaked in {py_path}"
        assert "SkillScriptCatalog" not in source, f"SkillScriptCatalog leaked in {py_path}"
        assert "script_files" not in source, f"script_files leaked in {py_path}"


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


def test_ai_contracts_cold_import_does_not_load_ai_or_ai_operations() -> None:
    contracts_dir = APP_DIR / "services" / "ai_contracts"
    modules = [_module_name_for_path(path) for path in _python_files(contracts_dir)]
    assert modules, "expected modules under app/services/ai_contracts"
    env = {**os.environ, "PYTHONPATH": str(BACKEND_DIR), "PYTHONDONTWRITEBYTECODE": "1"}
    script = f"""
import importlib, sys
for mod in {modules!r}:
    importlib.import_module(mod)
forbidden = sorted(
    name
    for name in sys.modules
    if name == "app.ai"
    or name.startswith("app.ai.")
    or name == "app.services.ai_operations"
    or name.startswith("app.services.ai_operations.")
    or name == "app.services.ai_auto_execution"
    or name.startswith("app.services.ai_auto_execution.")
    or name == "app.services.ai_revert"
    or name.startswith("app.services.ai_revert.")
)
assert forbidden == [], f"Transitive forbidden modules loaded: {{forbidden}}"
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"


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


def test_no_langgraph_or_legacy_checkpoint_references_in_backend_app() -> None:
    """Permanent CI Guard #2 (Spec §11 / PR-H1-06): zero LangGraph/LangChain/Blob checkpoint refs."""
    app_files = _python_files(APP_DIR)
    import_violations = collect_forbidden_imports(
        app_files,
        forbidden_prefixes=("langgraph", "langchain", "langchain_core", "langchain_openai"),
    )
    assert import_violations == [], "Forbidden LangGraph/LangChain imports:\n" + "\n".join(import_violations)

    forbidden_tokens = (
        "langgraph",
        "langchain",
        "AIGraphCheckpoint",
        "AIGraphWrite",
        "ai_graph_checkpoints",
        "ai_graph_writes",
        "SQLAlchemyCheckpointSaver",
    )
    token_violations: list[str] = []
    for path in app_files:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(BACKEND_DIR)
        for lineno, line in enumerate(text.splitlines(), start=1):
            lowered = line.lower()
            for token in forbidden_tokens:
                if token.lower() in lowered:
                    token_violations.append(f"{rel}:{lineno}: contains forbidden token {token!r}")
    assert token_violations == [], "Forbidden legacy checkpoint/LangGraph references:\n" + "\n".join(token_violations)

    req_path = BACKEND_DIR / "requirements.txt"
    req_lines = [
        line.strip()
        for line in req_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    bad_reqs = [
        line
        for line in req_lines
        if any(pkg in line.lower() for pkg in ("langgraph", "langchain"))
    ]
    assert bad_reqs == [], f"Forbidden dependencies still present in requirements.txt: {bad_reqs}"


def test_no_legacy_ai_debt_regression_in_code_or_skills() -> None:
    """Permanent CI Guard #3 (Spec §11 / PR-H1-06): zero legacy continuation/v2/feature-flag debt."""
    forbidden_code_tokens = (
        "afterApproval",
        "draft_after_approval",
        "resume_after_approval",
        "to_catalog_record",
        "AI_HARNESS_ENGINE",
    )
    code_violations: list[str] = []
    for path in _python_files(APP_DIR):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(BACKEND_DIR)
        for lineno, line in enumerate(text.splitlines(), start=1):
            for token in forbidden_code_tokens:
                if token in line:
                    code_violations.append(f"{rel}:{lineno}: contains legacy debt token {token!r}")
    assert code_violations == [], "Legacy AI debt found in backend/app:\n" + "\n".join(code_violations)

    import yaml

    skills_dir = APP_DIR / "ai" / "skills"
    skill_violations: list[str] = []
    skill_files = sorted(
        {
            *skills_dir.rglob("*.md"),
            *skills_dir.rglob("skill.yaml"),
        }
    )
    for path in skill_files:
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(BACKEND_DIR)
        for lineno, line in enumerate(text.splitlines(), start=1):
            for token in forbidden_code_tokens:
                if token in line:
                    skill_violations.append(f"{rel}:{lineno}: contains legacy token {token!r}")
        if path.name == "skill.yaml":
            parsed = yaml.safe_load(text)
            if isinstance(parsed, dict) and str(parsed.get("version") or "").strip() == "2":
                skill_violations.append(f"{rel}: contains legacy Skill v2 version")
        elif path.name == "SKILL.md" and text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                parsed = yaml.safe_load(parts[1])
                if isinstance(parsed, dict) and str(parsed.get("version") or "").strip() == "2":
                    skill_violations.append(f"{rel}: contains legacy Skill v2 version in frontmatter")
    assert skill_violations == [], "Legacy AI debt found in skill files:\n" + "\n".join(skill_violations)


def test_meal_log_skill_exposes_meal_plan_read_tools_and_followup_contract() -> None:
    registry = build_workspace_skill_registry()
    manifest = registry.get("meal_log").manifest
    assert "meal_plan" in manifest.context_policy
    assert "meal_plan.read_existing" in manifest.tools
    assert "meal_plan.read_by_id" not in manifest.tools
    assert "meal_plan.read_existing" in manifest.completion_policy.followup_required_tools

    # When both meal_plan and meal_log are active (e.g. "安排并记录"), shared read tools
    # must not prematurely push the model to emit a meal_log draft before meal_plan settles.
    manager = SkillInjectionManager(registry)
    fake_context = SimpleNamespace(tool_executor=SimpleNamespace(registry=build_workspace_tool_registry()))
    tool_defs = manager.tool_definitions(
        ["meal_plan", "meal_log"],
        fake_context,  # type: ignore[arg-type]
        MAIN_WORKSPACE_PROFILE.capability_policy,
    )
    definitions = {definition.name: definition for definition in tool_defs}
    assert "生成 meal_log 草稿" not in definitions["meal_plan.read_existing"].followup_hint
    assert "摘要" in definitions["meal_plan.read_existing"].followup_hint


def test_meal_plan_read_existing_supports_historical_plan_date_and_ids_for_meal_log() -> None:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    fixed_today = date(2026, 12, 2)
    yesterday = fixed_today - timedelta(days=1)

    with Session(engine) as db:
        family = Family(id="family-hist", name="测试家庭")
        user = User(id="user-hist", username="hist_user", display_name="小厨", email="hist@example.com")
        food = Food(
            id="food-hist",
            family_id=family.id,
            name="番茄炒蛋",
            type=FoodType.READY_MADE,
            category="家常菜",
        )
        past_plan = FoodPlanItem(
            id="plan-yesterday",
            family_id=family.id,
            food_id=food.id,
            plan_date=yesterday,
            meal_type=MealType.DINNER,
            status="planned",
        )
        today_plan = FoodPlanItem(
            id="plan-today",
            family_id=family.id,
            food_id=food.id,
            plan_date=fixed_today,
            meal_type=MealType.DINNER,
            status="planned",
        )
        db.add_all([family, user, food, past_plan, today_plan])
        db.commit()
        past_plan.note = "少放油"
        db.commit()

        ctx = ToolContext(
            db=db,
            family_id=family.id,
            user_id=user.id,
            conversation_id="conv-hist",
            run_id="run-hist",
        )
        with patch("app.ai.tools.catalog.meal_plan.today_for_family", return_value=fixed_today):
            default_res = meal_plan_read_existing(ctx, {})
            by_date_res = meal_plan_read_existing(ctx, {"planDate": yesterday.isoformat(), "mealType": "dinner"})
            by_id_res = meal_plan_read_existing(ctx, {"ids": ["plan-yesterday"]})
            with patch(
                "app.ai.tools.catalog.meal_plan.hybrid_search",
                return_value=SimpleNamespace(items=[]),
            ):
                by_date_and_query_res = meal_plan_read_existing(
                    ctx,
                    {"planDate": yesterday.isoformat(), "query": "番茄炒蛋", "limit": 1},
                )

        assert [item["id"] for item in default_res["items"]] == ["plan-today"]
        assert [item["id"] for item in by_date_res["items"]] == ["plan-yesterday"]
        assert by_date_res["items"][0]["rowVersion"] == 2
        assert [item["id"] for item in by_id_res["items"]] == ["plan-yesterday"]
        assert [item["id"] for item in by_date_and_query_res["items"]] == ["plan-yesterday"]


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

    assert "安排外卖晚餐" in meal_plan.route_hints
    assert "外卖安排" in meal_plan.route_hints
    assert "把棒约翰意面安排为今天晚餐" in meal_plan.routing.include_examples
    assert "把这个外卖安排为今天晚餐并记录已吃" in meal_plan.routing.include_examples
    assert any(rule.get("with") == "food_profile" and rule.get("route_to") == "food_profile" for rule in meal_plan.routing.conflict_rules)

    profile = profile_with_skill_route_hints(MAIN_WORKSPACE_PROFILE, registry)
    for hint in ("安排外卖晚餐", "外卖安排"):
        assert profile.initial_skill_keys_for(quick_task=hint, subject=None) == ["meal_plan"]
        assert profile.initial_skill_keys_for(quick_task=None, subject={"extra": {"routeHint": hint}}) == ["meal_plan"]


def test_legacy_second_tool_loop_module_is_deleted() -> None:
    """PR 7a invariant: AgentLoopEngine + SingleTurnModelProvider is the single tool-loop track."""
    assert not (APP_DIR / "ai" / "runtime" / "tool_loop.py").exists()


def test_ai_router_composite_preserves_all_33_endpoints_and_single_ai_tag() -> None:
    """PR 7c invariant: splitting api/ai.py into domain sub-routers preserves exact routes and tags."""
    from fastapi import FastAPI
    from app.api.ai import router as ai_router

    app = FastAPI()
    app.include_router(ai_router)
    openapi = app.openapi()
    actual = {
        (method.upper(), path)
        for path, methods in openapi["paths"].items()
        for method in methods
    }
    expected = {
        ("GET", "/api/ai/status"),
        ("GET", "/api/ai/registry"),
        ("GET", "/api/ai/quality-metrics"),
        ("GET", "/api/ai/conversations"),
        ("PATCH", "/api/ai/conversations/{conversation_id}/visibility"),
        ("PATCH", "/api/ai/conversations/{conversation_id}/thinking-tier"),
        ("DELETE", "/api/ai/conversations/{conversation_id}"),
        ("GET", "/api/ai/conversations/{conversation_id}/messages"),
        ("GET", "/api/ai/conversations/{conversation_id}/events"),
        ("GET", "/api/ai/conversations/{conversation_id}/events/stream"),
        ("POST", "/api/ai/messages/{message_id}/recommendation-selection"),
        ("POST", "/api/ai/messages/{message_id}/inventory-operation-draft"),
        ("POST", "/api/ai/chat"),
        ("POST", "/api/ai/chat/stream"),
        ("POST", "/api/ai/runs/{run_id}/cancel"),
        ("POST", "/api/ai/runs/{run_id}/steer"),
        ("GET", "/api/ai/runs/{run_id}/cancellation"),
        ("POST", "/api/ai/runs/{run_id}/retry"),
        ("POST", "/api/ai/runs/{run_id}/retry/stream"),
        ("POST", "/api/ai/messages/{message_id}/parts/{part_id}/regenerate"),
        ("POST", "/api/ai/recipes/draft"),
        ("GET", "/api/ai/conversations/{conversation_id}/approvals/pending"),
        ("POST", "/api/ai/conversations/{conversation_id}/approvals/{approval_id}/decision"),
        ("POST", "/api/ai/conversations/{conversation_id}/human-input/{request_id}/response"),
        ("POST", "/api/ai/conversations/{conversation_id}/human-input/{request_id}/response/stream"),
        ("POST", "/api/ai/conversations/{conversation_id}/approvals/{approval_id}/decision/stream"),
        ("POST", "/api/ai/changesets/{changeset_id}/revert"),
        ("GET", "/api/ai/runs/{run_id}/events"),
        ("GET", "/api/ai/runs/{run_id}/trace"),
        ("GET", "/api/ai/runs/{run_id}/trace/tree"),
        ("GET", "/api/ai/runs/{run_id}/trace/otel"),
        ("GET", "/api/ai/runs/{run_id}/llm-exchanges"),
        ("GET", "/api/ai/runs/{run_id}/llm-exchanges/{exchange_id}"),
    }
    assert actual == expected
    for path, methods in openapi["paths"].items():
        for method, spec in methods.items():
            assert spec.get("tags") == ["ai"], f"{method.upper()} {path} has unexpected tags: {spec.get('tags')}"


def test_pr7c_split_modules_resolve_type_hints_cleanly() -> None:
    """PR 7c invariant: every split module resolves all runtime type hints without NameError."""
    import importlib
    import inspect
    import typing

    module_names = (
        "app.api.ai_common",
        "app.api.ai_conversations",
        "app.api.ai_runs_stream",
        "app.api.ai_approvals",
        "app.api.ai_observability",
        "app.api.ai",
        "app.ai.harness.workspace_state_machine",
        "app.ai.harness.workspace_streaming",
        "app.ai.harness.workspace_resumes",
        "app.ai.harness.workspace_runner",
        "app.ai.runtime.single_turn_base",
        "app.ai.runtime.single_turn_chat",
        "app.ai.runtime.single_turn_responses",
        "app.ai.runtime.single_turn",
        "app.ai.workflows.orchestrator.loop_bridge",
        "app.ai.workflows.orchestrator.agent",
        "app.services.ai_timeline",
    )
    errors: list[str] = []
    for mod_name in module_names:
        mod = importlib.import_module(mod_name)
        for name, obj in vars(mod).items():
            if getattr(obj, "__module__", None) != mod_name:
                continue
            if inspect.isfunction(obj):
                try:
                    typing.get_type_hints(obj)
                except Exception as exc:  # pragma: no cover - diagnostic path
                    errors.append(f"{mod_name}.{name}: {type(exc).__name__}: {exc}")
            elif inspect.isclass(obj):
                for member_name, member in vars(obj).items():
                    fn = member.__func__ if isinstance(member, (staticmethod, classmethod)) else member
                    if inspect.isfunction(fn) and getattr(fn, "__module__", None) == mod_name:
                        try:
                            typing.get_type_hints(fn)
                        except Exception as exc:  # pragma: no cover - diagnostic path
                            errors.append(f"{mod_name}.{name}.{member_name}: {type(exc).__name__}: {exc}")
    assert errors == [], "Unresolved type hints in PR 7c modules:\n" + "\n".join(errors)
