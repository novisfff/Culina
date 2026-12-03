from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
import logging
from queue import Queue
from time import perf_counter
from typing import TYPE_CHECKING, Any

from fastapi.encoders import jsonable_encoder
from langgraph.errors import GraphInterrupt
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.ai.errors import AIExecutionCancelled
from app.ai.harness.worker_pool import get_ai_run_worker_pool
from app.ai.runtime.execution_guard import GuardedChatProvider
from app.services.ai_operations.execution_scope import RunExecutionScope
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
from app.ai.observability.tracer import AIRunTracer
from app.ai.skills import SkillResult, build_workspace_skill_registry
from app.ai.workflows.checkpoint import SQLAlchemyCheckpointSaver
from app.ai.workflows.conversations import (
    require_conversation,
)
from app.ai.workflows.runner_support.assistant_result_persister import AssistantResultPersister
from app.ai.workflows.runner_support.approval_resume_handler import ApprovalResumeHandler
from app.ai.workflows.runner_support.approval_resume_preparer import ApprovalResumePreparer
from app.ai.workflows.runner_support.approval_resume import (
    approval_resume_draft_id,
    approval_resume_artifact,
    approval_resume_payload_from_metadata,
    continuation_artifact,
    continuation_from_metadata,
)
from app.ai.workflows.runner_support.approval_followup_streamer import ApprovalFollowupStreamer
from app.ai.workflows.runner_support.delta_coalescer import TextDeltaCoalescer
from app.ai.workflows.runner_support.human_input_resume_handler import HumanInputResumeHandler
from app.ai.workflows.runner_support.human_input_resume_preparer import HumanInputResumePreparer
from app.ai.workflows.runner_support.graph_state_builder import GraphStateBuilder
from app.ai.workflows.runner_support.graph_run_initializer import GraphRunInitializer
from app.ai.workflows.runner_support.attachments import (
    normalize_chat_attachments,
)
from app.ai.workflows.runner_support.message_preparation import message_summary
from app.ai.workflows.runner_support.orchestrator_node import OrchestratorNode
from app.ai.workflows.runner_support.progressive_draft_publisher import ProgressiveDraftPublisher
from app.ai.workflows.runner_support.runtime_failure_persister import RuntimeFailurePersister
from app.ai.workflows.runner_support.runner_runtime_context import RunnerRuntimeContext
from app.ai.workflows.runner_support.stream_bridge import consume_stream_graph_worker, enqueue_stream_event
from app.ai.workflows.runner_support.user_message_preparer import UserMessagePreparer
from app.ai.workflows.orchestrator.profiles import (
    ORCHESTRATOR_PROFILE_REGISTRY,
    OrchestratorProfile,
    profile_with_skill_route_hints,
    validate_orchestrator_profile_registry,
)
from app.ai.workflows.runner_support.run_summary import (
    record_approval_outcome_summary,
)
from app.ai.workflows.runner_support.run_finalizer import RunFinalizer
from app.ai.workflows.runner_support.run_status import (
    CANCELLED,
    CANCELLING,
    COMPLETED,
    FAILED,
    PENDING,
    RUNNING,
    WAITING_APPROVAL,
    WAITING_INPUT,
)
from app.ai.workflows.orchestrator.signatures import tool_signature
from app.ai.workflows.state import WorkspaceGraphState
from app.core.utils import create_id, utcnow
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIConversationEvent,
    AIMessage,
    AIRunEvent,
    AIRunTraceSpan,
    AITaskDraft,
)
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    is_run_cancellation_requested,
    is_run_cancellation_signaled,
    lock_run_for_transition,
)
from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data
from app.services.ai_operations.status import is_operation_completed
from app.services.ai_timeline import AITimelineService, TimelineMutation
from app.services.ai_revert.registry import ai_revert_adapter_registry
from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.serializers import (
    serialize_ai_approval_request,
    serialize_ai_message,
    serialize_ai_run,
    serialize_ai_run_event,
    serialize_ai_task_draft,
)

if TYPE_CHECKING:
    from app.ai.workspace_service import AIApplicationService

logger = logging.getLogger(__name__)
MAX_AGENT_ROUNDS = 30
_STREAM_DONE = object()

# Each graph node finishes its database transaction before LangGraph writes its
# independent checkpoint. Domain commits remain atomic; network dispatch finishes
# the preceding phase so heartbeat/checkpoint sessions never wait on our own fence.


def _elapsed_ms(started_at: float) -> int:
    return int((perf_counter() - started_at) * 1000)

class WorkspaceGraphRunner:
    def __init__(self, service: AIApplicationService) -> None:
        self.service = service
        self.db = service.db
        self._execution = None
        self.provider = service.provider
        self.timeline_service = AITimelineService(self.db)
        self.skill_registry = build_workspace_skill_registry()
        validate_orchestrator_profile_registry(ORCHESTRATOR_PROFILE_REGISTRY, self.skill_registry)
        self.checkpointer = SQLAlchemyCheckpointSaver(self.db)
        self.graph = self._build_graph()
        self.graph_state_builder = GraphStateBuilder()
        self.runtime_context = RunnerRuntimeContext(
            db=self.db,
            provider=self.provider,
            service=self.service,
            skill_registry=self.skill_registry,
            checkpointer=self.checkpointer,
            json_record=self._json_record,
            cancel_requested=self._cancel_requested,
            commit_stream_checkpoint=self._commit_stream_checkpoint,
            optional_stream_writer=self._optional_stream_writer,
            persistent_progress_writer=self._persistent_progress_writer,
            tracer_for_state=self._tracer_for_state,
        )
        self.graph_run_initializer = GraphRunInitializer(db=self.db)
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
            graph=self.graph,
            config_for_conversation=self._config,
            build_resume_payload=self.graph_state_builder.build_approval_resume_payload,
        )
        self.human_input_resume_preparer = HumanInputResumePreparer(
            db=self.db,
            graph=self.graph,
            config_for_conversation=self._config,
            build_resume_payload=self.graph_state_builder.build_human_input_resume_payload,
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
        )
        logger.info(
            "AI graph prepare completed family_id=%s user_id=%s conversation_id=%s run_id=%s existing=%s attachment_count=%s prepare_ms=%s",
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
            config = self._config(conversation_id)
            orchestrator_profile, initial_skill_keys = self._orchestrator_profile_for_run(
                quick_task=quick_task,
                subject=prepared["subject"],
            )
            logger.info(
                "AI graph invoke started family_id=%s user_id=%s conversation_id=%s client_run_id=%s quick_task=%s message_length=%s",
                family_id,
                user_id,
                conversation_id,
                client_run_id,
                quick_task,
                len(prompt),
            )
            try:
                output = self.graph.invoke(
                    self.graph_state_builder.build_initial_state(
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
                    ),
                    config=config,
                    durability="sync",
                )
            except Exception as exc:
                logger.exception(
                    "AI graph invoke failed family_id=%s user_id=%s conversation_id=%s run_id=%s",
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
            run_id = str(output.get("run_id") or "")
            if not run_id:
                state = self.graph.get_state(config)
                run_id = str(state.values.get("run_id") or "")
            logger.info(
                "AI graph invoke completed family_id=%s user_id=%s conversation_id=%s run_id=%s",
                family_id,
                user_id,
                conversation_id,
                run_id,
            )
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
        )
        logger.info(
            "AI graph prepare completed family_id=%s user_id=%s conversation_id=%s run_id=%s existing=%s attachment_count=%s prepare_ms=%s",
            family_id,
            user_id,
            prepared["conversation_id"],
            prepared["run_id"],
            prepared["existing"],
            len(prepared.get("attachments") or []),
            _elapsed_ms(prepare_started_at),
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
            return iter(
                [
                    (
                        "response",
                        response,
                    )
                ]
            )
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

    def _stream_prepared_user_message(
        self,
        *,
        family_id: str,
        user_id: str,
        prompt: str,
        attachments: list[dict[str, Any]],
        client_message_id: str | None,
        client_run_id: str | None,
        quick_task: str | None,
        prepared: dict[str, Any],
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
        discard_history_on_terminal: bool = False,
        emit_timeline_prelude: bool = False,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        conversation_id = str(prepared["conversation_id"])
        config = self._config(conversation_id)
        run_id = str(prepared["run_id"])
        contracts = frozenset(generation_contracts or ())
        orchestrator_profile, initial_skill_keys = self._orchestrator_profile_for_run(
            quick_task=quick_task,
            subject=prepared["subject"],
        )
        seen_event_ids: set[str] = set()
        logger.info(
            "AI graph stream started family_id=%s user_id=%s conversation_id=%s client_run_id=%s quick_task=%s message_length=%s",
            family_id,
            user_id,
            conversation_id,
            client_run_id,
            quick_task,
            len(prompt),
        )
        try:
            # Publish the canonical message-created events before any streamed
            # part/delta.  The client timeline reducer must always have a
            # durable message anchor before applying a visible mutation;
            # creating a client-only assistant placeholder here would make
            # reconnects and refreshes invent a second message identity.
            def before_graph(runner: WorkspaceGraphRunner) -> Iterator[tuple[str, dict[str, Any]]]:
                if not emit_timeline_prelude:
                    return
                message_ids = {
                    str(prepared.get("user_message_id") or ""),
                    str(prepared.get("assistant_message_id") or ""),
                }
                if not message_ids:
                    return
                created_events = list(
                    runner.db.scalars(
                        select(AIConversationEvent)
                        .where(
                            AIConversationEvent.family_id == family_id,
                            AIConversationEvent.conversation_id == conversation_id,
                            AIConversationEvent.message_id.in_(message_ids),
                            AIConversationEvent.event_type == "message.created",
                        )
                        .order_by(AIConversationEvent.sequence.asc())
                    )
                )
                for event in created_events:
                    yield ("timeline", runner.timeline_service._event_value(event).to_dict())

            def graph_stream(runner: WorkspaceGraphRunner) -> Iterator[Any]:
                return runner.graph.stream(
                    runner.graph_state_builder.build_initial_state(
                        family_id=family_id,
                        user_id=user_id,
                        conversation_id=conversation_id,
                        prompt=prompt,
                        attachments=attachments,
                        client_message_id=client_message_id,
                        client_run_id=client_run_id,
                        quick_task=quick_task,
                        subject=prepared["subject"],
                        orchestrator_profile=orchestrator_profile,
                        initial_skill_keys=initial_skill_keys,
                        run_id=run_id,
                        user_message_id=prepared["user_message_id"],
                        assistant_message_id=prepared["assistant_message_id"],
                        generation_contracts=contracts,
                    ),
                    config=config,
                    stream_mode=["updates", "custom"],
                    durability="sync",
                )

            def log_completed(final_run_id: str) -> None:
                logger.info(
                    "AI graph stream completed family_id=%s user_id=%s conversation_id=%s run_id=%s",
                    family_id,
                    user_id,
                    conversation_id,
                    final_run_id,
                )

            yield from self._stream_graph_with_response(
                graph_stream,
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                config=config,
                run_id=run_id,
                flow="user_message",
                seen_event_ids=seen_event_ids,
                on_completed=log_completed,
                before_graph=before_graph,
                discard_history_on_terminal=discard_history_on_terminal,
            )
        except GeneratorExit:
            raise
        except Exception:
            raise

    def _stream_graph_with_response(
        self,
        graph_stream: Callable[["WorkspaceGraphRunner"], Iterator[Any]],
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        config: dict[str, Any],
        run_id: str,
        flow: str,
        seen_event_ids: set[str],
        before_graph: Callable[["WorkspaceGraphRunner"], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        handle_update_extra: Callable[["WorkspaceGraphRunner"], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        require_run_id: bool = False,
        on_completed: Callable[[str], None] | None = None,
        discard_history_on_terminal: bool = False,
        resume_token: str | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        current_run_id = run_id

        def handle_update(runner: WorkspaceGraphRunner, update: Any) -> Iterator[tuple[str, dict[str, Any]]]:
            nonlocal current_run_id
            if not current_run_id:
                current_run_id = runner._run_id_from_update(update) or current_run_id
            if handle_update_extra is not None:
                yield from handle_update_extra(runner)
            if current_run_id:
                yield from runner._new_progress_events(current_run_id, seen_event_ids)

        def after_graph(runner: WorkspaceGraphRunner) -> Iterator[tuple[str, dict[str, Any]]]:
            nonlocal current_run_id
            if not current_run_id:
                state = runner.graph.get_state(config)
                current_run_id = str(state.values.get("run_id") or "")
            if not current_run_id and require_run_id:
                raise RuntimeError("LangGraph 恢复后没有运行记录")
            if current_run_id:
                yield from runner._new_progress_events(current_run_id, seen_event_ids)
            if on_completed is not None:
                on_completed(current_run_id)
            response = runner._chat_response(conversation_id, current_run_id)
            if discard_history_on_terminal:
                purge_ai_conversation_user_data(
                    runner.db,
                    family_id=family_id,
                    conversation_id=conversation_id,
                    expected_run_id=current_run_id,
                )
            yield ("response", response)

        def on_worker_exception(runner: WorkspaceGraphRunner, exc: BaseException) -> bool:
            if isinstance(exc, ExecutionLeaseLost):
                return False
            if runner._execution is not None:
                runner._execution.fence.check()
            handled = False
            if current_run_id:
                handled = runner.runtime_failure_persister.mark_failed(
                    run_id=current_run_id,
                    conversation_id=conversation_id,
                    family_id=family_id,
                    user_id=user_id,
                    error=exc,
                )
            # A handled failure has already been converted into a durable
            # success response by the stream bridge. Keep that conversation
            # available until the response is emitted; purging it here would
            # make the bridge unable to build the final snapshot. Unhandled
            # failures retain the original transient-history cleanup.
            if discard_history_on_terminal and current_run_id and not handled:
                purge_ai_conversation_user_data(
                    runner.db,
                    family_id=family_id,
                    conversation_id=conversation_id,
                    expected_run_id=current_run_id,
                )
                runner.db.commit()
            return handled

        yield from self._stream_graph_events(
            graph_stream,
            handle_update=handle_update,
            seen_event_ids=seen_event_ids,
            on_disconnect=lambda: self._keep_running_after_disconnect(current_run_id),
            before_graph=before_graph,
            after_graph=after_graph,
            on_worker_exception=on_worker_exception,
            perf_context={
                "flow": flow,
                "resume_token": resume_token,
                "family_id": family_id,
                "user_id": user_id,
                "conversation_id": conversation_id,
                "run_id": current_run_id,
            },
        )

    @staticmethod
    def _resume_command(
        *,
        resume_payload: dict[str, Any],
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> Command:
        return Command(
            update={"generation_contracts": sorted(frozenset(generation_contracts or ()))},
            resume=resume_payload,
        )

    def _resume_graph_stream(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        config: dict[str, Any],
        resume_payload: dict[str, Any],
        run_id: str,
        flow: str,
        seen_event_ids: set[str],
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
        before_graph: Callable[["WorkspaceGraphRunner"], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        handle_update_extra: Callable[["WorkspaceGraphRunner"], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        require_run_id: bool = False,
        on_completed: Callable[[str], None] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        contracts = frozenset(generation_contracts or ())

        def graph_stream(runner: WorkspaceGraphRunner) -> Iterator[Any]:
            return runner.graph.stream(
                runner._resume_command(resume_payload=resume_payload, generation_contracts=contracts),
                config=config,
                stream_mode=["updates", "custom"],
                durability="sync",
            )

        yield from self._stream_graph_with_response(
            graph_stream,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            config=config,
            run_id=run_id,
            flow=flow,
            resume_token=resume_payload.get("_resumeClaimToken"),
            seen_event_ids=seen_event_ids,
            before_graph=before_graph,
            handle_update_extra=handle_update_extra,
            require_run_id=require_run_id,
            on_completed=on_completed,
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
        ).to_dict()

    @contextmanager
    def _execution_scope(self, *, family_id: str, run_id: str, resume_token: str | None = None):
        scope = RunExecutionScope(self.db, family_id=family_id, run_id=run_id, resume_token=resume_token)
        scope.start()
        self._execution = scope
        self.checkpointer.execution_lease = scope.lease
        failed = True
        try:
            yield scope
            failed = False
        finally:
            try:
                scope.close(failed=failed)
            finally:
                self._execution = None

    def _transactional_node(self, node):
        @wraps(node)
        def execute(state):
            if self._execution is None:
                return node(state)
            try:
                self._execution.fence.check()
                result = node(state)
                self.db.commit()
                return result
            except GraphInterrupt:
                self.db.commit()
                raise
            except BaseException:
                self.db.rollback()
                raise
        return execute

    def _llm_tier_for_run(
        self,
        *,
        quick_task: str | None,
        subject: dict[str, Any] | None,
    ) -> str:
        profile = ORCHESTRATOR_PROFILE_REGISTRY.resolve(
            quick_task=quick_task,
            subject=subject,
        )
        return "fast" if profile.key == "recipe_cook_page" else "primary"

    def _bind_provider_for_run(self, *, family_id: str, run_id: str) -> None:
        """Resolve the provider from the run's durable family revision."""

        run = self.db.scalar(
            select(AIAgentRun).where(
                AIAgentRun.id == run_id,
                AIAgentRun.family_id == family_id,
            )
        )
        if run is None:
            raise FamilyModelSettingsError("family_model_run_not_found")
        if run.config_revision_id is None:
            # Only the explicit fixed test factory can produce a run without a
            # family revision. New production runs receive one before graph
            # execution in UserMessagePreparer.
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
        )
        selected_provider = selection.provider_for_tier(tier)  # type: ignore[arg-type]
        # Poll only user cancellation here. The dispatch guard mutates the
        # lease/commits a transaction and must never run on every network chunk.
        def check_stream_cancelled() -> None:
            if self._cancel_requested_throttled(run_id):
                raise AIExecutionCancelled("AI run was cancelled")
            self.flush_pending_stream_deltas(only_if_due=True)

        self.provider = (
            GuardedChatProvider(selected_provider, self._execution.before_dispatch,
                                cancel_check=check_stream_cancelled)
            if self._execution is not None else selected_provider
        )
        self.approval_followup_streamer.provider = self.provider
        self.runtime_failure_persister.provider = self.provider

    def flush_pending_stream_deltas(self, *, only_if_due: bool = False) -> None:
        for coalescer in list(self._active_delta_coalescers):
            try:
                if only_if_due:
                    coalescer.flush_if_due()
                else:
                    coalescer.flush()
            finally:
                if not coalescer.has_pending:
                    try:
                        self._active_delta_coalescers.remove(coalescer)
                    except ValueError:
                        pass

    def discard_pending_stream_deltas(self) -> None:
        for coalescer in list(self._active_delta_coalescers):
            coalescer.discard()
        self._active_delta_coalescers.clear()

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

    def _keep_running_after_disconnect(self, run_id: str | None) -> None:
        if not run_id:
            return
        logger.info("AI graph stream subscriber disconnected; keeping run active run_id=%s", run_id)

    def resume_approval(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        approval_id: str,
        decision: str,
        draft_version: int,
        values: dict[str, Any],
        comment: str | None = None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        prepared = self.approval_resume_preparer.prepare(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=decision,
            draft_version=draft_version,
            values=values,
            comment=comment,
            stream=False,
        )
        with self._execution_scope(family_id=family_id, run_id=prepared.run_id, resume_token=prepared.resume_payload.get("_resumeClaimToken")):
            self._bind_provider_for_run(family_id=family_id, run_id=prepared.run_id)
            logger.info(
                "AI graph approval resume started family_id=%s user_id=%s conversation_id=%s approval_id=%s decision=%s draft_version=%s has_snapshot=%s next=%s",
                family_id,
                user_id,
                conversation_id,
                approval_id,
                decision,
                draft_version,
                bool(prepared.snapshot.values),
                list(prepared.snapshot.next or []),
            )

            output = self.graph.invoke(
                self._resume_command(
                    resume_payload=prepared.resume_payload,
                    generation_contracts=frozenset(generation_contracts or ()),
                ),
                config=prepared.config,
                durability="sync",
            )
            result = output.get("last_decision")
            if not isinstance(result, dict):
                state = self.graph.get_state(prepared.config)
                result = state.values.get("last_decision")
            if not isinstance(result, dict):
                logger.error(
                    "AI graph approval resume missing result family_id=%s user_id=%s conversation_id=%s approval_id=%s",
                    family_id,
                    user_id,
                    conversation_id,
                    approval_id,
                )
                raise RuntimeError("LangGraph 恢复后没有生成确认结果")
            logger.info(
                "AI graph approval resume completed family_id=%s user_id=%s conversation_id=%s approval_id=%s decision=%s operation_status=%s",
                family_id,
                user_id,
                conversation_id,
                approval_id,
                decision,
                (result.get("operation") or {}).get("status") if isinstance(result.get("operation"), dict) else None,
            )
            return result

    def apply_approval_decision_fast(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        approval_id: str,
        decision: str,
        draft_version: int,
        values: dict[str, Any],
        comment: str | None = None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        require_conversation(
            self.db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="contribute",
        )
        # generation_contracts is request-scoped for resume continuations; the fast
        # decision path does not re-enter the graph, so the value is accepted for API
        # uniformity and reserved for resume/continuation callers.
        _ = frozenset(generation_contracts or ())
        result = self.service._apply_approval_decision(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=decision,
            draft_version=draft_version,
            values=values,
            comment=comment,
        )
        serialized = jsonable_encoder(result)
        approval = serialized.get("approval") if isinstance(serialized.get("approval"), dict) else {}
        draft = serialized.get("draft") if isinstance(serialized.get("draft"), dict) else {}
        operation = serialized.get("operation") if isinstance(serialized.get("operation"), dict) else None
        next_status = COMPLETED
        if approval.get("status") == PENDING:
            next_status = WAITING_APPROVAL
        elif operation is not None and not is_operation_completed(operation.get("status")):
            next_status = FAILED
        elif decision == "rejected" or self._approval_requires_orchestrator_resume(serialized):
            next_status = RUNNING
        run_id = str(approval.get("run_id") or "")
        if run_id:
            run = lock_run_for_transition(
                self.db,
                family_id=family_id,
                run_id=run_id,
            )
            if serialized.get("suppress_continuation") or cancellation_wins(
                self.db,
                run=run,
                lock_request=False,
            ):
                finalize_run_cancellation(self.db, run=run)
                next_status = CANCELLED
            else:
                run.status = next_status
            run.context_summary = record_approval_outcome_summary(
                dict(run.context_summary or {}),
                approval_status=str(approval.get("status") or decision),
                draft_type=str(draft.get("draft_type") or ""),
            )
        conversation = self.db.get(AIConversation, conversation_id)
        if conversation is not None:
            conversation.last_run_status = next_status
            context = dict(conversation.context or {})
            fast_decisions = context.get("fastApprovalDecisions") if isinstance(context.get("fastApprovalDecisions"), dict) else {}
            context["fastApprovalDecisions"] = {**fast_decisions, approval_id: serialized}
            conversation.context = self._json_record(context)
        message_id = str(approval.get("message_id") or "")
        message = self.db.get(AIMessage, message_id) if message_id else None
        if message is not None and next_status not in {CANCELLED}:
            # Approval decisions are visible mutations too.  Keep the
            # canonical assistant snapshot and event log in lock-step instead
            # of changing ``AIMessage.status`` behind the timeline's back.
            if next_status in {COMPLETED, FAILED}:
                self.timeline_service.terminal(
                    family_id=message.family_id,
                    conversation_id=message.conversation_id,
                    message_id=message.id,
                    run_id=message.run_id,
                    status=next_status,
                    created_by=user_id,
                )
            else:
                self.timeline_service.update_message_status(
                    family_id=message.family_id,
                    conversation_id=message.conversation_id,
                    message_id=message.id,
                    run_id=message.run_id,
                    status=next_status,
                    created_by=user_id,
                )
        self.db.flush()
        return serialized

    def resume_human_input(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        request_id: str,
        selected_option_ids: list[str],
        text: str | None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        prepared = self.human_input_resume_preparer.prepare(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=request_id,
            selected_option_ids=selected_option_ids,
            text=text,
            stream=False,
        )
        with self._execution_scope(family_id=family_id, run_id=prepared.run_id, resume_token=prepared.resume_payload.get("_resumeClaimToken")):
            self._bind_provider_for_run(family_id=family_id, run_id=prepared.run_id)
            output = self.graph.invoke(
                self._resume_command(
                    resume_payload=prepared.resume_payload,
                    generation_contracts=frozenset(generation_contracts or ()),
                ),
                config=prepared.config,
                durability="sync",
            )
            run_id = str(output.get("run_id") or "")
            if not run_id:
                state = self.graph.get_state(prepared.config)
                run_id = str(state.values.get("run_id") or "")
            if not run_id:
                raise RuntimeError("LangGraph 恢复后没有运行记录")
            return self._chat_response(conversation_id, run_id)


    def stream_resume_human_input(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        request_id: str,
        selected_option_ids: list[str],
        text: str | None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        prepared = self.human_input_resume_preparer.prepare(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=request_id,
            selected_option_ids=selected_option_ids,
            text=text,
            stream=True,
        )
        run_id = prepared.run_id
        contracts = frozenset(generation_contracts or ())
        logger.info(
            "AI graph human input stream resume started family_id=%s user_id=%s conversation_id=%s request_id=%s run_id=%s has_snapshot=%s next=%s",
            family_id,
            user_id,
            conversation_id,
            request_id,
            run_id,
            bool(prepared.snapshot.values),
            list(prepared.snapshot.next or []),
        )

        seen_event_ids: set[str] = set()
        emitted_human_input_part_ids: set[str] = set()

        def emit_human_input_response_part(runner: WorkspaceGraphRunner) -> Iterator[tuple[str, dict[str, Any]]]:
            for data in runner._human_input_response_message_parts(
                family_id=family_id,
                conversation_id=conversation_id,
                run_id=run_id,
                request_id=request_id,
            ):
                part = data.get("part") if isinstance(data.get("part"), dict) else {}
                part_id = str(part.get("id") or "")
                if not part_id or part_id in emitted_human_input_part_ids:
                    continue
                emitted_human_input_part_ids.add(part_id)
                yield ("message_part", data)

        try:
            def log_completed(final_run_id: str) -> None:
                logger.info(
                    "AI graph human input stream resume completed family_id=%s user_id=%s conversation_id=%s request_id=%s run_id=%s",
                    family_id,
                    user_id,
                    conversation_id,
                    request_id,
                    final_run_id,
                )

            def handle_update_extra(runner: WorkspaceGraphRunner) -> Iterator[tuple[str, dict[str, Any]]]:
                # The resume node persists the completed human-input part while
                # producing its update.  Emit it after that update, before any
                # subsequent model/tool deltas, so the live timeline matches
                # the durable message order.
                yield from emit_human_input_response_part(runner)

            yield from self._resume_graph_stream(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                config=prepared.config,
                resume_payload=prepared.resume_payload,
                run_id=run_id,
                flow="human_input_resume",
                seen_event_ids=seen_event_ids,
                generation_contracts=contracts,
                handle_update_extra=handle_update_extra,
                require_run_id=True,
                on_completed=log_completed,
            )
        except GeneratorExit:
            raise
        except Exception:
            raise


    def stream_resume_approval(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        approval_id: str,
        decision: str,
        draft_version: int,
        values: dict[str, Any],
        comment: str | None = None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        prepared = self.approval_resume_preparer.prepare(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=decision,
            draft_version=draft_version,
            values=values,
            comment=comment,
            stream=True,
        )
        run_id = prepared.run_id
        contracts = frozenset(generation_contracts or ())
        logger.info(
            "AI graph approval stream resume started family_id=%s user_id=%s conversation_id=%s approval_id=%s decision=%s draft_version=%s run_id=%s has_snapshot=%s next=%s",
            family_id,
            user_id,
            conversation_id,
            approval_id,
            decision,
            draft_version,
            run_id,
            bool(prepared.snapshot.values),
            list(prepared.snapshot.next or []),
        )

        seen_event_ids: set[str] = set()
        emitted_result_part_ids: set[str] = set()

        def emit_approval_result_parts(runner: WorkspaceGraphRunner) -> Iterator[tuple[str, dict[str, Any]]]:
            for data in runner._approval_decision_message_parts(
                family_id=family_id,
                conversation_id=conversation_id,
                approval_id=approval_id,
            ):
                part = data.get("part") if isinstance(data.get("part"), dict) else {}
                part_id = str(part.get("id") or "")
                if not part_id or part_id in emitted_result_part_ids:
                    continue
                emitted_result_part_ids.add(part_id)
                yield ("message_part", data)

        try:
            def before_graph(runner: WorkspaceGraphRunner) -> Iterator[tuple[str, dict[str, Any]]]:
                yield from emit_approval_result_parts(runner)

            def handle_update_extra(runner: WorkspaceGraphRunner) -> Iterator[tuple[str, dict[str, Any]]]:
                yield from emit_approval_result_parts(runner)

            def log_completed(final_run_id: str) -> None:
                logger.info(
                    "AI graph approval stream resume completed family_id=%s user_id=%s conversation_id=%s approval_id=%s run_id=%s",
                    family_id,
                    user_id,
                    conversation_id,
                    approval_id,
                    final_run_id,
                )

            yield from self._resume_graph_stream(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                config=prepared.config,
                resume_payload=prepared.resume_payload,
                run_id=run_id,
                flow="approval_resume",
                seen_event_ids=seen_event_ids,
                generation_contracts=contracts,
                before_graph=before_graph,
                handle_update_extra=handle_update_extra,
                on_completed=log_completed,
            )
        except GeneratorExit:
            raise
        except Exception:
            raise

    def _approval_decision_message_parts(
        self,
        *,
        family_id: str,
        conversation_id: str,
        approval_id: str,
    ) -> list[dict[str, Any]]:
        approval = self.db.scalar(
            select(AIApprovalRequest).where(
                AIApprovalRequest.id == approval_id,
                AIApprovalRequest.family_id == family_id,
                AIApprovalRequest.conversation_id == conversation_id,
            )
        )
        if approval is None or not approval.message_id:
            return []
        message = self.db.get(AIMessage, approval.message_id)
        if message is None:
            return []
        expected_card_id = f"operation-result:{approval.id}"
        events: list[dict[str, Any]] = []
        for part in message.parts or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "approval_request":
                part_approval = part.get("approval") if isinstance(part.get("approval"), dict) else {}
                if str(part_approval.get("id") or "") == approval.id and part_approval.get("status") != "pending":
                    events.append(
                        {
                            "message_id": message.id,
                            "conversation_id": conversation_id,
                            "run_id": approval.run_id,
                            "part": jsonable_encoder(part),
                        }
                    )
                continue
            if part.get("type") != "result_card":
                continue
            card = part.get("card") if isinstance(part.get("card"), dict) else {}
            data = card.get("data") if isinstance(card.get("data"), dict) else {}
            card_approval_id = data.get("approvalId") or data.get("approval_id")
            if str(card.get("id") or "") != expected_card_id and str(card_approval_id or "") != approval.id:
                continue
            events.append(
                {
                    "message_id": message.id,
                    "conversation_id": conversation_id,
                    "run_id": approval.run_id,
                    "part": jsonable_encoder(part),
                }
            )
        return events

    def _human_input_response_message_parts(
        self,
        *,
        family_id: str,
        conversation_id: str,
        run_id: str,
        request_id: str,
    ) -> list[dict[str, Any]]:
        message = self.db.scalar(
            select(AIMessage)
            .where(
                AIMessage.family_id == family_id,
                AIMessage.conversation_id == conversation_id,
                AIMessage.run_id == run_id,
                AIMessage.role == "assistant",
            )
            .order_by(AIMessage.timeline_position.asc(), AIMessage.id.asc())
            .execution_options(populate_existing=True)
        )
        if message is None:
            return []
        events: list[dict[str, Any]] = []
        for part in message.parts or []:
            if not isinstance(part, dict) or part.get("type") != "human_input_request":
                continue
            request = part.get("request") if isinstance(part.get("request"), dict) else {}
            if str(request.get("id") or "") != request_id:
                continue
            if str(part.get("status") or "pending").lower() == "pending":
                continue
            events.append(
                {
                    "message_id": message.id,
                    "conversation_id": conversation_id,
                    "run_id": run_id,
                    "part": jsonable_encoder(part),
                }
            )
        return events

    def delete_thread(self, conversation_id: str) -> None:
        self.checkpointer.delete_thread(conversation_id)

    def _build_graph(self):
        graph = StateGraph(WorkspaceGraphState)
        graph.add_node("initialize", self._transactional_node(self._initialize))
        graph.add_node("orchestrator", self._transactional_node(self._orchestrator_step))
        graph.add_node("approval_interrupt", self._transactional_node(self._approval_interrupt_step))
        graph.add_node("human_input_interrupt", self._transactional_node(self._human_input_interrupt_step))
        graph.add_node("finalize", self._transactional_node(self._finalize))
        graph.add_edge(START, "initialize")
        graph.add_edge("initialize", "orchestrator")
        graph.add_conditional_edges(
            "orchestrator",
            self._route_after_orchestrator,
            {
                "orchestrator": "orchestrator",
                "approval_interrupt": "approval_interrupt",
                "human_input_interrupt": "human_input_interrupt",
                "finalize": "finalize",
            },
        )
        graph.add_conditional_edges(
            "approval_interrupt",
            self._route_after_orchestrator,
            {
                "orchestrator": "orchestrator",
                "approval_interrupt": "approval_interrupt",
                "human_input_interrupt": "human_input_interrupt",
                "finalize": "finalize",
            },
        )
        graph.add_conditional_edges(
            "human_input_interrupt",
            self._route_after_orchestrator,
            {
                "orchestrator": "orchestrator",
                "approval_interrupt": "approval_interrupt",
                "human_input_interrupt": "human_input_interrupt",
                "finalize": "finalize",
            },
        )
        graph.add_edge("finalize", END)
        return graph.compile(checkpointer=self.checkpointer)

    def _initialize(self, state: WorkspaceGraphState) -> dict[str, Any]:
        return self.graph_run_initializer.initialize(state)

    def _orchestrator_step(self, state: WorkspaceGraphState) -> dict[str, Any]:
        return self.orchestrator_node.run(state)

    def _approval_interrupt_step(self, state: WorkspaceGraphState) -> dict[str, Any]:
        tracer = self._tracer_for_state(state)
        pending_approval_id = str(state.get("pending_approval_id") or "")
        pending = None
        if pending_approval_id:
            pending = self.db.scalar(
                select(AIApprovalRequest).where(
                    AIApprovalRequest.id == pending_approval_id,
                    AIApprovalRequest.family_id == state["family_id"],
                    AIApprovalRequest.conversation_id == state["conversation_id"],
                    AIApprovalRequest.run_id == state["run_id"],
                    AIApprovalRequest.status == PENDING,
                )
            )
        if pending is None:
            pending = self.db.scalar(
                select(AIApprovalRequest)
                .where(
                    AIApprovalRequest.family_id == state["family_id"],
                    AIApprovalRequest.conversation_id == state["conversation_id"],
                    AIApprovalRequest.run_id == state["run_id"],
                    AIApprovalRequest.status == PENDING,
                )
                .order_by(AIApprovalRequest.created_at.asc(), AIApprovalRequest.id.asc())
            )
        if pending is None:
            recorded_decision = self._pop_fast_approval_decision(state, pending_approval_id)
            if recorded_decision is not None:
                tracer.record_event(
                    "approval_resume",
                    "recorded_approval_decision",
                    payload={"pendingApprovalId": pending_approval_id, "decision": recorded_decision.get("decision")},
                )
                return self._resume_recorded_approval_decision(
                    state,
                    recorded_decision,
                    list(state.get("run_artifacts") or []),
                )
            raise LookupError("确认请求不存在")
        tracer.record_event(
            "approval_wait",
            pending.approval_type,
            status="waiting",
            payload={"approvalId": pending.id, "draftId": pending.draft_id, "approvalType": pending.approval_type},
        )
        resume = interrupt(self._approval_interrupt_payload(pending))
        tracer.record_event(
            "approval_resume",
            pending.approval_type,
            payload={"approvalId": pending.id, "resumeKeys": sorted(resume.keys()) if isinstance(resume, dict) else []},
        )
        return self._resume_pending_approval(state, pending, resume, list(state.get("run_artifacts") or []))

    def _human_input_interrupt_step(self, state: WorkspaceGraphState) -> dict[str, Any]:
        tracer = self._tracer_for_state(state)
        pending = state.get("pending_human_input") if isinstance(state.get("pending_human_input"), dict) else {}
        if not pending or not pending.get("id"):
            raise LookupError("用户补充信息请求不存在或已结束")
        tracer.record_event(
            "human_input_wait",
            str(pending.get("id") or "human_input"),
            status="waiting",
            payload={"requestId": pending.get("id"), "question": pending.get("question")},
        )
        resume = interrupt(self._human_input_interrupt_payload(state, pending))
        tracer.record_event(
            "human_input_resume",
            str(pending.get("id") or "human_input"),
            payload={"requestId": pending.get("id"), "resumeKeys": sorted(resume.keys()) if isinstance(resume, dict) else []},
        )
        return self._resume_pending_human_input(state, pending, resume, list(state.get("run_artifacts") or []))

    def _tracer_for_state(self, state: WorkspaceGraphState) -> AIRunTracer:
        trace_id = self.db.scalar(
            select(AIRunTraceSpan.trace_id)
            .where(AIRunTraceSpan.run_id == state["run_id"], AIRunTraceSpan.family_id == state["family_id"])
            .order_by(AIRunTraceSpan.started_at.asc(), AIRunTraceSpan.id.asc())
            .limit(1)
        )
        return AIRunTracer(
            db=self.db,
            family_id=state["family_id"],
            run_id=state["run_id"],
            conversation_id=state.get("conversation_id"),
            user_id=state.get("user_id"),
            trace_id=trace_id,
        )

    def _resume_pending_human_input(
        self,
        state: WorkspaceGraphState,
        pending: dict[str, Any],
        resume: Any,
        run_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self.human_input_resume_handler.resume(
            state=state,
            pending=pending,
            resume=resume,
            run_artifacts=run_artifacts,
        )

    def _resume_pending_approval(
        self,
        state: WorkspaceGraphState,
        pending: AIApprovalRequest,
        resume: Any,
        run_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self.approval_resume_handler.resume(
            state=state,
            pending=pending,
            resume=resume,
            run_artifacts=run_artifacts,
        )

    def _resume_recorded_approval_decision(
        self,
        state: WorkspaceGraphState,
        serialized: dict[str, Any],
        run_artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self.approval_resume_handler.resume_recorded_decision(
            state=state,
            serialized=serialized,
            run_artifacts=run_artifacts,
        )

    def _approval_resume_payload_from_decision(self, decision_result: dict[str, Any]) -> dict[str, Any] | None:
        draft_id = approval_resume_draft_id(decision_result)
        if not draft_id:
            return None
        draft = self.db.get(AITaskDraft, draft_id)
        if draft is None:
            return None
        metadata = draft.ai_metadata if isinstance(draft.ai_metadata, dict) else {}
        return approval_resume_payload_from_metadata(metadata)

    def _approval_has_continuation(self, decision_result: dict[str, Any]) -> bool:
        draft_id = approval_resume_draft_id(decision_result)
        draft = self.db.get(AITaskDraft, draft_id) if draft_id else None
        metadata = draft.ai_metadata if draft is not None and isinstance(draft.ai_metadata, dict) else {}
        return (
            continuation_from_metadata(metadata) is not None
            or approval_resume_payload_from_metadata(metadata) is not None
        )

    def _approval_requires_orchestrator_resume(
        self,
        decision_result: dict[str, Any],
        *,
        run: AIAgentRun | None = None,
    ) -> bool:
        """Whether approval completion still needs a model/tool turn.

        A terminal write can use the lightweight natural-language follow-up,
        but multi-skill/product-loop approvals must return to the orchestrator
        so downstream drafts and tools are still produced.
        """
        if self._approval_has_continuation(decision_result):
            return True
        if run is None:
            approval = decision_result.get("approval") if isinstance(decision_result.get("approval"), dict) else {}
            run_id = str(approval.get("run_id") or "")
            if run_id:
                run = self.db.get(AIAgentRun, run_id)
        if run is not None:
            if str(run.intent or "") == "multi_skill":
                return True
            summary = run.context_summary if isinstance(run.context_summary, dict) else {}
            routing = summary.get("routing") if isinstance(summary.get("routing"), dict) else {}
            routed_skills = routing.get("skills") if isinstance(routing.get("skills"), list) else []
            orchestrator_summary = summary.get("orchestrator") if isinstance(summary.get("orchestrator"), dict) else {}
            injected_skills = orchestrator_summary.get("injectedSkills") if isinstance(orchestrator_summary.get("injectedSkills"), list) else []
            if len({str(key) for key in [*routed_skills, *injected_skills] if str(key)}) > 1:
                return True
        draft = decision_result.get("draft") if isinstance(decision_result.get("draft"), dict) else {}
        return str(draft.get("draft_type") or draft.get("draftType") or "") in {"meal_plan", "shopping_list"}

    def _pop_fast_approval_decision(self, state: WorkspaceGraphState, approval_id: str) -> dict[str, Any] | None:
        if not approval_id:
            return None
        conversation = self.db.get(AIConversation, state["conversation_id"])
        if conversation is None:
            return None
        context = dict(conversation.context or {})
        fast_decisions = context.get("fastApprovalDecisions") if isinstance(context.get("fastApprovalDecisions"), dict) else {}
        recorded = fast_decisions.get(approval_id)
        if not isinstance(recorded, dict):
            return None
        next_fast_decisions = dict(fast_decisions)
        next_fast_decisions.pop(approval_id, None)
        if next_fast_decisions:
            context["fastApprovalDecisions"] = next_fast_decisions
        else:
            context.pop("fastApprovalDecisions", None)
        conversation.context = self._json_record(context)
        self.db.flush()
        return recorded

    def _has_fast_approval_decision(self, state: WorkspaceGraphState, approval_id: str) -> bool:
        if not approval_id:
            return False
        conversation = self.db.get(AIConversation, state["conversation_id"])
        if conversation is None:
            return False
        context = dict(conversation.context or {})
        fast_decisions = context.get("fastApprovalDecisions") if isinstance(context.get("fastApprovalDecisions"), dict) else {}
        return isinstance(fast_decisions.get(approval_id), dict)

    def _consume_resume_after_approval(
        self,
        state: WorkspaceGraphState,
        decision_result: dict[str, Any],
    ) -> dict[str, Any] | None:
        draft_id = approval_resume_draft_id(decision_result)
        draft = self.db.get(AITaskDraft, draft_id) if draft_id else None
        metadata = draft.ai_metadata if draft is not None and isinstance(draft.ai_metadata, dict) else {}
        continuation = continuation_from_metadata(metadata)
        approval = decision_result.get("approval") if isinstance(decision_result.get("approval"), dict) else {}
        if continuation is not None:
            operation = decision_result.get("operation") if isinstance(decision_result.get("operation"), dict) else {}
            entity_ids = operation.get("business_entity_ids")
            return continuation_artifact(
                run_id=state["run_id"],
                approval_id=str(approval.get("id") or ""),
                continuation=continuation,
                decision_status=str(approval.get("decision") or approval.get("status") or ""),
                business_entity_ids=(
                    [str(item) for item in entity_ids if str(item).strip()]
                    if isinstance(entity_ids, list)
                    else []
                ),
            )
        resume_payload = self._approval_resume_payload_from_decision(decision_result)
        if resume_payload is None:
            return None
        return approval_resume_artifact(
            run_id=state["run_id"],
            approval_id=str(approval.get("id") or ""),
            fallback_resume_id=create_id("resume"),
            resume_payload=resume_payload,
        )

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

    def _stream_graph_events(
        self,
        graph_stream: Callable[["WorkspaceGraphRunner"], Iterator[Any]],
        *,
        handle_update: Callable[["WorkspaceGraphRunner", Any], Iterator[tuple[str, dict[str, Any]]]],
        seen_event_ids: set[str],
        on_disconnect: Callable[[], None],
        before_graph: Callable[["WorkspaceGraphRunner"], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        after_graph: Callable[["WorkspaceGraphRunner"], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        on_worker_exception: Callable[["WorkspaceGraphRunner", BaseException], bool | None] | None = None,
        runner_factory: Callable[[], "WorkspaceGraphRunner"] | None = None,
        perf_context: dict[str, Any] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        event_queue: Queue[Any] = Queue()
        disconnected = False
        db_bind = None if runner_factory is not None else self.db.get_bind()
        bind_dialect = getattr(getattr(db_bind, "dialect", None), "name", None)
        bind_pool = getattr(db_bind, "pool", None)
        if (
            db_bind is not None
            and bind_dialect is not None
            and not (bind_dialect == "sqlite" and isinstance(bind_pool, StaticPool))
            and callable(getattr(self.db, "close", None))
        ):
            # Preparation has already committed; release the request-thread
            # pooled connection before blocking on the stream worker.
            self.db.close()

        def is_disconnected() -> bool:
            return disconnected

        def enqueue(event: str, data: dict[str, Any]) -> None:
            enqueue_stream_event(
                event_queue,
                seen_event_ids=seen_event_ids,
                is_disconnected=is_disconnected,
                event=event,
                data=data,
            )

        def _fail_unstarted_run_if_unclaimed(exc: BaseException) -> None:
            context = perf_context or {}
            ctx_family_id = context.get("family_id")
            ctx_conversation_id = context.get("conversation_id")
            ctx_run_id = context.get("run_id")
            ctx_user_id = context.get("user_id")
            if not (ctx_family_id and ctx_conversation_id and ctx_run_id and db_bind is not None):
                return
            from app.models.domain import AIRunExecutionLease

            cleanup_db = Session(
                bind=db_bind,
                autoflush=False,
                autocommit=False,
                expire_on_commit=False,
                future=True,
            )
            try:
                lease_row = cleanup_db.scalar(
                    select(AIRunExecutionLease).where(
                        AIRunExecutionLease.run_id == ctx_run_id,
                        AIRunExecutionLease.family_id == ctx_family_id,
                    )
                )
                # Only clean up if no worker ever claimed a lease for this run.
                if lease_row is not None and lease_row.worker_id is not None:
                    return
                temp_runner = WorkspaceGraphRunner(cleanup_db, self.service)
                temp_runner.runtime_failure_persister.mark_failed(
                    run_id=ctx_run_id,
                    conversation_id=ctx_conversation_id,
                    family_id=ctx_family_id,
                    user_id=ctx_user_id,
                    error=exc,
                    clear_resume_claim=True,
                )
                cleanup_db.commit()
            except Exception:
                cleanup_db.rollback()
                logger.warning(
                    "Failed to clean up unstarted AI run after pool rejection/cancel run_id=%s",
                    ctx_run_id,
                    exc_info=True,
                )
            finally:
                cleanup_db.close()

        try:
            worker_future = get_ai_run_worker_pool().submit(
                consume_stream_graph_worker,
                db_bind=db_bind,
                # A worker must rebuild its provider from the persisted run
                # snapshot. Passing a request-thread provider here would turn
                # it into a fixed test provider and silently bypass that
                # boundary after a family publishes a new revision.
                provider_factory=getattr(
                    getattr(self, "service", None),
                    "provider_factory",
                    None,
                ),
                event_queue=event_queue,
                graph_stream=graph_stream,
                handle_update=handle_update,
                enqueue=enqueue,
                is_disconnected=is_disconnected,
                before_graph=before_graph,
                after_graph=after_graph,
                on_worker_exception=on_worker_exception,
                runner_factory=runner_factory,
                perf_context=perf_context,
                stream_done_marker=_STREAM_DONE,
            )
        except Exception as submit_exc:
            _fail_unstarted_run_if_unclaimed(submit_exc)
            raise

        def _on_worker_future_done(fut) -> None:
            if fut.cancelled():
                cancel_exc = RuntimeError("ai_run_worker_pool_shutting_down")
                _fail_unstarted_run_if_unclaimed(cancel_exc)
                if not is_disconnected():
                    event_queue.put(cancel_exc)
                event_queue.put(_STREAM_DONE)

        worker_future.add_done_callback(_on_worker_future_done)
        try:
            while True:
                item = event_queue.get()
                if item is _STREAM_DONE:
                    break
                if isinstance(item, BaseException):
                    raise item
                yield item
        except GeneratorExit:
            # Client disconnect only detaches this SSE subscriber; the graph run
            # keeps executing so later polling/reconnect can observe final state.
            disconnected = True
            on_disconnect()
            raise
        finally:
            if not disconnected:
                try:
                    worker_future.result(timeout=1)
                except Exception:
                    pass

    def _optional_stream_writer(self):
        try:
            return get_stream_writer()
        except Exception:
            return None

    def _finalize(self, state: WorkspaceGraphState) -> dict[str, Any]:
        return self.run_finalizer.finalize(state)

    def _route_after_orchestrator(self, state: WorkspaceGraphState) -> str:
        if state.get("status") == RUNNING:
            if int(state.get("agent_rounds") or 0) >= MAX_AGENT_ROUNDS:
                return "finalize"
            return "orchestrator"
        if state.get("status") == WAITING_APPROVAL:
            return "approval_interrupt"
        if state.get("status") == WAITING_INPUT:
            return "human_input_interrupt"
        return "finalize"

    def _approval_interrupt_payload(self, approval: AIApprovalRequest) -> dict[str, Any]:
        return {
            "type": "approval_required",
            "conversationId": approval.conversation_id,
            "runId": approval.run_id,
            "approvalId": approval.id,
            "draftId": approval.draft_id,
            "draftVersion": approval.draft_version,
            "approval": jsonable_encoder(serialize_ai_approval_request(approval)),
        }

    def _human_input_interrupt_payload(self, state: WorkspaceGraphState, request: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "human_input_required",
            "conversationId": state["conversation_id"],
            "runId": state["run_id"],
            "requestId": request.get("id"),
            "request": jsonable_encoder(request),
        }

    def _chat_response(self, conversation_id: str, run_id: str) -> dict[str, Any]:
        run = self.db.get(AIAgentRun, run_id)
        if run is None or run.conversation_id != conversation_id:
            raise RuntimeError("LangGraph 没有创建运行记录")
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
            raise RuntimeError("LangGraph 的 canonical 助手消息数量不一致")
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

    def _new_progress_events(self, run_id: str, seen_event_ids: set[str]) -> Iterator[tuple[str, dict[str, Any]]]:
        events = list(
            self.db.scalars(
                select(AIRunEvent)
                .where(AIRunEvent.run_id == run_id)
                .order_by(AIRunEvent.created_at.asc(), AIRunEvent.id.asc())
            )
        )
        for event in events:
            if event.id in seen_event_ids:
                continue
            seen_event_ids.add(event.id)
            yield ("progress", serialize_ai_run_event(event))

    def _persistent_progress_writer(self, writer: Any, state: WorkspaceGraphState) -> Any:
        def emit(event: str, payload: dict[str, Any]) -> None:
            direct_sink = self._direct_stream_sink
            if direct_sink is not None:
                direct_sink(event, payload)
                return
            if writer is not None:
                writer({"event": event, "data": payload})

        def persist_and_emit_delta(delta_data: dict[str, Any]) -> None:
            persisted = self._persist_message_delta(state, delta_data)
            self._commit_visible_event(state, persisted, run_status="running")
            emit("message_delta", self._stream_payload(delta_data, persisted))

        coalescer = TextDeltaCoalescer(persist_and_emit=persist_and_emit_delta)

        def close_coalescer() -> None:
            try:
                self._active_delta_coalescers.remove(coalescer)
            except ValueError:
                pass

        def flush_coalescer() -> bool:
            try:
                return coalescer.flush()
            finally:
                if not coalescer.has_pending:
                    close_coalescer()

        def flush_coalescer_if_due() -> bool:
            try:
                return coalescer.flush_if_due()
            finally:
                if not coalescer.has_pending:
                    close_coalescer()

        def discard_coalescer() -> None:
            coalescer.discard()
            close_coalescer()

        def write(update: dict[str, Any]) -> None:
            event_name, data = self._custom_stream_event(update)

            if event_name == "message_delta":
                coalescer.push(data)
                if coalescer.has_pending and coalescer not in self._active_delta_coalescers:
                    self._active_delta_coalescers.append(coalescer)
                elif not coalescer.has_pending:
                    close_coalescer()
                return
            # Order barrier: flush buffered text deltas before persisting or
            # emitting any non-delta event so timeline sequence stays strict.
            flush_coalescer()
            if event_name == "message_part":
                persisted = self._persist_message_part(state, data)
                self._commit_visible_event(state, persisted, run_status="running")
                emit("message_part", self._stream_payload(data, persisted))
                return
            if event_name != "progress":
                if event_name:
                    emit(event_name, data)
                elif writer is not None:
                    writer(update)
                return

            event_id = str(data.get("id") or create_id("ai_run_event"))
            event = self.db.get(AIRunEvent, event_id)
            is_new_event = event is None
            if is_new_event:
                event = AIRunEvent(
                    id=event_id,
                    family_id=state["family_id"],
                    conversation_id=state["conversation_id"],
                    run_id=str(data.get("run_id") or state["run_id"]),
                    type=str(data.get("type") or "event"),
                    internal_code=str(data.get("internal_code") or "progress"),
                    user_message=str(data.get("user_message") or ""),
                    status=str(data.get("status") or "running"),
                    payload={},
                    created_at=utcnow(),
                )
                self.db.add(event)
            else:
                event.run_id = str(data.get("run_id") or event.run_id or state["run_id"])
                event.type = str(data.get("type") or event.type or "event")
                event.internal_code = str(data.get("internal_code") or event.internal_code or "progress")
                event.user_message = str(data.get("user_message") or event.user_message or "")
                event.status = str(data.get("status") or event.status or "running")
            serialized_event = serialize_ai_run_event(event)
            message_id = self._live_message_id(state, data)
            part = {
                "id": f"activity-{event_id}",
                "type": "run_activity",
                "activity": serialized_event,
            }
            persisted = self.timeline_service.upsert_part(
                family_id=state["family_id"],
                conversation_id=state["conversation_id"],
                message_id=message_id,
                run_id=event.run_id,
                part=jsonable_encoder(part),
                created_by=state.get("user_id"),
            )
            event.timeline_event_id = persisted.event_id
            event.timeline_sequence = persisted.sequence
            self.db.flush()
            self._commit_visible_event(state, persisted, run_status=event.status)
            serialized_event = serialize_ai_run_event(event)
            part = {**part, "activity": serialized_event}
            emit(
                "message_part",
                self._stream_payload({
                    "message_id": message_id,
                    "conversation_id": state["conversation_id"],
                    "run_id": event.run_id,
                    "part": part,
                }, persisted),
            )
            emit("progress", serialized_event)

        write.flush = flush_coalescer  # type: ignore[attr-defined]
        write.flush_if_due = flush_coalescer_if_due  # type: ignore[attr-defined]
        write.discard = discard_coalescer  # type: ignore[attr-defined]
        write.close = close_coalescer  # type: ignore[attr-defined]
        return write

    def _persist_message_delta(self, state: WorkspaceGraphState, data: dict[str, Any]) -> TimelineMutation:
        delta = str(data.get("delta") or "")
        if not delta:
            raise RuntimeError("AI 流事件缺少可见文字增量")
        message_id = self._live_message_id(state, data)
        part_id = str(data.get("part_id") or "").strip() or create_id("ai_part")
        run_id = str(data.get("run_id") or state["run_id"])
        return self.timeline_service.append_text_delta(
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            run_id=run_id,
            message_id=message_id,
            part_id=part_id,
            delta=delta,
            created_by=state.get("user_id"),
        )

    def _persist_message_part(self, state: WorkspaceGraphState, data: dict[str, Any]) -> TimelineMutation:
        part = data.get("part") if isinstance(data.get("part"), dict) else {}
        if not part:
            raise RuntimeError("AI 流事件缺少可见消息 part")
        if not str(part.get("id") or "").strip():
            part = {**part, "id": create_id("ai_part")}
        run_id = str(data.get("run_id") or state["run_id"])
        message_id = self._live_message_id(state, data)
        return self.timeline_service.upsert_part(
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            run_id=run_id,
            message_id=message_id,
            part=jsonable_encoder(part),
            created_by=state.get("user_id"),
        )

    def _commit_visible_event(
        self,
        state: WorkspaceGraphState,
        mutation: TimelineMutation,
        *,
        run_status: str,
    ) -> None:
        if self._commit_stream_checkpoint(state, run_status=run_status):
            return
        raise RuntimeError(
            f"AI timeline event {mutation.event_id} failed to commit before publication"
        )

    @staticmethod
    def _stream_payload(data: dict[str, Any], mutation: TimelineMutation) -> dict[str, Any]:
        event = mutation.event
        payload = {
            **data,
            "message_id": event.message_id,
            "conversation_id": event.conversation_id,
            "run_id": event.run_id,
            "event_id": event.event_id,
            "sequence": event.sequence,
            "timeline_event": event.to_dict(),
        }
        if event.part_id:
            payload["part_id"] = event.part_id
        return payload

    def _live_message_id(self, state: WorkspaceGraphState, data: dict[str, Any]) -> str:
        message_id = str(data.get("message_id") or state.get("assistant_message_id") or "").strip()
        if not message_id:
            raise RuntimeError("AI 流事件缺少 canonical assistant_message_id")
        return message_id

    def _commit_stream_checkpoint(self, state: WorkspaceGraphState, *, run_status: str) -> bool:
        try:
            self.db.commit()
            return True
        except Exception:
            self.db.rollback()
            logger.exception(
                "AI graph failed to persist stream checkpoint run_id=%s conversation_id=%s family_id=%s status=%s",
                state.get("run_id"),
                state.get("conversation_id"),
                state.get("family_id"),
                run_status,
            )
            return False


    def _run_id_from_update(self, update: Any) -> str:
        if not isinstance(update, dict):
            return ""
        direct = update.get("run_id")
        if isinstance(direct, str) and direct:
            return direct
        for value in update.values():
            if not isinstance(value, dict):
                continue
            candidate = value.get("run_id")
            if isinstance(candidate, str) and candidate:
                return candidate
        return ""

    def _custom_stream_event(self, update: Any) -> tuple[str, dict[str, Any]]:
        if not isinstance(update, dict):
            return "", {}
        event = update.get("event")
        data = update.get("data")
        if not isinstance(event, str) or not event:
            return "", {}
        if not isinstance(data, dict):
            return "", {}
        return event, data

    def _config(self, conversation_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": conversation_id}}
