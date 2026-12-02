# PR-H1-02 Implementation Plan: Establish `services/ai_contracts/`, Sever Reverse `services → app.ai` Imports, AST Boundary Guard & Skill Contract Repairs

> **Source Spec**: `docs/superpowers/specs/2026-12-02-culina-agent-harness-v2-design.md` (§2.1, §2.2, §2.3, §11) and `docs/plans/2026-11-30-system-architecture-overhaul-plan.md` (M3-02, M3-03).
> **Target Branch**: `feature/pr-h1-02-ai-contracts-and-boundaries` (branched from `origin/main` `7d412e22`).
> **Execution Rule**: Single-track direct cutover, zero dual-path flags, zero reverse imports from `services/ai_operations` / `services/ai_auto_execution` / `services/ai_revert` / `services/ai_contracts` / `services/ai_timeline` / `services/ai_client_projection` / `services/ai_image_enqueue` into `app.ai`.

---

## 1. Current State & Exact Inventory

AST scan of `backend/app/services/` on `origin/main` (`7d412e22`) shows **34 reverse import statements** inside `backend/app/services/ai_operations/` plus **10 additional reverse imports** across `ai_timeline.py`, `ai_client_projection.py`, `media_access_projection.py`, and `family_model_settings/probe_contracts.py`:

| Target in `app.ai` | Callers in `app.services` | Count | Destination in `PR-H1-02` |
| --- | --- | :---: | --- |
| `app.ai.errors` | `ai_operations/{approval_decisions,commit_coordinator,common,execution_lease,foods,ingredients,inventory,meal_logs,meal_plans,recipe_cook,recipes,routing,shopping}.py` | 14 | `app.services.ai_contracts.errors` (re-exported by `app.ai.errors`) |
| `app.ai.draft_contracts` | `ai_operations/recipe_cook.py`, `services/ai_client_projection.py` | 2 | `app.services.ai_contracts.draft_contracts` (re-exported by `app.ai.draft_contracts`) |
| `app.ai.workflows.runner_support.run_status` | `ai_operations/{run_cancellation,run_recovery}.py` | 2 | `app.services.ai_contracts.run_status` (re-exported by `runner_support.run_status`) |
| `app.ai.workflows.runner_support.attachments` | `ai_operations/draft_specs/{planning,profiles,recipes}.py` | 3 | `app.services.ai_contracts.attachments` (`validate_submitted_attachment_subset`, re-exported by `runner_support.attachments`) |
| `app.ai.workflows.runner_support.human_input_resume` | `ai_operations/run_cancellation.py` | 1 | `app.services.ai_contracts.human_input` (pure payload/part/artifact helpers, re-exported by `runner_support.human_input_resume`) |
| `app.ai.workflows.runner_support.human_input_resume_claim` | `ai_operations/{run_cancellation,run_recovery}.py` | 2 | `app.services.ai_contracts.resume_claims` (pure constants/dataclass/inspection/matching/`clear_stream_resume_claim`, re-exported by `runner_support.human_input_resume_claim`) |
| `app.ai.workflows.conversation_access` | `ai_operations/run_cancellation.py` | 1 | `app.services.ai_contracts.access` (re-exported by `app.ai.workflows.conversation_access`) |
| `app.ai.workflows.checkpoint._SQLITE_CHECKPOINT_LOCK` | `ai_operations/execution_lease.py`, `services/media_access_projection.py` | 2 | `app.services.ai_contracts.locks.SHARED_SQLITE_WRITE_LOCK` (same `RLock` instance aliased as `_SQLITE_CHECKPOINT_LOCK` in `checkpoint.py`) |
| `app.ai.workflows.checkpoint.SQLAlchemyCheckpointSaver.delete_thread` | `ai_operations/{conversation_cleanup,run_cancellation}.py` | 2 | `app.services.ai_operations.checkpoint_cleanup.delete_graph_checkpoints_for_thread` (delegated to by `SQLAlchemyCheckpointSaver.delete_thread` until `PR-H1-06` removes both) |
| `app.ai.tools.draft_validation` | `ai_operations/draft_specs/{inventory,planning,profiles,recipes}.py` | 4 | `app.services.ai_contracts.draft_validation` (zero `app.ai` / `ai_operations` imports; `extract_supplied_row_version` moved to `ai_contracts.occ`; re-exported by `app.ai.tools.draft_validation`) |
| `app.ai.tools.catalog.{common,inventory}` (`entity_media_map`, `inventory_record`, `inventory_state_record`) | `ai_operations/inventory.py` | 2 | `app.services.ai_contracts.inventory_projections` (re-exported by `catalog/common.py`; thin wrapper in `catalog/inventory.py` preserving `today_for_family` patch hook) |
| `app.ai.images.generation` (`ImageGenerationRequest`, `STANDARD_IMAGE_SIZE`, `_format_openai_size`) | `ai_operations/image_jobs.py`, `family_model_settings/probe_contracts.py` | 2 | `app.services.ai_contracts.image_requests` (re-exported by `app.ai.images.generation`) |
| `app.ai.images.jobs.enqueue_image_generation` | `ai_operations/image_jobs.py` | 1 | `app.services.ai_image_enqueue.enqueue_image_generation` (wrapped by `app.ai.images.jobs.enqueue_image_generation` preserving `FamilyModelConfigurationResolver` patch hook) |
| `app.ai.workflows.runner_support.{timeline_types,timeline_reducer}` | `services/ai_timeline.py` (7 deferred imports) | 7 | `app.services.ai_contracts.timeline` (re-exported by `runner_support.{timeline_types,timeline_reducer}`) |

### Skill Contract Fissures to Repair
1. **`meal-record` (`meal_log`) missing meal-plan read tools**:
   - `meal-record/SKILL.md` requires binding real `planItemId` and `expectedPlanItemRowVersion` from tool results, yet `meal-record/skill.yaml` omitted `meal_plan.read_existing` and `meal_plan.read_by_id` (and `meal_plan` in `context_policy`).
   - Fix: add `meal_plan` to `context_policy`, add `meal_plan.read_existing` and `meal_plan.read_by_id` to `allowed_tools` and `completion_policy.followup_required_tools`, and clarify in `meal-record/SKILL.md` that models read plans via those tools instead of guessing from text.
2. **`food-profile` vs `meal-planning` routing conflict on takeout dinner planning**:
   - `food-profile/skill.yaml` claimed `route_hints: [安排外卖晚餐, 外卖安排]` and `include_examples: [把棒约翰意面安排为今天晚餐, 把这个外卖安排为今天晚餐并记录已吃]`, directly conflicting with `meal_plan`, even though the real runtime flow routes takeout dinner planning to `meal_plan` first (and only hands off via `missing_food` / `meal_missing_food.v1` to `food_profile` when the Food does not exist).
   - Fix: move takeout dinner planning route hints and examples cleanly to `meal-planning/skill.yaml`, add a clear conflict rule in `meal-planning/skill.yaml` for pure food-catalog maintenance (`route_to: food_profile`), keep `food_profile`'s `plan_after_create` (`food_to_meal_plan.v1`) handoff strictly for explicit "create Food then plan" requests, and align `food-profile/SKILL.md` + `test_skill_loader.py` + `test_skill_contract_v3.py`.

---

## 2. Target Package Layout (`backend/app/services/ai_contracts/`)

```text
backend/app/services/ai_contracts/
├── __init__.py                 # Public re-exports of core contract symbols
├── access.py                   # ConversationCapability & AI conversation/message/run access guards
├── attachments.py              # validate_submitted_attachment_subset
├── draft_contracts.py          # RECIPE_COOK_V1/V2, DraftContractCapabilities, ClientContractUpgradeRequired
├── draft_validation.py         # Canonical draft normalizers (0 imports from app.ai or ai_operations)
├── errors.py                   # AIConflictError, AIExecutionCancelled, AutoExecutionBlockRequired, etc.
├── human_input.py              # Pure human-input payload/part/artifact/selection helpers
├── image_requests.py           # ImageGenerationRequest, STANDARD_IMAGE_SIZE, ENTITY_SIZES_BY_MODE, format_openai_size, normalize_image_generation_request, request_to_payload
├── inventory_projections.py    # decimal_text, row_version_int, entity_media_map, first_entity_media, inventory_record, inventory_state_record
├── locks.py                    # SHARED_SQLITE_WRITE_LOCK (single shared RLock for SQLite StaticPool)
├── occ.py                      # extract_supplied_row_version, parse_expected_row_version, assert_row_version_matches, is_database_lock_conflict
├── resume_claims.py            # STREAM_RESUME_CLAIM_* constants, StreamResumeClaim, inspection/matching/clear helpers
├── run_status.py               # Run status constants and ACTIVE/TERMINAL/WAITING sets
└── timeline.py                 # TimelineEvent, ConversationSnapshot, TimelineIntegrityError, reduce_message_snapshot
```

Additional helper modules outside `ai_contracts/` (preserving `ai_contracts/` purity from `ai_operations` & provider resolvers):
- `backend/app/services/ai_image_enqueue.py`: `enqueue_image_generation` (DB enqueue using `FamilyModelConfigurationResolver` & `ai_contracts.image_requests.request_to_payload`).
- `backend/app/services/ai_operations/checkpoint_cleanup.py`: `delete_graph_checkpoints_for_thread` (temporary LangGraph cleanup helper using `SHARED_SQLITE_WRITE_LOCK`; removed in `PR-H1-06`).

---

## 3. Critical Invariants & Patch-Hook Preservation

1. **Class & Lock Identity**:
   - `app.ai.errors.AIConflictError is app.services.ai_contracts.errors.AIConflictError` (all 8 exception classes are identical references, never subclasses/duplicates).
   - `app.ai.workflows.checkpoint._SQLITE_CHECKPOINT_LOCK is app.services.ai_contracts.locks.SHARED_SQLITE_WRITE_LOCK` (exact same `RLock` instance shared across `checkpoint.py`, `execution_lease.py`, `checkpoint_cleanup.py`, and `media_access_projection.py`).
2. **Test Patch-Hook Compatibility**:
   - `app.ai.images.jobs.enqueue_image_generation` resolves `resolver or FamilyModelConfigurationResolver(db)` inside `app.ai.images.jobs` before delegating to `app.services.ai_image_enqueue.enqueue_image_generation`, preserving tests patching `"app.ai.images.jobs.FamilyModelConfigurationResolver"`.
   - `app.ai.tools.catalog.inventory.inventory_record` and `inventory_state_record` resolve `today=today or today_for_family(...)` inside `app.ai.tools.catalog.inventory` before delegating to `app.services.ai_contracts.inventory_projections`, preserving tests patching `"app.ai.tools.catalog.inventory.today_for_family"`.
   - `backend/app/ai/evals/benchmark_fixture.py` and `backend/tests/ai_infra/_support.py` update their `today_for_family` patch target from `"app.ai.tools.draft_validation.today_for_family"` to `"app.services.ai_contracts.draft_validation.today_for_family"` (and keep `app.ai.tools.draft_validation` re-exporting all public symbols cleanly).
3. **AST Layer-Boundary Guard (`backend/tests/ai_infra/test_layer_boundaries.py`)**:
   - Parses every `.py` file under checked packages using `ast.parse`, inspecting `ast.Import` and `ast.ImportFrom` at ALL nesting depths (top-level, function-local deferred imports, `if TYPE_CHECKING:` blocks) AND resolving relative imports (`node.level > 0`) to canonical dotted module paths.
   - Enforces Spec §2.2 Rule 1:
     - `app.services.ai_contracts` MUST NOT import `app.ai`, `app.services.ai_operations`, `app.services.ai_auto_execution`, or `app.services.ai_revert`.
     - `app.services.ai_operations`, `app.services.ai_auto_execution`, `app.services.ai_revert`, `app.services.ai_timeline`, `app.services.ai_client_projection`, and `app.services.ai_image_enqueue` MUST NOT import `app.ai`.
     - `app.ai.harness` MUST NOT import business domain ORM models (`Food`, `Ingredient`, `Recipe`, `RecipeIngredient`, `RecipeStep`, `FoodPlanItem`, `MealLog`, `MealLogFood`, `ShoppingListItem`, `InventoryItem`, `InventoryOperation`, `IngredientInventoryState`, `RecipeCookLog`, `Family`, `FamilyDietProfile`, `Membership`, `User`) from `app.models` or `app.models.domain`.
   - Includes unit tests verifying the AST scanner rejects top-level imports, deferred function-body imports, and relative imports that cross forbidden boundaries.

---

## 4. TDD Task Breakdown

1. **Task 1 (Red)**: Create `backend/tests/ai_infra/test_layer_boundaries.py` with full AST boundary enforcement + AST helper self-tests + Skill contract fissure assertions (`meal_log` meal-plan read tools & `food_profile`/`meal_plan` takeout routing ownership). Run pytest to confirm the expected failures (34+ reverse imports + 2 skill contract failures).
2. **Task 2 (Green — Core Contracts)**: Create `backend/app/services/ai_contracts/` modules (`errors.py`, `draft_contracts.py`, `run_status.py`, `occ.py`, `attachments.py`, `human_input.py`, `resume_claims.py`, `timeline.py`, `locks.py`, `image_requests.py`, `access.py`, `inventory_projections.py`, `draft_validation.py`, `__init__.py`), plus `backend/app/services/ai_image_enqueue.py` and `backend/app/services/ai_operations/checkpoint_cleanup.py`.
3. **Task 3 (Green — Re-exports & Sever Reverse Imports)**:
   - Convert `app/ai/errors.py`, `app/ai/draft_contracts.py`, `app/ai/workflows/conversation_access.py`, `app/ai/workflows/runner_support/{run_status,timeline_types,timeline_reducer}.py`, `app/ai/tools/draft_validation.py` into thin re-exports (and update `runner_support/{attachments,human_input_resume,human_input_resume_claim}.py`, `checkpoint.py`, `images/{generation,jobs}.py`, `tools/catalog/{common,inventory}.py`).
   - Update all 34 imports across `backend/app/services/ai_operations/*` plus `ai_timeline.py`, `ai_client_projection.py`, `media_access_projection.py`, `family_model_settings/probe_contracts.py`.
   - Update `benchmark_fixture.py` and `tests/ai_infra/_support.py` for `app.services.ai_contracts.draft_validation.today_for_family`.
4. **Task 4 (Green — Skill Contract Fissures & Docs)**:
   - Update `backend/app/ai/skills/catalog/meal-record/{skill.yaml,SKILL.md}`.
   - Update `backend/app/ai/skills/catalog/food-profile/{skill.yaml,SKILL.md}` and `meal-planning/{skill.yaml,SKILL.md}`.
   - Update `backend/tests/ai_infra/test_skill_loader.py` and add regression tests in `backend/tests/ai_infra/test_skill_contract_v3.py`.
   - Document `backend/app/services/ai_contracts/` and strict one-way layering in `docs/ai-assistant-standards.md`.
5. **Task 5 (Verify)**: Run:
   - `pytest tests/ai_infra/test_layer_boundaries.py tests/ai_infra/test_skill_loader.py tests/ai_infra/test_skill_contract_v3.py`
   - `python scripts/run_ci_test_group.py ai`
   - `pytest tests/media/test_ai_image_job_api.py tests/media/test_media_security.py tests/family_model_settings/test_family_image_runtime.py tests/inventory/test_m2_01_inventory_unification_migration.py`
   - `pytest tests/ai_evals/` + `CULINA_AI_EVAL_REPORT_PATH=/tmp/pr-h1-02-eval.json pytest tests/ai_evals/test_eval_dataset.py` + `python scripts/check_ai_skill_eval_report.py /tmp/pr-h1-02-eval.json`
   - `python scripts/run_ai_harness_benchmark.py --mode dry-run --output /tmp/pr-h1-02-bench.json`
   - `python -m compileall -q app tests`
   - `git diff --check`
