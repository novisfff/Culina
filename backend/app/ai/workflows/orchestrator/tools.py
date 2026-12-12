from __future__ import annotations

import hashlib
import logging
from typing import Any

from sqlalchemy.orm import Session

from app.services.ai_contracts.errors import ApprovalRequired, ToolBudgetHardStop, ToolExecutionError
from app.ai.observability import error_codes
from app.ai.runtime.tooling import build_model_tool_parameters
from app.ai.skills.base import SkillContext
from app.ai.tools.argument_repair import repair_mode_for_side_effect, repair_tool_arguments
from app.ai.tools.base import ToolDefinition, ToolResult
from app.ai.tools.progress_facts import verifiable_tool_progress_message
from app.ai.workflows.orchestrator.context_assembler import visible_tools
from app.ai.workflows.orchestrator.draft_capture import (
    capture_draft_output,
    enforce_single_draft_per_call,
    prepare_tool_payload,
    should_stage_in_changeset,
)
from app.ai.workflows.orchestrator.human_input import raise_human_input_request, repeated_human_input_output
from app.ai.workflows.orchestrator.progress import preview_tool_call_progress
from app.ai.workflows.orchestrator.skill_runtime import execute_skill_injection
from app.ai.workflows.orchestrator.skill_injection import (
    DEFAULT_ORCHESTRATOR_BASE_TOOL_NAMES,
    SkillInjectionBundle,
    SkillInjectionManager,
)
from app.ai.workflows.orchestrator.state import OrchestratorRunState
from app.ai.workflows.orchestrator.tool_budget import evaluate_tool_budget
from app.ai.workflows.orchestrator.tool_outputs import capture_tool_contract_metadata
from app.ai.workflows.runner_support.message_parts import plan_progress_message_part
from app.ai.workflows.runner_support.run_summary import (
    record_continuation_started,
    record_continuation_rejected,
    record_draft_validation,
    record_invalid_identity_rejected,
    next_draft_validation_attempt,
    record_route_selection,
    record_tool_budget_exhausted,
)
from app.core.utils import create_id
from app.services.ai_auto_execution.intent_evidence import (
    trusted_sources_from_current_ui_subject,
    trusted_sources_from_human_input_result,
    trusted_sources_from_tool_output,
)


logger = logging.getLogger(__name__)


_IDENTITY_REJECTION_CODES = {
    "cross_family_reference",
    "family_scope_violation",
    "invalid_entity_id",
    "resource_not_found",
    "unknown_media",
    "unknown_entity_id",
}


def is_identity_rejection_error(exc: Exception) -> bool:
    return str(getattr(exc, "code", "") or "") in _IDENTITY_REJECTION_CODES


class OrchestratorToolGateway:
    def __init__(
        self,
        *,
        context: SkillContext,
        injection_manager: SkillInjectionManager,
        state: OrchestratorRunState,
    ) -> None:
        self.context = context
        self.injection_manager = injection_manager
        self.state = state
        self.state.trusted_resolution_sources.update(
            trusted_sources_from_current_ui_subject(
                subject=context.subject if isinstance(context.subject, dict) else {},
                family_id=context.family_id,
            )
        )
        for artifact in context.current_run_artifacts:
            if isinstance(artifact, dict):
                self.state.trusted_resolution_sources.update(
                    trusted_sources_from_human_input_result(
                        artifact=artifact,
                        family_id=context.family_id,
                    )
                )
        self._rehydrate_same_run_read_tool_sources()

    def _rehydrate_same_run_read_tool_sources(self) -> None:
        """Rehydrate trusted resolution sources from completed read tools persisted in this run's tape.

        Enables resumed rounds (for example after `human.request_input`) to keep
        verifying server-grounded tool_call_ids produced earlier in the exact same
        run and family, without widening trust across runs, families, or prior
        approval commit boundaries.
        """
        db = getattr(self.context, "db", None)
        family_id = str(getattr(self.context, "family_id", "") or "").strip()
        run_id = str(getattr(self.context, "run_id", "") or "").strip()
        if not isinstance(db, Session) or not family_id or not run_id:
            return
        from app.ai.harness.tape import load_run_tape

        rehydrated: dict[str, Any] = {}
        for entry in load_run_tape(db, family_id=family_id, run_id=run_id):
            if entry.entry_type == "approval_outcome":
                # A formal approval decision mutated/committed state; do not reuse
                # pre-approval read snapshots after an approval boundary.
                rehydrated.clear()
                continue
            if entry.entry_type != "tool_result":
                continue
            tool_name = str(entry.tool_name or "").strip()
            tool_call_id = str(entry.tool_call_id or "").strip()
            content = entry.content_json if isinstance(entry.content_json, dict) else None
            if not tool_name or not tool_call_id or not content:
                continue
            if str(content.get("status") or "") != "completed":
                continue
            output = content.get("output")
            if not isinstance(output, dict) or output.get("error"):
                continue
            rehydrated.update(
                trusted_sources_from_tool_output(
                    tool_name=tool_name,
                    tool_call_id=tool_call_id,
                    output=output,
                    family_id=family_id,
                )
            )
        if rehydrated:
            filtered = self._filter_fresh_rehydrated_sources(
                db=db,
                family_id=family_id,
                sources=rehydrated,
            )
            if filtered:
                self.state.trusted_resolution_sources.update(filtered)

    @staticmethod
    def _filter_fresh_rehydrated_sources(
        *,
        db: Session,
        family_id: str,
        sources: dict[str, Any],
    ) -> dict[str, Any]:
        """Drop any rehydrated entity whose live DB row was deleted/archived or bumped row_version."""
        from dataclasses import replace

        from sqlalchemy import select

        from app.models.domain import (
            Food,
            FoodPlanItem,
            Ingredient,
            MealLog,
            MealLogFood,
            ShoppingListItem,
        )

        versioned_ids: set[str] = set()
        for source in sources.values():
            for entity_id, version in (source.entity_versions or {}).items():
                if version is not None and not isinstance(version, bool):
                    versioned_ids.add(str(entity_id))
        if not versioned_ids:
            return sources

        live_versions: dict[str, int] = {}
        id_list = sorted(versioned_ids)
        for model_cls, extra_where in (
            (ShoppingListItem, ()),
            (Food, (Food.archived_at.is_(None),)),
            (Ingredient, (Ingredient.archived_at.is_(None),)),
            (FoodPlanItem, ()),
            (MealLog, ()),
        ):
            rows = db.execute(
                select(model_cls.id, model_cls.row_version).where(
                    model_cls.family_id == family_id,
                    model_cls.id.in_(id_list),
                    *extra_where,
                )
            ).all()
            for row_id, row_version in rows:
                live_versions[str(row_id)] = int(row_version)

        meal_food_rows = db.execute(
            select(MealLogFood.id, MealLog.row_version)
            .join(MealLog, MealLogFood.meal_log_id == MealLog.id)
            .where(
                MealLog.family_id == family_id,
                MealLogFood.id.in_(id_list),
            )
        ).all()
        for entry_id, meal_row_version in meal_food_rows:
            live_versions[str(entry_id)] = int(meal_row_version)

        fresh_sources: dict[str, Any] = {}
        for ref_id, source in sources.items():
            next_versions: dict[str, int | str | None] = {}
            next_values: dict[str, dict[str, Any]] = {}
            for entity_id, declared in (source.entity_versions or {}).items():
                if declared is not None and not isinstance(declared, bool):
                    try:
                        expected_int = int(declared)
                    except (TypeError, ValueError):
                        continue
                    if live_versions.get(str(entity_id)) != expected_int:
                        continue
                next_versions[entity_id] = declared
                if entity_id in source.entity_values:
                    next_values[entity_id] = source.entity_values[entity_id]
            if next_versions or source.missing_names:
                fresh_sources[ref_id] = replace(
                    source,
                    entity_versions=next_versions,
                    entity_values=next_values,
                )
        return fresh_sources

    def refresh_tools(self, execution_state: dict[str, Any] | None = None) -> list[ToolDefinition]:
        self.context.ensure_active()
        if isinstance(execution_state, dict):
            try:
                if int(execution_state.get("offloadedThroughStep") or 0) > 0:
                    self.state.has_offloaded_tape_entries = True
            except (TypeError, ValueError):
                pass
        scoped_executor = self.injection_manager.scoped_tool_executor(
            self.context,
            self.state.active_skill_keys,
            self.state.capability_policy,
        )
        self.context.tool_executor = scoped_executor
        scoped_executor.context.tracer = self.context.tracer
        scoped_executor.context.trace_parent_span_id = self.context.trace_parent_span_id
        scoped_executor.context.trace_round_index = self.state.trace_round_index
        tools = self.injection_manager.tool_definitions(
            self.state.active_skill_keys,
            self.context,
            self.state.capability_policy,
        )
        tools = visible_tools(tools, injection_manager=self.injection_manager, state=self.state)
        self.state.current_scoped_executor = scoped_executor
        self.state.current_tool_names = {definition.name for definition in tools}
        self.state.current_tool_definitions = {definition.name: definition for definition in tools}
        return tools

    def _unavailable_tool_error(self, name: str) -> dict[str, Any]:
        available = sorted(self.state.current_tool_names)
        if name == "workspace.read_tape_entry":
            message = "当前运行没有已卸载的工具输出记录（无 `_offloaded: true` 指针），无需调用 workspace.read_tape_entry。"
        elif name in {"changeset.update_item", "changeset.remove_item", "changeset.submit"}:
            message = f"当前运行没有活跃的暂存变更篮，暂不可调用 {name}。如需组装多草稿方案，请先传 stageInChangeset=true 暂存草稿。"
        elif name == "workspace.read_artifact":
            message = "当前上下文没有可回读的历史草稿或审批记录，无需调用 workspace.read_artifact。"
        elif self.state.capability_policy.allows_dynamic_skill_injection():
            message = f"当前 round 未暴露工具 {name}。如需业务能力，请先调用 skill.inject，或改用当前可用工具。"
        else:
            message = f"当前入口未开放工具 {name}，请使用 availableTools 中列出的可用工具或直接回答用户。"
        return {
            "error": message,
            "code": "unavailable_tool",
            "status": "unavailable_tool",
            "tool": name,
            "availableTools": available,
        }

    def preview_tool_call(self, name: str, preview_key: str, status: str) -> str | None:
        return preview_tool_call_progress(
            context=self.context,
            state=self.state,
            tool_name=name,
            preview_key=preview_key,
            status=status,
        )

    def call_tool(
        self,
        name: str,
        payload: dict[str, Any],
        progress_event_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> dict[str, Any]:
        self.context.ensure_active()
        payload = self._repair_tool_arguments(name, payload)
        if name == "skill.inject":
            if not self.state.capability_policy.allows_dynamic_skill_injection():
                output = {
                    "error": "当前入口不支持动态注入 Skill。",
                    "code": "skill_injection_disabled",
                    "status": "unavailable_tool",
                    "injectedSkills": [],
                    "alreadyInjected": [],
                    "availableTools": sorted(self.state.current_tool_names),
                }
                self._capture_tool_contract_metadata(name, "control", output)
                return output
            self._advance_text_segment()
            output = execute_skill_injection(
                payload=payload,
                context=self.context,
                injection_manager=self.injection_manager,
                state=self.state,
            )
            for injected in output.get("injectedSkills", []):
                skill_key = str(injected.get("key") or "") if isinstance(injected, dict) else str(injected)
                if not skill_key:
                    continue
                record_route_selection(
                    self.state.quality_summary,
                    selection_key=f"dynamic:{skill_key}",
                )
            self._capture_tool_contract_metadata(name, "control", output)
            return output
        if name not in self.state.current_tool_names:
            output = self._unavailable_tool_error(name)
            self._capture_tool_contract_metadata(name, "control", output)
            return output
        if self.state.current_scoped_executor is None:
            raise RuntimeError("orchestrator tool gateway has not been initialized")
        execution_definition = self.state.current_scoped_executor.registry.get(name)
        runtime_definition = self.state.current_tool_definitions.get(name, execution_definition)
        runtime_payload = self._with_contextual_tool_payload(name, payload)
        raw_continuation = runtime_payload.get("continuation")
        source_skill_key = None
        try:
            if raw_continuation is not None:
                if not isinstance(raw_continuation, dict):
                    raise ToolExecutionError(
                        "continuation 必须是对象",
                        code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
                    )
                if not runtime_definition.expose_continuation:
                    raise ToolExecutionError(
                        f"当前工具 {name} 未声明可用的 continuation handoff，请移除 arguments.continuation 后重试。",
                        code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
                    )
                source_skill_key = self.injection_manager.continuation_source_skill_key(
                    raw_continuation,
                    self.state.active_skill_keys,
                )
                owner_keys = self.injection_manager.skill_keys_for_tool(name, self.state.active_skill_keys)
                target_skill_key = str(raw_continuation.get("nextSkillKey") or "").strip()
                reason_code = str(raw_continuation.get("reasonCode") or "").strip()
                state_schema = str(raw_continuation.get("stateSchema") or "").strip()
                source_manifest = self.injection_manager.skill_registry.get(source_skill_key).manifest
                handoff = source_manifest.handoffs.get(reason_code)
                if handoff is None:
                    raise ValueError("continuation does not match an active Skill handoff")
                if (
                    runtime_definition.continuation_state_schemas
                    and state_schema not in runtime_definition.continuation_state_schemas
                ):
                    raise ToolExecutionError(
                        f"当前工具 {name} 仅允许以下 continuation stateSchema：{', '.join(runtime_definition.continuation_state_schemas)}",
                        code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
                    )
                if handoff.carrier == "source":
                    if source_skill_key not in owner_keys:
                        raise ToolExecutionError(
                            f"continuation handoff ({reason_code}) 必须挂载在源 Skill ({source_skill_key}) 的草稿工具上。",
                            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
                        )
                else:
                    tool_draft_types = tuple(execution_definition.draft_types or ())
                    if target_skill_key not in owner_keys or (
                        tool_draft_types and handoff.required_draft_type not in tool_draft_types
                    ):
                        raise ToolExecutionError(
                            f"continuation handoff ({reason_code}) 必须挂载在目标 Skill ({target_skill_key}) 对应 {handoff.required_draft_type} 草稿工具上。",
                            code=error_codes.TOOL_INPUT_VALIDATION_FAILED,
                        )
            prepared_payload = prepare_tool_payload(
                payload=runtime_payload,
                execution_definition=execution_definition,
                source_skill_key=source_skill_key,
                injection_manager=self.injection_manager,
                capability_policy=self.state.capability_policy,
            )
        except Exception as exc:
            if "continuation" in runtime_payload:
                workflow_id = (
                    str(raw_continuation.get("workflowId") or "").strip()
                    if isinstance(raw_continuation, dict)
                    else ""
                )
                record_continuation_rejected(
                    self.state.quality_summary,
                    workflow_id=(
                        workflow_id
                        or f"invalid:{tool_call_id or f'{self.context.run_id}:{name}'}"
                    ),
                )
            if isinstance(exc, ToolExecutionError):
                raise
            # Payload preparation is part of the tool's input contract, even
            # though it runs before ToolExecutor.call(). Preserve specialized
            # continuation codes and classify ordinary malformed payloads so
            # the provider can give the model an actionable correction signal.
            error_code = str(getattr(exc, "code", "") or "") or error_codes.TOOL_INPUT_VALIDATION_FAILED
            raw_details = getattr(exc, "details", None)
            details: dict[str, Any] | None = None
            if isinstance(raw_details, dict):
                details = raw_details
            elif isinstance(raw_details, list) and raw_details:
                details = {
                    "issues": raw_details[:10],
                    "hint": "请对照 issues 中的字段路径检查 continuation 参数及 state schema 是否与已声明 handoff 一致。",
                }
            raise ToolExecutionError(
                str(exc) or f"{name} 输入参数校验失败",
                code=error_code,
                details=details,
            ) from exc
        budget_decision = evaluate_tool_budget(
            state=self.state,
            historical_record_count=len(self.context.tool_executor.records()),
            tool_name=name,
            tool_payload=prepared_payload.payload,
            execution_definition=execution_definition,
        )
        if not budget_decision.allowed:
            output = budget_decision.output or {}
            if output.get("code") == "tool_budget_exhausted":
                record_tool_budget_exhausted(
                    self.state.quality_summary,
                    budget_key=f"{self.context.run_id}:tool-budget",
                )
                self.state.tool_budget_exhausted_attempts += 1
                self.state.tool_budget_last_output = dict(output)
                if budget_decision.hard_stop:
                    self.state.tool_budget_hard_stopped = True
                    raise ToolBudgetHardStop(output)
                self.state.tool_budget_exhausted = True
            self._capture_tool_contract_metadata(
                name,
                execution_definition.side_effect,
                output,
                definition=runtime_definition,
            )
            return output
        if execution_definition.side_effect == "draft":
            enforce_single_draft_per_call(
                state=self.state,
                injection_manager=self.injection_manager,
                tool_name=name,
                tool_payload=prepared_payload.payload,
                stage_in_changeset=prepared_payload.stage_in_changeset,
                temp_ref_key=prepared_payload.temp_ref_key,
                depends_on_refs=prepared_payload.depends_on_refs,
                tool_draft_types=execution_definition.draft_types,
            )
        if name == "human.request_input" and self.state.human_input_requested_this_call:
            output = repeated_human_input_output()
            self._capture_tool_contract_metadata(
                name,
                execution_definition.side_effect,
                output,
                definition=runtime_definition,
            )
            return output
        candidate_key = tool_call_id or f"{self.context.run_id}:{name}:{budget_decision.signature}"
        draft_attempt = (
            next_draft_validation_attempt(self.state.quality_summary, candidate_key=candidate_key)
            if execution_definition.side_effect == "draft"
            else 0
        )
        raw_draft_for_staging = (
            (
                prepared_payload.payload.get("draft")
                if isinstance(prepared_payload.payload.get("draft"), dict)
                else prepared_payload.payload
            )
            if execution_definition.side_effect == "draft" and isinstance(prepared_payload.payload, dict)
            else None
        )
        deferred_ref_staging = False
        deferred_candidate_draft_type: str | None = None
        if (
            raw_draft_for_staging is not None
            and not prepared_payload.continuation
            and self.context.db is not None
            and self.context.run_id
            and self.context.conversation_id
        ):
            from app.services.ai_operations.changeset_dag import has_payload_refs
            from app.services.ai_operations.changeset_dry_run import (
                _meal_log_uses_upstream_food_intake,
                collect_upstream_food_intakes,
            )
            from app.services.ai_operations.staging_changeset import StagingChangesetService

            needs_deferred_staging = has_payload_refs(raw_draft_for_staging)
            if (
                not needs_deferred_staging
                and self.state.active_changeset_id is not None
                and isinstance(raw_draft_for_staging, dict)
            ):
                prior_staged = StagingChangesetService.load_changeset_drafts(
                    self.context.db,
                    family_id=self.context.family_id,
                    changeset_id=self.state.active_changeset_id,
                )
                upstream_intakes = collect_upstream_food_intakes(
                    [(d.draft_type, d.payload) for d in prior_staged if isinstance(d.payload, dict)]
                )
                if _meal_log_uses_upstream_food_intake(raw_draft_for_staging, upstream_intakes):
                    needs_deferred_staging = True

            if needs_deferred_staging:
                try:
                    try:
                        candidate_draft_type = self.injection_manager.draft_type_from_tool_output(
                            name,
                            raw_draft_for_staging,
                            self.state.active_skill_keys,
                            tool_draft_types=execution_definition.draft_types,
                        )
                    except TypeError:
                        candidate_draft_type = self.injection_manager.draft_type_from_tool_output(
                            name,
                            raw_draft_for_staging,
                            self.state.active_skill_keys,
                        )
                except ValueError:
                    candidate_draft_type = ""
                tool_allows_type = (
                    not execution_definition.draft_types
                    or candidate_draft_type in execution_definition.draft_types
                )
                skill_allows_type = candidate_draft_type in self.injection_manager.allowed_draft_types(
                    self.state.active_skill_keys
                )
                if candidate_draft_type and tool_allows_type and skill_allows_type:
                    deferred_ref_staging = should_stage_in_changeset(
                        state=self.state,
                        draft_type=candidate_draft_type,
                        stage_in_changeset=prepared_payload.stage_in_changeset,
                        temp_ref_key=prepared_payload.temp_ref_key,
                        depends_on_refs=prepared_payload.depends_on_refs,
                        draft_payload=raw_draft_for_staging,
                    )
                    if deferred_ref_staging:
                        deferred_candidate_draft_type = candidate_draft_type
        try:
            self._advance_text_segment()
            if deferred_ref_staging and raw_draft_for_staging is not None and deferred_candidate_draft_type:
                import copy
                from app.ai.workflows.runner_support.attachments import validate_draft_media_attachments
                from app.services.ai_contracts.drafts import validate_draft_input_envelope
                from app.services.ai_operations.staging_changeset import _canonicalize_deferred_payload_aliases

                expected_draft_type = deferred_candidate_draft_type

                def _deferred_ref_draft_handler(tool_ctx: Any, tool_args: dict[str, Any]) -> dict[str, Any]:
                    inner = (
                        tool_args.get("draft")
                        if isinstance(tool_args.get("draft"), dict)
                        else tool_args
                    )
                    if not isinstance(inner, dict):
                        raise ValueError("草稿载荷格式不正确")
                    canonical_inner = _canonicalize_deferred_payload_aliases(
                        expected_draft_type,
                        inner,
                        user_id=tool_ctx.user_id,
                    )
                    validate_draft_input_envelope(expected_draft_type, canonical_inner)
                    staged_copy = copy.deepcopy(canonical_inner)
                    validate_draft_media_attachments(
                        tool_ctx.db,
                        family_id=tool_ctx.family_id,
                        draft_type=expected_draft_type,
                        payload=staged_copy,
                        current_attachments=tool_ctx.current_message_attachments,
                    )
                    return {"draft": staged_copy, "itemCount": 1}

                output = self.state.current_scoped_executor.call(
                    name,
                    prepared_payload.payload,
                    progress_event_id=progress_event_id,
                    handler_override=_deferred_ref_draft_handler,
                    skip_output_validation=True,
                )
            else:
                output = self.state.current_scoped_executor.call(
                    name,
                    prepared_payload.payload,
                    progress_event_id=progress_event_id,
                )
        except Exception as exc:
            if execution_definition.side_effect == "draft":
                record_draft_validation(
                    self.state.quality_summary,
                    candidate_key=candidate_key,
                    succeeded=False,
                    attempt=draft_attempt,
                )
            error_text = str(exc)
            if is_identity_rejection_error(exc):
                record_invalid_identity_rejected(
                    self.state.quality_summary,
                    rejection_key=f"{name}:{candidate_key}:{error_text}",
                )
            raise
        if execution_definition.side_effect == "draft":
            record_draft_validation(
                self.state.quality_summary,
                candidate_key=candidate_key,
                succeeded=not bool(output.get("error")),
                attempt=draft_attempt,
            )
        error_code = str(output.get("code") or "")
        if error_code in _IDENTITY_REJECTION_CODES:
            record_invalid_identity_rejected(
                self.state.quality_summary,
                rejection_key=f"{name}:{candidate_key}:{error_code}",
            )
        if prepared_payload.continuation:
            record_continuation_started(
                self.state.quality_summary,
                workflow_id=str(prepared_payload.continuation["workflowId"]),
            )
        self.state.tool_signatures_this_call.append(budget_decision.signature)
        self.context.ensure_active()
        output = self._attach_intent_evidence_source(
            name, execution_definition.side_effect, output, tool_call_id=tool_call_id
        )
        output = self._capture_tool_output(
            name,
            execution_definition.side_effect,
            prepared_payload.payload,
            output,
            prepared_payload.continuation,
            tool_call_id=tool_call_id,
            definition=runtime_definition,
            stage_in_changeset=prepared_payload.stage_in_changeset,
            temp_ref_key=prepared_payload.temp_ref_key,
            depends_on_refs=prepared_payload.depends_on_refs,
        )
        return output

    def _advance_text_segment(self) -> None:
        """Give text emitted after a visible tool boundary its own part.

        A provider can emit text, call one or more tools, and then continue
        emitting text in the same model turn.  Reusing the pre-tool part id
        would make later deltas mutate text *before* the intervening activity
        events, so every tool boundary starts a fresh stable text identity.
        """

        self.state.part_id = create_id("ai_part")

    def _attach_intent_evidence_source(
        self,
        name: str,
        side_effect: str,
        output: dict[str, Any],
        *,
        tool_call_id: str | None,
    ) -> dict[str, Any]:
        if side_effect != "read" or not tool_call_id or not isinstance(output, dict):
            return output
        sources = trusted_sources_from_tool_output(
            tool_name=name,
            tool_call_id=tool_call_id,
            output=output,
            family_id=self.context.family_id,
        )
        source = sources.get(str(tool_call_id))
        if source is None:
            return output
        return {
            **output,
            "_intentEvidenceSource": {
                "kind": source.kind,
                "referenceId": source.reference_id,
            },
        }

    def _with_contextual_tool_payload(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        if name == "plan.update":
            return self._merge_plan_update_payload(payload)
        if name != "ui.propose_actions":
            return payload
        subject = self.context.subject if isinstance(self.context.subject, dict) else {}
        extra = subject.get("extra") if isinstance(subject.get("extra"), dict) else {}
        surface = str(payload.get("surface") or extra.get("surface") or "").strip()
        source = str(subject.get("source") or "").strip()
        if surface != "recipe_cook_page" and source != "recipe_cook_page":
            return payload
        next_payload = dict(payload)
        self._set_default(next_payload, "surface", surface or "recipe_cook_page")
        self._set_default(
            next_payload,
            "recipeId",
            subject.get("recipe_id")
            or subject.get("recipeId")
            or extra.get("recipeId")
            or extra.get("recipe_id"),
        )
        self._set_default(
            next_payload,
            "cookSessionId",
            extra.get("cookSessionId") or extra.get("cook_session_id"),
        )
        self._set_default(
            next_payload,
            "sessionRevision",
            extra.get("sessionRevision") if "sessionRevision" in extra else extra.get("session_revision"),
        )
        return next_payload

    def _merge_plan_update_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        existing = self.state.plan_state if isinstance(self.state.plan_state, dict) else None
        if not existing:
            return payload
        existing_steps_raw = existing.get("steps") if isinstance(existing.get("steps"), list) else []
        existing_steps = [dict(item) for item in existing_steps_raw if isinstance(item, dict) and item.get("id")]
        existing_by_id = {str(item["id"]): item for item in existing_steps}
        next_payload = dict(payload)
        raw_title = next_payload.get("title")
        if (raw_title is None or not str(raw_title).strip()) and str(existing.get("title") or "").strip():
            next_payload["title"] = str(existing["title"]).strip()
        raw_steps = next_payload.get("steps")
        if not isinstance(raw_steps, list):
            return next_payload
        mode = str(next_payload.get("mode") or "replace").strip().lower()
        if mode == "patch" and existing_steps:
            merged_by_id = {str(item["id"]): dict(item) for item in existing_steps}
            ordered_ids = [str(item["id"]) for item in existing_steps]
            for raw_step in raw_steps:
                if not isinstance(raw_step, dict):
                    continue
                step_id = str(raw_step.get("id") or "").strip()
                if not step_id:
                    continue
                if step_id in merged_by_id:
                    updated = dict(merged_by_id[step_id])
                    if str(raw_step.get("label") or "").strip():
                        updated["label"] = raw_step["label"]
                    if str(raw_step.get("status") or "").strip():
                        updated["status"] = raw_step["status"]
                    if "detail" in raw_step:
                        updated["detail"] = raw_step["detail"]
                    merged_by_id[step_id] = updated
                else:
                    merged_by_id[step_id] = dict(raw_step)
                    ordered_ids.append(step_id)
            next_payload["steps"] = [merged_by_id[step_id] for step_id in ordered_ids[:12]]
            return next_payload

        backfilled_steps: list[Any] = []
        for raw_step in raw_steps:
            if not isinstance(raw_step, dict):
                backfilled_steps.append(raw_step)
                continue
            step_copy = dict(raw_step)
            step_id = str(step_copy.get("id") or "").strip()
            prior = existing_by_id.get(step_id)
            if prior is not None and not str(step_copy.get("label") or "").strip():
                step_copy["label"] = prior.get("label", "")
            backfilled_steps.append(step_copy)
        next_payload["steps"] = backfilled_steps
        return next_payload

    @staticmethod
    def _set_default(payload: dict[str, Any], key: str, value: Any) -> None:
        if value is None:
            return
        existing = payload.get(key)
        if existing is None or existing == "":
            payload[key] = value

    def _capture_tool_output(
        self,
        name: str,
        side_effect: str,
        tool_payload: dict[str, Any],
        output: dict[str, Any],
        continuation: dict[str, Any],
        *,
        tool_call_id: str | None = None,
        definition: ToolDefinition | None = None,
        stage_in_changeset: bool = False,
        temp_ref_key: str | None = None,
        depends_on_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        self._capture_tool_contract_metadata(name, side_effect, output, definition=definition)
        if side_effect == "read":
            self.state.read_outputs.setdefault(name, []).append(output)
            self.state.trusted_resolution_sources.update(
                trusted_sources_from_tool_output(
                    tool_name=name,
                    tool_call_id=tool_call_id,
                    output=output,
                    family_id=self.context.family_id,
                )
            )
        card = output.get("card") if isinstance(output.get("card"), dict) else None
        if card is not None:
            card_type = str(card.get("type") or "")
            if self.injection_manager.allows_tool_output_type(
                skill_keys=self.state.active_skill_keys,
                tool_name=name,
                output_type=card_type,
                capability_policy=self.state.capability_policy,
            ):
                self.state.result_card_outputs.append(card)
            elif definition is not None and definition.terminal_output:
                raise ValueError(f"Orchestrator returned undeclared card type: {card_type}")
        if name == "plan.update" and isinstance(output, dict) and isinstance(output.get("plan"), dict):
            self.state.plan_state = dict(output["plan"])
            if self.context.stream_writer is not None:
                part_data: dict[str, Any] = {
                    "message_id": self.state.message_id,
                    "conversation_id": self.context.conversation_id,
                    "run_id": self.context.run_id,
                    "part": plan_progress_message_part(
                        run_id=self.context.run_id,
                        plan=self.state.plan_state,
                    ),
                }
                if self.context.run_id and tool_call_id:
                    digest = hashlib.sha256(
                        f"{self.context.run_id}\0{tool_call_id}".encode("utf-8")
                    ).hexdigest()[:40]
                    part_data["event_id"] = f"plan-update:{digest}"
                self.context.stream_writer(
                    {
                        "event": "message_part",
                        "data": part_data,
                    }
                )
        if name == "human.request_input":
            raise_human_input_request(state=self.state, output=output)
        if name in {"changeset.update_item", "changeset.remove_item"} and isinstance(output, dict):
            from app.services.ai_operations.staging_changeset import StagingChangesetService

            remaining_count = output.get("remainingItemCount")
            if remaining_count == 0:
                self.state.active_changeset_id = None
                self.state.active_changeset_summary = None
            else:
                if output.get("changesetId"):
                    self.state.active_changeset_id = str(output["changesetId"])
                if self.context.run_id:
                    self.state.active_changeset_summary = StagingChangesetService.summarize_active_changeset(
                        self.context.db,
                        family_id=self.context.family_id,
                        run_id=self.context.run_id,
                    )
            reminder = self._active_plan_progress_reminder()
            if reminder is not None:
                return {**output, "planReminder": reminder}
            return output
        if name == "changeset.submit" and isinstance(output, dict) and output.get("submitted") is True:
            from app.services.ai_operations.changeset_dag import approval_type_for_bundle_kind

            self.state.changeset_submitted_this_call = True
            self.state.active_changeset_id = str(output.get("changesetId") or "") or self.state.active_changeset_id
            self.state.submitted_changeset_approval_id = str(output.get("approvalId") or "") or None
            raise ApprovalRequired(
                "approval required",
                draft={
                    "changesetId": str(output.get("changesetId") or ""),
                    "approvalId": str(output.get("approvalId") or ""),
                    "draftType": approval_type_for_bundle_kind(output.get("bundleKind")),
                },
            )
        if side_effect != "draft":
            return output
        routed_result = capture_draft_output(
            state=self.state,
            injection_manager=self.injection_manager,
            tool_name=name,
            tool_payload=tool_payload,
            output=output,
            continuation=continuation,
            progressive_draft_publisher=self.context.progressive_draft_publisher,
            current_message=(
                self.context.intent_evidence_message
                if self.context.intent_evidence_message is not None
                else self.context.current_message
            ),
            family_id=self.context.family_id,
            trusted_resolution_sources=self.state.trusted_resolution_sources,
            tool_call_id=tool_call_id,
            db=self.context.db,
            user_id=self.context.user_id,
            conversation_id=self.context.conversation_id,
            run_id=self.context.run_id,
            message_id=self.context.assistant_message_id or None,
            stage_in_changeset=stage_in_changeset,
            temp_ref_key=temp_ref_key,
            depends_on_refs=depends_on_refs,
            tool_draft_types=definition.draft_types if definition is not None else None,
        )
        if routed_result:
            merged = {**output, **routed_result}
            if routed_result.get("staged") is True:
                # Immediately unlock changeset.* tools in current_tool_names so same-batch
                # [stage_draft, changeset.submit] calls succeed without waiting a full round.
                self.refresh_tools()
                reminder = self._active_plan_progress_reminder()
                if reminder is not None:
                    merged["planReminder"] = reminder
            return merged
        return output

    def _active_plan_progress_reminder(self) -> str | None:
        plan_state = self.state.plan_state
        if not isinstance(plan_state, dict):
            return None
        raw_steps = plan_state.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            return None
        steps = [step for step in raw_steps if isinstance(step, dict)]
        if not steps:
            return None
        total = len(steps)
        completed = sum(1 for step in steps if step.get("status") == "completed")
        terminal = sum(1 for step in steps if step.get("status") in {"completed", "skipped"})
        if terminal >= total:
            return None
        return (
            f"当前任务进度清单为已完成 {completed}/{total} 步；完成对应核查或起草暂存阶段后、"
            "以及调用 changeset.submit 前，请先调用 plan.update 原位更新进度"
            "（已核查/已暂存阶段可标为 completed，未获用户批准的正式写入不要标为 completed，确认步骤保持 in_progress）。"
        )

    def _capture_tool_contract_metadata(
        self,
        name: str,
        side_effect: str,
        output: dict[str, Any],
        *,
        definition: ToolDefinition | None = None,
    ) -> None:
        capture_tool_contract_metadata(
            state=self.state,
            tool_name=name,
            side_effect=side_effect,
            output=output,
            definition=definition,
        )

    def _repair_tool_arguments(
        self,
        name: str,
        payload: dict[str, Any],
        *,
        definition: ToolDefinition | None = None,
    ) -> dict[str, Any]:
        """Apply schema-directed argument repair against the model-facing schema.

        Repairs only reshape values (never invent them); the repaired payload
        still goes through full schema validation and handler-level checks.
        Draft tools only receive lossless repairs.
        """
        if not isinstance(payload, dict) or not payload:
            return payload if isinstance(payload, dict) else {}
        resolved = definition or self.state.current_tool_definitions.get(name)
        if resolved is None:
            return payload
        try:
            _description, model_schema = build_model_tool_parameters(resolved)
            result = repair_tool_arguments(
                payload,
                model_schema,
                mode=repair_mode_for_side_effect(resolved.side_effect),
            )
        except Exception:  # pragma: no cover - repair must never break a tool call
            logger.warning("AI tool argument repair skipped tool=%s", name, exc_info=True)
            return payload
        if not result.repairs:
            return payload
        repair_payloads = [repair.to_payload() for repair in result.repairs[:20]]
        logger.info(
            "AI tool arguments repaired tool=%s run_id=%s repairs=%s",
            name,
            self.context.run_id,
            ",".join(f"{item['path']}:{item['kind']}" for item in repair_payloads),
        )
        tracer = getattr(self.context, "tracer", None)
        if tracer is not None:
            try:
                tracer.record_event(
                    "tool_argument_repair",
                    name,
                    status="completed",
                    parent_span_id=self.context.trace_parent_span_id,
                    round_index=self.state.trace_round_index,
                    payload={"repairs": repair_payloads, "repairCount": len(result.repairs)},
                )
            except Exception:  # pragma: no cover - observability is best effort
                logger.debug("AI tool argument repair trace failed tool=%s", name, exc_info=True)
        return result.args

    def prepare_parallel_read(
        self,
        name: str,
        payload: dict[str, Any],
        *,
        tool_call_id: str | None = None,
        reserved_count: int = 0,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, ToolDefinition | None, str]:
        """Validate availability, input contract, and budget BEFORE dispatching a parallel read.

        Must be called under a short lock when multiple parallel reads share one batch.
        Returns `(short_circuit_output, prepared_payload_dict, runtime_definition, signature)`.
        """
        if self.state.current_scoped_executor is None:
            self.refresh_tools()
        assert self.state.current_scoped_executor is not None
        runtime_definition = self.state.current_tool_definitions.get(name)
        allowed_tools = self.state.current_scoped_executor.allowed_tools
        if runtime_definition is None or (allowed_tools is not None and name not in allowed_tools):
            output = {
                **self._unavailable_tool_error(name),
                "injectedSkills": list(self.state.active_skill_keys),
            }
            self._capture_tool_contract_metadata(name, "read", output, definition=runtime_definition)
            return output, None, runtime_definition, ""
        execution_definition = self.state.current_scoped_executor.registry.get(name)
        payload = self._repair_tool_arguments(name, payload, definition=runtime_definition)
        try:
            prepared_payload = prepare_tool_payload(
                payload=payload,
                execution_definition=execution_definition,
            )
        except Exception as exc:
            if isinstance(exc, ToolExecutionError):
                raise
            error_code = str(getattr(exc, "code", "") or "") or error_codes.TOOL_INPUT_VALIDATION_FAILED
            raw_details = getattr(exc, "details", None)
            details: dict[str, Any] | None = None
            if isinstance(raw_details, dict):
                details = raw_details
            elif isinstance(raw_details, list) and raw_details:
                details = {
                    "issues": raw_details[:10],
                    "hint": "请对照 issues 中的字段路径检查 continuation 参数及 state schema 是否与已声明 handoff 一致。",
                }
            raise ToolExecutionError(
                str(exc) or f"{name} 输入参数校验失败",
                code=error_code,
                details=details,
            ) from exc

        budget_decision = evaluate_tool_budget(
            state=self.state,
            historical_record_count=len(self.context.tool_executor.records()) + max(0, int(reserved_count)),
            tool_name=name,
            tool_payload=prepared_payload.payload,
            execution_definition=execution_definition,
        )
        if not budget_decision.allowed:
            output = budget_decision.output or {}
            if output.get("code") == "tool_budget_exhausted":
                record_tool_budget_exhausted(
                    self.state.quality_summary,
                    budget_key=f"{self.context.run_id}:tool-budget",
                )
                self.state.tool_budget_exhausted_attempts += 1
                self.state.tool_budget_last_output = dict(output)
                if budget_decision.hard_stop:
                    self.state.tool_budget_hard_stopped = True
                    raise ToolBudgetHardStop(output)
                self.state.tool_budget_exhausted = True
            self._capture_tool_contract_metadata(
                name,
                execution_definition.side_effect,
                output,
                definition=runtime_definition,
            )
            return output, None, runtime_definition, ""

        # Reserve signature immediately so duplicate parallel calls in the same batch are blocked.
        self.state.tool_signatures_this_call.append(budget_decision.signature)
        return None, prepared_payload.payload, runtime_definition, budget_decision.signature

    def record_parallel_read_output(
        self,
        *,
        name: str,
        args: dict[str, Any],
        output: dict[str, Any],
        status: str,
        tool_call_id: str | None = None,
        duration_ms: int = 0,
        permission: str | None = None,
        error: str | None = None,
        error_code: str | None = None,
        progress_event_id: str | None = None,
        signature: str = "",
        short_circuited: bool = False,
    ) -> None:
        """Record a read-only tool call executed on a parallel worker thread back onto main-thread state."""
        if short_circuited:
            return
        self._advance_text_segment()
        definition = self.state.current_tool_definitions.get(name)
        scoped = self.state.current_scoped_executor
        if definition is None and scoped is not None:
            try:
                definition = scoped.registry.get(name)
            except KeyError:
                definition = None
        if signature and signature not in self.state.tool_signatures_this_call:
            self.state.tool_signatures_this_call.append(signature)
        if scoped is not None:
            resolved_permission = permission or (definition.permission if definition is not None else "ai:read")
            scoped.results.append(
                ToolResult(
                    name=name,
                    input=dict(args),
                    permission=resolved_permission,
                    side_effect="read",
                    output=dict(output) if isinstance(output, dict) else {"value": output},
                    status=status,
                    duration_ms=max(0, int(duration_ms)),
                    error=error,
                    error_code=error_code,
                )
            )
            display_name = definition.display_name if definition is not None else name
            scoped._emit_tool_progress(
                name,
                verifiable_tool_progress_message(
                    tool_name=name,
                    display_name=display_name,
                    side_effect="read",
                    status=status,
                    output=output,
                ),
                status,
                event_id=progress_event_id,
            )
        if self.context.tracer is not None:
            from app.ai.tools.executor import _declared_input_key_summary

            declared_keys, undeclared_count = (
                _declared_input_key_summary(args, definition)
                if isinstance(args, dict) and definition is not None
                else ([], len(args) if isinstance(args, dict) else 0)
            )
            span_payload: dict[str, Any] = {
                "inputKeys": declared_keys,
                "outputKeys": sorted(output.keys()) if isinstance(output, dict) else [],
                "durationMs": max(0, int(duration_ms)),
                "parallel": True,
            }
            if undeclared_count > 0:
                span_payload["undeclaredInputKeyCount"] = undeclared_count
            self.context.tracer.record_event(
                "tool_call",
                name,
                status=status,
                parent_span_id=self.context.trace_parent_span_id,
                round_index=self.context.trace_round_index,
                payload=span_payload,
                error_code=error_code,
                error_message=error,
            )
        if status == "failed":
            if error_code and error_code in _IDENTITY_REJECTION_CODES:
                candidate_key = tool_call_id or f"{self.context.run_id}:{name}:{signature}"
                record_invalid_identity_rejected(
                    self.state.quality_summary,
                    rejection_key=f"{name}:{candidate_key}:{error_code}",
                )
            return
        self._capture_tool_contract_metadata(name, "read", output, definition=definition)
        self.state.read_outputs.setdefault(name, []).append(output)
        self.state.trusted_resolution_sources.update(
            trusted_sources_from_tool_output(
                tool_name=name,
                tool_call_id=tool_call_id,
                output=output,
                family_id=self.context.family_id,
            )
        )
        card = output.get("card") if isinstance(output, dict) and isinstance(output.get("card"), dict) else None
        if card is not None:
            card_type = str(card.get("type") or "")
            if self.injection_manager.allows_tool_output_type(
                skill_keys=self.state.active_skill_keys,
                tool_name=name,
                output_type=card_type,
                capability_policy=self.state.capability_policy,
            ):
                self.state.result_card_outputs.append(card)
            elif definition is not None and definition.terminal_output:
                raise ValueError(f"Orchestrator returned undeclared card type: {card_type}")
