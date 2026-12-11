"""Native `WorkspaceHarnessRunner` backed by Tape & `AIAgentRun.execution_state` (PR-H1-06).

Runs the explicit transactional workflow state machine:
  initialize -> orchestrator -> (approval_interrupt | human_input_interrupt | orchestrator | finalize)

All durable suspended run state lives in `AIAgentRun.execution_state` alongside
`ai_run_tape_entries`, with strict allowlist-only AI ORM model access
(`AI_HARNESS_ALLOWED_ORM_MODELS`).

Internal responsibilities are split across:
- `app.ai.harness.workspace_state_machine`: state machine loop, node transitions, interrupts
- `app.ai.harness.workspace_streaming`: worker-pool streaming bridge, delta coalescing, live persistence
- `app.ai.harness.workspace_resumes`: approval fast-path, approval/human-input resume streams
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import logging
from time import perf_counter
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.harness.worker_pool import get_ai_run_worker_pool
from app.ai.harness.workspace_resumes import _WorkspaceResumeMixin
from app.ai.harness.workspace_state_machine import (
    MAX_AGENT_ROUNDS,
    _ACTIVE_STREAM_WRITER,
    _WorkspaceStateMachineMixin,
)
from app.ai.harness.workspace_streaming import (
    _STREAM_DONE,
    _WorkspaceStreamingMixin,
)
from app.ai.runtime.execution_guard import GuardedChatProvider
from app.ai.skills import SkillResult, build_workspace_skill_registry
from app.ai.workflows.orchestrator.profiles import (
    ORCHESTRATOR_PROFILE_REGISTRY,
    OrchestratorProfile,
    profile_with_skill_route_hints,
    validate_orchestrator_profile_registry,
)
from app.ai.workflows.orchestrator.signatures import tool_signature
from app.ai.workflows.runner_support.approval_followup_streamer import ApprovalFollowupStreamer
from app.ai.workflows.runner_support.approval_resume_handler import ApprovalResumeHandler
from app.ai.workflows.runner_support.approval_resume_preparer import ApprovalResumePreparer
from app.ai.workflows.runner_support.assistant_result_persister import AssistantResultPersister
from app.ai.workflows.runner_support.attachments import normalize_chat_attachments
from app.ai.workflows.runner_support.delta_coalescer import TextDeltaCoalescer
from app.ai.workflows.runner_support.human_input_resume_handler import HumanInputResumeHandler
from app.ai.workflows.runner_support.human_input_resume_preparer import HumanInputResumePreparer
from app.ai.workflows.runner_support.message_preparation import message_summary
from app.ai.workflows.runner_support.orchestrator_node import OrchestratorNode
from app.ai.workflows.runner_support.progressive_draft_publisher import ProgressiveDraftPublisher
from app.ai.workflows.runner_support.run_finalizer import RunFinalizer
from app.ai.workflows.runner_support.run_initializer import RunInitializer
from app.ai.workflows.runner_support.run_state_builder import RunStateBuilder
from app.ai.workflows.runner_support.runner_runtime_context import RunnerRuntimeContext
from app.ai.workflows.runner_support.runtime_failure_persister import RuntimeFailurePersister
from app.ai.workflows.runner_support.stream_bridge import consume_stream_graph_worker
from app.ai.workflows.runner_support.user_message_preparer import UserMessagePreparer
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIMessage,
    AIRunEvent,
    AITaskDraft,
)
from app.services.ai_contracts.errors import AIExecutionCancelled
from app.services.ai_contracts.run_status import CANCELLED, CANCELLING
from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data
from app.services.ai_operations.execution_scope import RunExecutionScope
from app.services.ai_operations.run_cancellation import (
    is_run_cancellation_requested,
    is_run_cancellation_signaled,
)
from app.services.ai_revert.registry import ai_revert_adapter_registry
from app.services.ai_timeline import AITimelineService
from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.serializers import (
    serialize_ai_approval_request,
    serialize_ai_message,
    serialize_ai_run,
    serialize_ai_run_event,
    serialize_ai_task_draft,
)

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_AGENT_ROUNDS",
    "WorkspaceHarnessRunner",
    "_ACTIVE_STREAM_WRITER",
    "_STREAM_DONE",
    "consume_stream_graph_worker",
    "get_ai_run_worker_pool",
]


def _elapsed_ms(started_at: float) -> int:
    return int((perf_counter() - started_at) * 1000)


class WorkspaceHarnessRunner(
    _WorkspaceStateMachineMixin,
    _WorkspaceStreamingMixin,
    _WorkspaceResumeMixin,
):
    """Native transactional workflow runner driving `WorkspaceOrchestratorAgent` + `AgentLoopEngine`."""

    def __init__(self, service: Any) -> None:
        self.service = service
        self.db = service.db
        self._execution: RunExecutionScope | None = None
        self.provider = service.provider
        self.timeline_service = AITimelineService(self.db)
        self.skill_registry = build_workspace_skill_registry()
        validate_orchestrator_profile_registry(ORCHESTRATOR_PROFILE_REGISTRY, self.skill_registry)
        self.run_state_builder = RunStateBuilder()
        self.runtime_context = RunnerRuntimeContext(
            db=self.db,
            provider=self.provider,
            service=self.service,
            skill_registry=self.skill_registry,
            json_record=self._json_record,
            cancel_requested=self._cancel_requested,
            commit_stream_checkpoint=self._commit_stream_checkpoint,
            optional_stream_writer=self._optional_stream_writer,
            persistent_progress_writer=self._persistent_progress_writer,
            tracer_for_state=self._tracer_for_state,
        )
        self.run_initializer = RunInitializer(db=self.db)
        self.user_message_preparer = UserMessagePreparer(
            db=self.db,
            provider_factory=self.service.provider_factory,
            json_record=self._json_record,
        )
        self.runtime_failure_persister = RuntimeFailurePersister(
            db=self.db,
            json_record=self._json_record,
            provider=self.provider,
        )
        self.approval_resume_preparer = ApprovalResumePreparer(
            db=self.db,
            build_resume_payload=self.run_state_builder.build_approval_resume_payload,
        )
        self.human_input_resume_preparer = HumanInputResumePreparer(
            db=self.db,
            build_resume_payload=self.run_state_builder.build_human_input_resume_payload,
        )
        self._active_delta_coalescers: list[TextDeltaCoalescer] = []
        self._cancel_check_timestamps: dict[str, float] = {}
        self.progressive_draft_publisher = ProgressiveDraftPublisher(
            db=self.db,
            service=self.service,
            registered_revert_adapters=ai_revert_adapter_registry.keys,
            cancel_requested=self._cancel_requested,
            commit_stream_checkpoint=self._commit_stream_checkpoint,
            optional_stream_writer=self._optional_stream_writer,
            persistent_progress_writer=self._persistent_progress_writer,
            flush_stream_deltas=self.flush_pending_stream_deltas,
        )
        self.approval_followup_streamer = ApprovalFollowupStreamer(
            db=self.db,
            provider=self.provider,
            json_record=self._json_record,
            cancel_requested=self._cancel_requested,
            cancel_requested_throttled=self._cancel_requested_throttled,
            tracer_for_state=self._tracer_for_state,
            optional_stream_writer=self._optional_stream_writer,
            persistent_progress_writer=self._persistent_progress_writer,
        )
        self.assistant_result_persister = AssistantResultPersister(self)
        self.approval_resume_handler = ApprovalResumeHandler(self)
        self.human_input_resume_handler = HumanInputResumeHandler(self)
        self.orchestrator_node = OrchestratorNode(self)
        self.run_finalizer = RunFinalizer(self, max_agent_rounds=MAX_AGENT_ROUNDS)
        self._direct_stream_sink: Any = None

    def _orchestrator_profile_for_run(
        self,
        *,
        quick_task: str | None,
        subject: dict[str, Any],
    ) -> tuple[OrchestratorProfile, list[str]]:
        profile = ORCHESTRATOR_PROFILE_REGISTRY.resolve(
            quick_task=quick_task,
            subject=subject,
        )
        profile = profile_with_skill_route_hints(profile, self.skill_registry)
        return profile, profile.initial_skill_keys_for(
            quick_task=quick_task,
            subject=subject,
        )

    def invoke_user_message(
        self,
        *,
        family_id: str,
        user_id: str,
        message: str,
        conversation_id: str | None = None,
        client_message_id: str | None = None,
        client_run_id: str | None = None,
        quick_task: str | None = None,
        subject: dict[str, Any] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        thinking_tier: str | None = None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        prompt = message.strip()
        normalized_attachments = normalize_chat_attachments(attachments)
        if not prompt and not normalized_attachments:
            raise ValueError("消息不能为空")
        contracts = frozenset(generation_contracts or ())
        message_summary_text = message_summary(prompt, len(normalized_attachments))
        prepare_started_at = perf_counter()
        prepared = self._prepare_user_message(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            prompt=prompt,
            message_summary=message_summary_text,
            client_message_id=client_message_id,
            client_run_id=client_run_id,
            quick_task=quick_task,
            subject=subject,
            attachments=normalized_attachments,
            thinking_tier=thinking_tier,
        )
        logger.info(
            "AI harness prepare completed family_id=%s user_id=%s conversation_id=%s run_id=%s existing=%s attachment_count=%s prepare_ms=%s",
            family_id,
            user_id,
            prepared["conversation_id"],
            prepared["run_id"],
            prepared["existing"],
            len(prepared.get("attachments") or []),
            _elapsed_ms(prepare_started_at),
        )
        if prepared["existing"]:
            return self._chat_response(prepared["conversation_id"], prepared["run_id"])
        with self._execution_scope(family_id=family_id, run_id=str(prepared["run_id"])):
            self._bind_provider_for_run(family_id=family_id, run_id=str(prepared["run_id"]))
            conversation_id = prepared["conversation_id"]
            orchestrator_profile, initial_skill_keys = self._orchestrator_profile_for_run(
                quick_task=quick_task,
                subject=prepared["subject"],
            )
            initial_state = self.run_state_builder.build_initial_state(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                prompt=prompt,
                attachments=prepared["attachments"],
                client_message_id=client_message_id,
                client_run_id=client_run_id,
                quick_task=quick_task,
                subject=prepared["subject"],
                orchestrator_profile=orchestrator_profile,
                initial_skill_keys=initial_skill_keys,
                run_id=prepared["run_id"],
                user_message_id=prepared["user_message_id"],
                assistant_message_id=prepared["assistant_message_id"],
                generation_contracts=contracts,
                thinking_tier=str(prepared.get("thinking_tier") or "standard"),
            )
            try:
                output = self._run_state_machine_sync(
                    initial_state=initial_state,
                    start_node="initialize",
                )
            except Exception as exc:
                logger.exception(
                    "AI harness invoke failed family_id=%s user_id=%s conversation_id=%s run_id=%s",
                    family_id,
                    user_id,
                    conversation_id,
                    prepared["run_id"],
                )
                self.runtime_failure_persister.mark_failed(
                    run_id=prepared["run_id"],
                    conversation_id=conversation_id,
                    family_id=family_id,
                    user_id=user_id,
                    error=exc,
                )
                return self._chat_response(conversation_id, prepared["run_id"])
            run_id = str(output.get("run_id") or prepared["run_id"])
            return self._chat_response(conversation_id, run_id)

    def stream_user_message(
        self,
        *,
        family_id: str,
        user_id: str,
        message: str,
        conversation_id: str | None = None,
        client_message_id: str | None = None,
        client_run_id: str | None = None,
        quick_task: str | None = None,
        subject: dict[str, Any] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        thinking_tier: str | None = None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
        discard_history_on_terminal: bool = False,
        emit_timeline_prelude: bool = False,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        prompt = message.strip()
        normalized_attachments = normalize_chat_attachments(attachments)
        if not prompt and not normalized_attachments:
            raise ValueError("消息不能为空")
        contracts = frozenset(generation_contracts or ())
        message_summary_text = message_summary(prompt, len(normalized_attachments))
        prepared = self._prepare_user_message(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            prompt=prompt,
            message_summary=message_summary_text,
            client_message_id=client_message_id,
            client_run_id=client_run_id,
            quick_task=quick_task,
            subject=subject,
            attachments=normalized_attachments,
            thinking_tier=thinking_tier,
        )
        if prepared["existing"]:
            response = self._chat_response(prepared["conversation_id"], prepared["run_id"])
            if discard_history_on_terminal:
                purge_ai_conversation_user_data(
                    self.db,
                    family_id=family_id,
                    conversation_id=prepared["conversation_id"],
                    expected_run_id=prepared["run_id"],
                )
                self.db.commit()
            return iter([("response", response)])
        return self._stream_prepared_user_message(
            family_id=family_id,
            user_id=user_id,
            prompt=prompt,
            attachments=prepared["attachments"],
            client_message_id=client_message_id,
            client_run_id=client_run_id,
            quick_task=quick_task,
            prepared=prepared,
            generation_contracts=contracts,
            discard_history_on_terminal=discard_history_on_terminal,
            emit_timeline_prelude=emit_timeline_prelude,
        )

    def _prepare_user_message(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str | None,
        prompt: str,
        message_summary: str,
        client_message_id: str | None,
        client_run_id: str | None,
        quick_task: str | None,
        subject: dict[str, Any] | None,
        attachments: list[dict[str, Any]] | None = None,
        thinking_tier: str | None = None,
    ) -> dict[str, Any]:
        return self.user_message_preparer.prepare(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            prompt=prompt,
            message_summary=message_summary,
            client_message_id=client_message_id,
            client_run_id=client_run_id,
            quick_task=quick_task,
            subject=subject,
            attachments=attachments,
            thinking_tier=thinking_tier,
        ).to_dict()

    @contextmanager
    def _execution_scope(self, *, family_id: str, run_id: str, resume_token: str | None = None):
        scope = RunExecutionScope(self.db, family_id=family_id, run_id=run_id, resume_token=resume_token)
        scope.start()
        self._execution = scope
        failed = True
        try:
            yield scope
            failed = False
        finally:
            try:
                scope.close(failed=failed)
            finally:
                self._execution = None

    def _mark_safe_failure_lease_release(self) -> None:
        if self._execution is not None:
            self._execution.mark_safe_failure_lease_release()

    def _llm_tier_for_run(
        self,
        *,
        quick_task: str | None,
        subject: dict[str, Any] | None,
        thinking_tier: str | None = None,
    ) -> str:
        profile = ORCHESTRATOR_PROFILE_REGISTRY.resolve(
            quick_task=quick_task,
            subject=subject,
        )
        if profile.key == "recipe_cook_page" or thinking_tier == "fast":
            return "fast"
        return "primary"

    def _bind_provider_for_run(self, *, family_id: str, run_id: str) -> None:
        run = self.db.scalar(
            select(AIAgentRun).where(
                AIAgentRun.id == run_id,
                AIAgentRun.family_id == family_id,
            )
        )
        if run is None:
            raise FamilyModelSettingsError("family_model_run_not_found")
        if run.config_revision_id is None:
            selection = self.service.provider_factory.for_active_family(
                self.db,
                family_id=family_id,
            )
        else:
            selection = self.service.provider_factory.for_run_revision(
                self.db,
                family_id=family_id,
                config_revision_id=run.config_revision_id,
            )
            if (
                selection.config_revision_id is not None
                and selection.config_revision_id != run.config_revision_id
            ):
                raise FamilyModelSettingsError("family_model_run_revision_mismatch")
        run_input = run.input if isinstance(run.input, dict) else {}
        tier = self._llm_tier_for_run(
            quick_task=run_input.get("quickTask") if isinstance(run_input.get("quickTask"), str) else None,
            subject=run_input.get("subject") if isinstance(run_input.get("subject"), dict) else None,
            thinking_tier=run_input.get("thinkingTier") if isinstance(run_input.get("thinkingTier"), str) else None,
        )
        raw_attachments = run_input.get("attachments")
        requires_vision = isinstance(raw_attachments, list) and len(raw_attachments) > 0
        if requires_vision:
            try:
                selected_provider = selection.provider_for_tier(
                    tier,  # type: ignore[arg-type]
                    requires_vision=True,
                )
            except TypeError:
                selected_provider = selection.provider_for_tier(tier)  # type: ignore[arg-type]
        else:
            selected_provider = selection.provider_for_tier(tier)  # type: ignore[arg-type]

        def check_stream_cancelled() -> None:
            if self._cancel_requested_throttled(run_id):
                raise AIExecutionCancelled("AI run was cancelled")
            self.flush_pending_stream_deltas(only_if_due=True)

        self.provider = (
            GuardedChatProvider(
                selected_provider,
                self._execution.before_dispatch,
                cancel_check=check_stream_cancelled,
            )
            if self._execution is not None
            else selected_provider
        )
        self.approval_followup_streamer.provider = self.provider
        self.runtime_failure_persister.provider = self.provider

    def _cancel_requested_throttled(
        self,
        run_id: str,
        *,
        min_interval_seconds: float = 0.5,
    ) -> bool:
        if is_run_cancellation_signaled(run_id):
            self._cancel_check_timestamps[run_id] = perf_counter()
            return self._cancel_requested(run_id)
        now = perf_counter()
        last_checked = self._cancel_check_timestamps.get(run_id, 0.0)
        if now - last_checked < min_interval_seconds:
            return False
        self._cancel_check_timestamps[run_id] = now
        return self._cancel_requested(run_id)

    def _cancel_requested(self, run_id: str) -> bool:
        bind = self.db.get_bind()
        if bind.dialect.name == "sqlite":
            self.db.expire_all()
            run = self.db.scalar(
                select(AIAgentRun)
                .where(AIAgentRun.id == run_id)
                .execution_options(populate_existing=True)
            )
            if run is None:
                return False
            return run.status in {CANCELLING, CANCELLED} or is_run_cancellation_requested(
                self.db,
                family_id=run.family_id,
                run_id=run.id,
            )
        with Session(bind=bind) as db:
            run = db.get(AIAgentRun, run_id)
            if run is None:
                return False
            return run.status in {CANCELLING, CANCELLED} or is_run_cancellation_requested(
                db,
                family_id=run.family_id,
                run_id=run.id,
            )

    def _chat_response(self, conversation_id: str, run_id: str) -> dict[str, Any]:
        run = self.db.get(AIAgentRun, run_id)
        if run is None or run.conversation_id != conversation_id:
            raise RuntimeError("AI harness 没有创建运行记录")
        assistant_messages = list(
            self.db.scalars(
                select(AIMessage)
                .where(
                    AIMessage.family_id == run.family_id,
                    AIMessage.conversation_id == conversation_id,
                    AIMessage.run_id == run_id,
                    AIMessage.role == "assistant",
                )
                .order_by(AIMessage.timeline_position.asc(), AIMessage.id.asc())
                .execution_options(populate_existing=True)
            )
        )
        if len(assistant_messages) != 1:
            raise RuntimeError("AI harness 的 canonical 助手消息数量不一致")
        message = assistant_messages[0]
        events = list(
            self.db.scalars(
                select(AIRunEvent)
                .where(AIRunEvent.run_id == run_id)
                .order_by(AIRunEvent.created_at.asc())
                .execution_options(populate_existing=True)
            )
        )
        drafts = list(
            self.db.scalars(
                select(AITaskDraft)
                .where(AITaskDraft.source_run_id == run_id)
                .order_by(AITaskDraft.created_at.asc())
                .execution_options(populate_existing=True)
            )
        )
        approvals = list(
            self.db.scalars(
                select(AIApprovalRequest)
                .where(AIApprovalRequest.run_id == run_id)
                .order_by(AIApprovalRequest.created_at.asc())
                .execution_options(populate_existing=True)
            )
        )
        cards = [
            part["card"]
            for part in (message.parts or [])
            if isinstance(part, dict) and part.get("type") == "result_card" and isinstance(part.get("card"), dict)
        ]
        run_message_ids = [mid for mid in (run.message_id, message.id) if mid]
        return {
            "conversation_id": conversation_id,
            "message": serialize_ai_message(message),
            "run": serialize_ai_run(run),
            "events": [serialize_ai_run_event(event) for event in events],
            "timeline_events": [
                event.to_dict()
                for event in self.timeline_service.replay_for_run(
                    family_id=run.family_id,
                    conversation_id=conversation_id,
                    run_id=run.id,
                    message_ids=run_message_ids,
                )
            ],
            "included": {
                "result_cards": cards,
                "drafts": [serialize_ai_task_draft(draft) for draft in drafts],
                "approvals": [serialize_ai_approval_request(approval) for approval in approvals],
            },
        }

    def _tool_call_artifacts(self, result: SkillResult) -> list[dict[str, Any]]:
        artifacts: list[dict[str, Any]] = []
        for index, record in enumerate(result.tool_calls):
            if not isinstance(record, dict):
                continue
            name = str(record.get("name") or "").strip()
            if not name:
                continue
            tool_input = record.get("input") if isinstance(record.get("input"), dict) else {}
            artifacts.append(
                {
                    "id": f"tool_call:{name}:{len(artifacts) + 1}:{index + 1}",
                    "type": "tool_call",
                    "kind": "tool_call",
                    "version": 1,
                    "status": str(record.get("status") or ""),
                    "name": name,
                    "sideEffect": str(record.get("side_effect") or ""),
                    "signature": tool_signature(name, tool_input),
                    "payload": {"input": tool_input},
                }
            )
        return artifacts

    @staticmethod
    def _json_record(value: Any) -> Any:
        return jsonable_encoder(value)
