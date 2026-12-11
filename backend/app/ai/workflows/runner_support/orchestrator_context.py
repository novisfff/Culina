from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.ai.harness.workspace_state import WorkspaceRunState
from app.ai.observability.tracer import AIRunTracer
from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.ai.workflows.conversation_summary import validated_conversation_summary
from app.ai.workflows.runner_support.attachments import provider_images_for_attachments
from app.ai.workflows.time_localization import format_family_local_timestamp
from app.ai.workflows.timeline import build_orchestrator_conversation
from app.core.utils import create_id
from app.models.domain import AIAgentRun, AIConversation, AIOperation, AIRunTraceSpan, AITaskDraft
from app.services.ai_operations.staging_changeset import StagingChangesetService
from app.services.ai_revert.adapters.family_memory import private_memory_subject_ids
from app.services.ai_revert.recent import _standalone_title_and_summary
from app.services.family_memories import (
    HouseholdMemoryService,
    compact_memory_for_ai,
    resolve_conversation_audience,
)
from app.services.media import read_media_object_for_ai

if TYPE_CHECKING:
    from app.ai.harness.workspace_runner import WorkspaceHarnessRunner


@dataclass
class OrchestratorTraceContext:
    tracer: AIRunTracer
    graph_span: Any
    round_index: int


@dataclass
class OrchestratorExecutionContext:
    tracer: AIRunTracer
    graph_span: Any
    round_index: int
    stream_writer: Any
    tool_executor: ToolExecutor
    timeline: list[dict[str, Any]]
    conversation_summary: dict[str, Any] | None
    audience_scope: str
    family_memories: list[dict[str, Any]]
    reverted_operations: list[dict[str, Any]]
    plan_state: dict[str, Any] | None
    active_changeset: dict[str, Any] | None
    current_run_artifacts: list[dict[str, Any]]
    current_message_attachments: list[dict[str, Any]]
    current_message_images: list[Any]
    last_human_input_result: dict[str, Any] | None


class OrchestratorContextBuilder:
    def __init__(self, runner: WorkspaceHarnessRunner) -> None:
        self.runner = runner

    def start_trace_context(self, state: WorkspaceRunState) -> OrchestratorTraceContext:
        runner = self.runner
        tracer = self._tracer(state)
        round_index = int(state.get("agent_rounds") or 0) + 1
        graph_span = tracer.start_span(
            "graph_node",
            "orchestrator",
            round_index=round_index,
            input_summary={
                "status": state.get("status"),
                "agentRounds": state.get("agent_rounds") or 0,
                "injectedSkills": list(state.get("injected_skill_keys") or []),
                "runArtifactCount": len(state.get("run_artifacts") or []),
            },
        )
        return OrchestratorTraceContext(
            tracer=tracer,
            graph_span=graph_span,
            round_index=round_index,
        )

    def build(
        self,
        state: WorkspaceRunState,
        *,
        trace_context: OrchestratorTraceContext,
    ) -> OrchestratorExecutionContext:
        runner = self.runner
        conversation = runner.db.get(AIConversation, state["conversation_id"])
        conversation_summary = validated_conversation_summary(conversation)
        audience = resolve_conversation_audience(
            runner.db,
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            user_id=state["user_id"],
        )
        family_memories = [
            compact_memory_for_ai(row)
            for row in HouseholdMemoryService.list_effective_memories_for_audience(
                runner.db,
                family_id=state["family_id"],
                audience_scope=audience.scope,
                subject_user_id=audience.subject_user_id,
                limit=30,
            )
        ]
        reverted_operations = self._load_reverted_operations(
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            audience_scope=audience.scope,
            subject_user_id=audience.subject_user_id,
        )
        run_row = runner.db.get(AIAgentRun, state["run_id"])
        raw_plan_state = (
            (run_row.execution_state or {}).get("planState")
            if run_row is not None and isinstance(run_row.execution_state, dict)
            else None
        )
        plan_state = dict(raw_plan_state) if isinstance(raw_plan_state, dict) and raw_plan_state.get("steps") else None
        active_changeset = StagingChangesetService.summarize_active_changeset(
            runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
        )
        conversation_context = dict(conversation.context or {}) if conversation is not None else {}
        task_state = conversation_context.get("taskState") if isinstance(conversation_context.get("taskState"), dict) else {}
        stream_writer = runner._persistent_progress_writer(runner._optional_stream_writer(), state)
        tool_executor = ToolExecutor(
            build_workspace_tool_registry(),
            ToolContext(
                db=runner.db,
                family_id=state["family_id"],
                user_id=state["user_id"],
                conversation_id=state["conversation_id"],
                run_id=state["run_id"],
                current_message_attachments=list(state.get("current_message_attachments") or []),
                generation_contracts=frozenset(state.get("generation_contracts") or []),
                stream_writer=stream_writer,
                cancel_check=lambda: runner._cancel_requested_throttled(state["run_id"]),
                tracer=trace_context.tracer,
                trace_parent_span_id=trace_context.graph_span.span_id,
                trace_round_index=trace_context.round_index,
            ),
        )
        timeline = build_orchestrator_conversation(
            runner.db,
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            quick_task=state.get("quick_task"),
            compacted_through_position=(
                int(conversation_summary["lastCompactedTimelinePosition"])
                if conversation_summary is not None
                else 0
            ),
            exclude_steer_run_id=str(state["run_id"]),
        )
        current_run_artifacts = list(state.get("run_artifacts") or [])
        last_human_input_result = self._last_human_input_result(
            state,
            current_run_artifacts=current_run_artifacts,
            task_state=task_state if isinstance(task_state, dict) else {},
        )
        current_message_attachments = list(state.get("current_message_attachments") or [])
        current_message_images = provider_images_for_attachments(
            db=runner.db,
            family_id=state["family_id"],
            attachments=current_message_attachments,
            provider_supports_vision=bool(getattr(runner.provider, "supports_vision", False)),
            read_media_object=read_media_object_for_ai,
        )
        return OrchestratorExecutionContext(
            tracer=trace_context.tracer,
            graph_span=trace_context.graph_span,
            round_index=trace_context.round_index,
            stream_writer=stream_writer,
            tool_executor=tool_executor,
            timeline=timeline,
            conversation_summary=conversation_summary,
            audience_scope=audience.scope,
            family_memories=family_memories,
            reverted_operations=reverted_operations,
            plan_state=plan_state,
            active_changeset=active_changeset,
            current_run_artifacts=current_run_artifacts,
            current_message_attachments=current_message_attachments,
            current_message_images=current_message_images,
            last_human_input_result=last_human_input_result,
        )

    def _tracer(self, state: WorkspaceRunState) -> AIRunTracer:
        runner = self.runner
        trace_id = runner.db.scalar(
            select(AIRunTraceSpan.trace_id)
            .where(AIRunTraceSpan.run_id == state["run_id"], AIRunTraceSpan.family_id == state["family_id"])
            .order_by(AIRunTraceSpan.started_at.asc(), AIRunTraceSpan.id.asc())
            .limit(1)
        )
        return AIRunTracer(
            db=runner.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
            conversation_id=state["conversation_id"],
            user_id=state["user_id"],
            trace_id=trace_id,
        )

    @staticmethod
    def _last_human_input_result(
        state: WorkspaceRunState,
        *,
        current_run_artifacts: list[dict[str, Any]],
        task_state: dict[str, Any],
    ) -> dict[str, Any] | None:
        last_human_input_result = (
            state.get("last_human_input_result")
            if isinstance(state.get("last_human_input_result"), dict) and state.get("last_human_input_result")
            else None
        )
        if last_human_input_result is None:
            last_human_input_result = next(
                (
                    item
                    for item in reversed(current_run_artifacts)
                    if isinstance(item, dict) and item.get("type") == "human.input_result"
                ),
                None,
            )
        if last_human_input_result is None and isinstance(task_state.get("lastHumanInputResult"), dict):
            last_human_input_result = {
                "id": f"human_input:{task_state['lastHumanInputResult'].get('request', {}).get('id') or create_id('human_input')}",
                "type": "human.input_result",
                "kind": "human_input",
                "version": 1,
                "status": "completed",
                "payload": task_state["lastHumanInputResult"],
            }
        if last_human_input_result is not None and not any(
            item.get("id") == last_human_input_result.get("id")
            for item in current_run_artifacts
            if isinstance(item, dict)
        ):
            current_run_artifacts.append(last_human_input_result)
        return last_human_input_result

    def _load_reverted_operations(
        self,
        *,
        family_id: str,
        conversation_id: str,
        audience_scope: str,
        subject_user_id: str | None,
        limit: int = 12,
    ) -> list[dict[str, Any]]:
        rows = list(
            self.runner.db.execute(
                select(AIOperation, AITaskDraft)
                .join(AITaskDraft, AIOperation.draft_id == AITaskDraft.id)
                .where(
                    AITaskDraft.family_id == family_id,
                    AITaskDraft.conversation_id == conversation_id,
                    AIOperation.family_id == family_id,
                    AIOperation.status == "reverted",
                )
                .order_by(AIOperation.reverted_at.desc(), AIOperation.id.desc())
                .limit(limit * 3)
            ).all()
        )
        summaries: list[dict[str, Any]] = []
        for operation, draft in rows:
            involves_private, subjects = private_memory_subject_ids(operation.revert_context_json)
            if not involves_private and draft.draft_type == "family_memory":
                draft_payload = draft.payload if isinstance(draft.payload, dict) else {}
                candidates = [draft_payload]
                if isinstance(draft_payload.get("payload"), dict):
                    candidates.append(draft_payload["payload"])
                if isinstance(draft_payload.get("before"), dict):
                    candidates.append(draft_payload["before"])
                for entry in candidates:
                    if entry.get("scope") == "member":
                        involves_private = True
                        raw_subject = entry.get("subject_user_id") or entry.get("subjectUserId")
                        if isinstance(raw_subject, str) and raw_subject.strip():
                            subjects.add(raw_subject.strip())
            if involves_private:
                if (
                    audience_scope != "private"
                    or not subject_user_id
                    or not subjects
                    or subjects != {subject_user_id}
                ):
                    continue
                summary_text = "个人记忆"
            else:
                summary_text, _ = _standalone_title_and_summary(operation, draft)
            reverted_at_local = format_family_local_timestamp(
                operation.reverted_at or operation.updated_at,
                family_id=family_id,
            )
            summaries.append(
                {
                    "operationId": operation.id,
                    "operationType": operation.operation_type,
                    "summary": summary_text,
                    "revertedAt": reverted_at_local,
                }
            )
            if len(summaries) >= limit:
                break
        return summaries
