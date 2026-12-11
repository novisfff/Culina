"""Worker-pool streaming bridge & timeline progress persistence mixin for `WorkspaceHarnessRunner`.

ORM allowlist: strictly limited to `AI_HARNESS_ALLOWED_ORM_MODELS`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
import logging
from queue import Empty as QueueEmpty, Queue
import sys
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.ai.harness.worker_pool import get_ai_run_worker_pool
from app.ai.harness.workspace_state import (
    WorkspaceRunState,
    load_suspended_run_state,
)
from app.ai.harness.workspace_state_machine import _ACTIVE_STREAM_WRITER
from app.ai.workflows.runner_support.delta_coalescer import TextDeltaCoalescer
from app.ai.workflows.runner_support.human_input_resume_claim import (
    clear_stream_resume_claim,
    current_stream_resume_claim,
)
from app.ai.workflows.runner_support.stream_bridge import (
    consume_stream_graph_worker,
    enqueue_stream_event,
)
from app.core.utils import create_id, utcnow
from app.models.domain import (
    AIAgentRun,
    AIConversationEvent,
    AIRunEvent,
    AIRunExecutionLease,
)
from app.services.ai_contracts.run_status import (
    RUNNING,
    TERMINAL_RUN_STATUSES,
    WAITING_APPROVAL,
    WAITING_INPUT,
)
from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
from app.services.ai_timeline import AITimelineService, TimelineMutation
from app.services.serializers import serialize_ai_run_event

logger = logging.getLogger("app.ai.harness.workspace_runner")
_STREAM_DONE = object()
_STREAM_KEEPALIVE_EVENT = "_keepalive"
_STREAM_KEEPALIVE_TIMEOUT_SECONDS = 15.0


def _runner_facade_attr(name: str, default: Any) -> Any:
    facade = sys.modules.get("app.ai.harness.workspace_runner")
    if facade is not None and hasattr(facade, name):
        return getattr(facade, name)
    return default


class _WorkspaceStreamingMixin:
    """Streaming worker bridge, delta coalescing, and live timeline/progress persistence."""

    db: Session
    service: Any
    timeline_service: AITimelineService
    _active_delta_coalescers: list[TextDeltaCoalescer]
    _direct_stream_sink: Any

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
        run_id = str(prepared["run_id"])
        contracts = frozenset(generation_contracts or ())
        orchestrator_profile, initial_skill_keys = self._orchestrator_profile_for_run(
            quick_task=quick_task,
            subject=prepared["subject"],
        )
        seen_event_ids: set[str] = set()

        def before_graph(runner: Any) -> Iterator[tuple[str, dict[str, Any]]]:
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

        def graph_stream(runner: Any) -> Iterator[Any]:
            initial_state = runner.run_state_builder.build_initial_state(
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
                thinking_tier=str(prepared.get("thinking_tier") or "standard"),
            )
            return runner._iter_state_machine(
                initial_state=initial_state,
                start_node="initialize",
            )

        yield from self._stream_graph_with_response(
            graph_stream,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            run_id=run_id,
            flow="user_message",
            seen_event_ids=seen_event_ids,
            before_graph=before_graph,
            discard_history_on_terminal=discard_history_on_terminal,
        )

    def _stream_graph_with_response(
        self,
        graph_stream: Callable[[Any], Iterator[Any]],
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        run_id: str,
        flow: str,
        seen_event_ids: set[str],
        before_graph: Callable[[Any], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        handle_update_extra: Callable[[Any], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        require_run_id: bool = False,
        on_completed: Callable[[str], None] | None = None,
        discard_history_on_terminal: bool = False,
        resume_token: str | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        current_run_id = run_id

        def handle_update(runner: Any, update: Any) -> Iterator[tuple[str, dict[str, Any]]]:
            nonlocal current_run_id
            if not current_run_id:
                current_run_id = runner._run_id_from_update(update) or current_run_id
            if handle_update_extra is not None:
                yield from handle_update_extra(runner)
            if current_run_id:
                yield from runner._new_progress_events(current_run_id, seen_event_ids)

        def after_graph(runner: Any) -> Iterator[tuple[str, dict[str, Any]]]:
            nonlocal current_run_id
            if not current_run_id and require_run_id:
                raise RuntimeError("AI harness 恢复后没有运行记录")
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

        def on_worker_exception(runner: Any, exc: BaseException) -> bool:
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
            if discard_history_on_terminal and current_run_id and not handled:
                purge_ai_conversation_user_data(
                    runner.db,
                    family_id=family_id,
                    conversation_id=conversation_id,
                    expected_run_id=current_run_id,
                )
                runner.db.commit()
            return handled

        yield from self._stream_harness_events(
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

    def _resume_graph_stream(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        resume_payload: dict[str, Any],
        run_id: str,
        flow: str,
        seen_event_ids: set[str],
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
        before_graph: Callable[[Any], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        handle_update_extra: Callable[[Any], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        require_run_id: bool = False,
        on_completed: Callable[[str], None] | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        contracts = sorted(frozenset(generation_contracts or ()))

        def graph_stream(runner: Any) -> Iterator[Any]:
            snapshot = load_suspended_run_state(
                runner.db,
                family_id=family_id,
                conversation_id=conversation_id,
                run_id=run_id,
            )
            if not snapshot.values or not snapshot.next:
                raise RuntimeError("AI harness 恢复缺少挂起状态")
            resumed_state = runner._merge_resumed_state(
                snapshot.values,
                generation_contracts=contracts,
            )
            return runner._iter_state_machine(
                initial_state=resumed_state,
                start_node=snapshot.next[0],
                resume_payload=resume_payload,
            )

        yield from self._stream_graph_with_response(
            graph_stream,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            run_id=run_id,
            flow=flow,
            resume_token=resume_payload.get("_resumeClaimToken"),
            seen_event_ids=seen_event_ids,
            before_graph=before_graph,
            handle_update_extra=handle_update_extra,
            require_run_id=require_run_id,
            on_completed=on_completed,
        )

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

    def _keep_running_after_disconnect(self, run_id: str | None) -> None:
        if not run_id:
            return
        logger.info("AI harness stream subscriber disconnected; keeping run active run_id=%s", run_id)

    def _stream_harness_events(
        self,
        graph_stream: Callable[[Any], Iterator[Any]],
        *,
        handle_update: Callable[[Any, Any], Iterator[tuple[str, dict[str, Any]]]],
        seen_event_ids: set[str],
        on_disconnect: Callable[[], None],
        before_graph: Callable[[Any], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        after_graph: Callable[[Any], Iterator[tuple[str, dict[str, Any]]]] | None = None,
        on_worker_exception: Callable[[Any, BaseException], bool | None] | None = None,
        runner_factory: Callable[[], Any] | None = None,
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
            cleanup_db = Session(
                bind=db_bind,
                autoflush=False,
                autocommit=False,
                expire_on_commit=False,
                future=True,
            )
            try:
                lease_row = cleanup_db.scalar(
                    select(AIRunExecutionLease)
                    .where(
                        AIRunExecutionLease.run_id == ctx_run_id,
                        AIRunExecutionLease.family_id == ctx_family_id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if lease_row is not None and lease_row.worker_id is not None:
                    cleanup_db.rollback()
                    return
                locked_run = cleanup_db.scalar(
                    select(AIAgentRun)
                    .where(
                        AIAgentRun.id == ctx_run_id,
                        AIAgentRun.family_id == ctx_family_id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if locked_run is None:
                    cleanup_db.rollback()
                    return
                expected_token = str(context.get("resume_token") or "").strip()
                active_claim = current_stream_resume_claim(locked_run)
                active_token = (
                    str(active_claim.get("token") or "").strip()
                    if isinstance(active_claim, dict)
                    else ""
                )
                should_clear_claim = active_claim is not None and (
                    (bool(expected_token) and active_token == expected_token)
                    or (not expected_token and not active_token)
                )
                if active_claim is not None and not should_clear_claim:
                    cleanup_db.rollback()
                    return
                if locked_run.status in {WAITING_APPROVAL, WAITING_INPUT, *TERMINAL_RUN_STATUSES} or (
                    context.get("flow") == "approval_resume"
                    and locked_run.status == RUNNING
                    and bool((locked_run.execution_state or {}).get("nextNode"))
                ):
                    if should_clear_claim:
                        clear_stream_resume_claim(locked_run)
                        cleanup_db.commit()
                    else:
                        cleanup_db.rollback()
                    return
                if should_clear_claim:
                    clear_stream_resume_claim(locked_run)
                    cleanup_db.commit()
                else:
                    cleanup_db.rollback()
                from app.ai.workspace_service import AIApplicationService

                temp_service = AIApplicationService(
                    cleanup_db,
                    provider_factory=getattr(self.service, "provider_factory", None),
                )
                runner_cls = _runner_facade_attr("WorkspaceHarnessRunner", self.__class__)
                temp_runner = runner_cls(temp_service)
                temp_runner.runtime_failure_persister.mark_failed(
                    run_id=ctx_run_id,
                    conversation_id=ctx_conversation_id,
                    family_id=ctx_family_id,
                    user_id=ctx_user_id or "",
                    error=exc,
                )
            except Exception:
                cleanup_db.rollback()
                logger.warning(
                    "Failed to clean up unstarted AI run after pool rejection/cancel run_id=%s",
                    ctx_run_id,
                    exc_info=True,
                )
            finally:
                cleanup_db.close()

        worker_pool_fn = _runner_facade_attr("get_ai_run_worker_pool", get_ai_run_worker_pool)
        stream_worker_fn = _runner_facade_attr("consume_stream_graph_worker", consume_stream_graph_worker)
        try:
            worker_future = worker_pool_fn().submit(
                stream_worker_fn,
                db_bind=db_bind,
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

        def _on_worker_future_done(fut: Any) -> None:
            if fut.cancelled():
                cancel_exc = RuntimeError("ai_run_worker_pool_shutting_down")
                _fail_unstarted_run_if_unclaimed(cancel_exc)
                if not is_disconnected():
                    event_queue.put(cancel_exc)
                event_queue.put(_STREAM_DONE)

        worker_future.add_done_callback(_on_worker_future_done)
        try:
            while True:
                try:
                    item = event_queue.get(timeout=_STREAM_KEEPALIVE_TIMEOUT_SECONDS)
                except QueueEmpty:
                    yield (_STREAM_KEEPALIVE_EVENT, {})
                    continue
                if item is _STREAM_DONE:
                    break
                if isinstance(item, BaseException):
                    raise item
                yield item
        except GeneratorExit:
            disconnected = True
            on_disconnect()
            raise
        finally:
            if not disconnected:
                try:
                    worker_future.result(timeout=1)
                except Exception:
                    pass

    def _optional_stream_writer(self) -> Any:
        active = _ACTIVE_STREAM_WRITER.get()
        if active is not None:
            return active
        direct_sink = getattr(self, "_direct_stream_sink", None)
        if direct_sink is None:
            return None

        def _sink_writer(payload: Any) -> None:
            event, data = self._custom_stream_event(payload)
            if event:
                direct_sink(event, data)

        return _sink_writer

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

    def _persistent_progress_writer(self, writer: Any, state: WorkspaceRunState) -> Any:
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

        def persist_and_emit_reasoning_delta(delta_data: dict[str, Any]) -> None:
            persisted = self._persist_reasoning_delta(state, delta_data)
            self._commit_visible_event(state, persisted, run_status="running")
            emit("reasoning_delta", self._stream_payload(delta_data, persisted))

        coalescer = TextDeltaCoalescer(persist_and_emit=persist_and_emit_delta)
        reasoning_coalescer = TextDeltaCoalescer(persist_and_emit=persist_and_emit_reasoning_delta)

        def close_coalescer_item(target: TextDeltaCoalescer) -> None:
            try:
                self._active_delta_coalescers.remove(target)
            except ValueError:
                pass

        def close_coalescer() -> None:
            close_coalescer_item(coalescer)
            close_coalescer_item(reasoning_coalescer)

        def flush_reasoning_coalescer() -> bool:
            try:
                return reasoning_coalescer.flush()
            finally:
                if not reasoning_coalescer.has_pending:
                    close_coalescer_item(reasoning_coalescer)

        def flush_text_coalescer() -> bool:
            try:
                return coalescer.flush()
            finally:
                if not coalescer.has_pending:
                    close_coalescer_item(coalescer)

        def flush_coalescer() -> bool:
            flushed_reasoning = flush_reasoning_coalescer()
            flushed_text = flush_text_coalescer()
            return flushed_reasoning or flushed_text

        def flush_coalescer_if_due() -> bool:
            flushed_reasoning = False
            flushed_text = False
            try:
                flushed_reasoning = reasoning_coalescer.flush_if_due()
            finally:
                if not reasoning_coalescer.has_pending:
                    close_coalescer_item(reasoning_coalescer)
            try:
                flushed_text = coalescer.flush_if_due()
            finally:
                if not coalescer.has_pending:
                    close_coalescer_item(coalescer)
            return flushed_reasoning or flushed_text

        def discard_coalescer() -> None:
            coalescer.discard()
            reasoning_coalescer.discard()
            close_coalescer()

        def write(update: dict[str, Any]) -> None:
            event_name, data = self._custom_stream_event(update)

            if event_name == "message_delta":
                flush_reasoning_coalescer()
                coalescer.push(data)
                if coalescer.has_pending and coalescer not in self._active_delta_coalescers:
                    self._active_delta_coalescers.append(coalescer)
                elif not coalescer.has_pending:
                    close_coalescer_item(coalescer)
                return
            if event_name == "reasoning_delta":
                flush_text_coalescer()
                reasoning_coalescer.push(data)
                if reasoning_coalescer.has_pending and reasoning_coalescer not in self._active_delta_coalescers:
                    self._active_delta_coalescers.append(reasoning_coalescer)
                elif not reasoning_coalescer.has_pending:
                    close_coalescer_item(reasoning_coalescer)
                return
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
            event_payload = dict(data["payload"]) if isinstance(data.get("payload"), dict) else {}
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
                    payload=event_payload,
                    created_at=utcnow(),
                )
                self.db.add(event)
            else:
                event.run_id = str(data.get("run_id") or event.run_id or state["run_id"])
                event.type = str(data.get("type") or event.type or "event")
                event.internal_code = str(data.get("internal_code") or event.internal_code or "progress")
                event.user_message = str(data.get("user_message") or event.user_message or "")
                event.status = str(data.get("status") or event.status or "running")
                if event_payload:
                    event.payload = event_payload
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
            self.db.flush()
            self._commit_visible_event(state, persisted, run_status=event.status)
            serialized_event = serialize_ai_run_event(event)
            part = {**part, "activity": serialized_event}
            emit(
                "message_part",
                self._stream_payload(
                    {
                        "message_id": message_id,
                        "conversation_id": state["conversation_id"],
                        "run_id": event.run_id,
                        "part": part,
                    },
                    persisted,
                ),
            )
            emit("progress", serialized_event)

        write.flush = flush_coalescer  # type: ignore[attr-defined]
        write.flush_if_due = flush_coalescer_if_due  # type: ignore[attr-defined]
        write.discard = discard_coalescer  # type: ignore[attr-defined]
        write.close = close_coalescer  # type: ignore[attr-defined]
        return write

    def _persist_message_delta(self, state: WorkspaceRunState, data: dict[str, Any]) -> TimelineMutation:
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

    def _persist_reasoning_delta(self, state: WorkspaceRunState, data: dict[str, Any]) -> TimelineMutation:
        delta = str(data.get("delta") or "")
        if not delta:
            raise RuntimeError("AI 流事件缺少思考增量")
        message_id = self._live_message_id(state, data)
        part_id = str(data.get("part_id") or "").strip() or create_id("ai_part")
        run_id = str(data.get("run_id") or state["run_id"])
        return self.timeline_service.append_reasoning_delta(
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            run_id=run_id,
            message_id=message_id,
            part_id=part_id,
            delta=delta,
            created_by=state.get("user_id"),
        )

    def _persist_message_part(self, state: WorkspaceRunState, data: dict[str, Any]) -> TimelineMutation:
        part = data.get("part") if isinstance(data.get("part"), dict) else {}
        if not part:
            raise RuntimeError("AI 流事件缺少可见消息 part")
        if not str(part.get("id") or "").strip():
            part = {**part, "id": create_id("ai_part")}
        run_id = str(data.get("run_id") or state["run_id"])
        message_id = self._live_message_id(state, data)
        event_id = str(data.get("event_id") or "").strip() or None
        return self.timeline_service.upsert_part(
            family_id=state["family_id"],
            conversation_id=state["conversation_id"],
            run_id=run_id,
            message_id=message_id,
            part=jsonable_encoder(part),
            created_by=state.get("user_id"),
            event_id=event_id,
        )

    def _commit_visible_event(
        self,
        state: WorkspaceRunState,
        mutation: TimelineMutation,
        *,
        run_status: str,
    ) -> None:
        if self._commit_stream_checkpoint(state, run_status=run_status):
            return
        raise RuntimeError(f"AI timeline event {mutation.event_id} failed to commit before publication")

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

    def _live_message_id(self, state: WorkspaceRunState, data: dict[str, Any]) -> str:
        message_id = str(data.get("message_id") or state.get("assistant_message_id") or "").strip()
        if not message_id:
            raise RuntimeError("AI 流事件缺少 canonical assistant_message_id")
        return message_id

    def _commit_stream_checkpoint(self, state: WorkspaceRunState, *, run_status: str) -> bool:
        try:
            self.db.commit()
            return True
        except ExecutionLeaseLost:
            self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            logger.exception(
                "AI harness failed to persist stream checkpoint run_id=%s conversation_id=%s family_id=%s status=%s",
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
