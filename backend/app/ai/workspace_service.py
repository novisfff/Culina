from __future__ import annotations

from collections.abc import Iterator
from datetime import date
import inspect
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.pool import StaticPool

from app.ai.kitchen.context import load_agent_context
from app.ai.kitchen.recipe_drafts import (
    RecipeDraftGenerationInput,
    build_recipe_draft_messages,
    build_recipe_image_render_payload,
)
from app.ai.observability.llm_exchange import LLMExchangeRecorder
from app.ai.observability.tracer import AIRunTracer
from app.ai.runtime.execution_guard import GuardedChatProvider
from app.ai.runtime.provider import (
    BaseChatProvider,
    FamilyChatProviderFactory,
    FixedChatProviderFactory,
)
from app.ai.skills import build_workspace_skill_registry
from app.ai.tools import ToolContext, ToolExecutor, build_workspace_tool_registry
from app.ai.workflows.conversation_access import (
    ConversationCapability,
    require_ai_message_access,
    require_ai_run_access,
)
from app.ai.workflows.conversations import (
    find_active_conversation_run,
    find_idempotent_run,
    get_or_create_conversation,
    normalize_workspace_subject,
    require_conversation,
    resolve_conversation_user_id,
)
from app.ai.workflows.run_lifecycle import (
    build_regenerate_part_chat_request,
    build_retry_chat_request,
    recover_or_replay_draft_run,
)
from app.core.enums import AiMode, ModelUsageAttributionKind, ModelUsageOperationSource
from app.core.utils import create_id, utcnow
from app.models.domain import (
    AIAgentRun,
    AIApprovalRequest,
    AIConversation,
    AIMessage,
    AITaskDraft,
)
from app.services.ai_operations.approval_decisions import apply_ai_approval_decision
from app.services.ai_operations.execution_lease import ExecutionLeaseLost
from app.services.ai_operations.execution_scope import RunExecutionScope
from app.services.ai_operations.approval_requests import create_ai_draft_approval
from app.services.ai_operations.drafts import draft_preview_summary, normalize_ai_draft_payload
from app.services.ai_operations.experience import create_inventory_quick_draft_from_card, record_recommendation_selection_for_card
from app.services.ai_operations.messages import append_message_result_card, approval_decision_artifacts_for_decision
from app.services.ai_operations.recovery import load_operation_current_value
from app.services.ai_operations.registry import draft_operation_registry
from app.services.ai_operations.run_cancellation import (
    apply_run_cancellation_request,
    get_run_cancellation_result,
    record_run_cancellation_request,
    serialize_run_cancellation_result,
)
from app.services.ai_operations.run_steer import enqueue_run_steer as enqueue_run_steer_message
from app.services.ai_operations.changeset_commit import revert_changeset as revert_changeset_service
from app.ai.draft_contracts import DraftContractCapabilities
from app.services.ai_client_projection import (
    approval_contract_schema,
    project_ai_approval,
    require_viewer_contract,
)
from app.services.model_usage.types import UsageAttribution
from app.services.serializers import (
    serialize_ai_approval_request,
    serialize_ai_message,
    serialize_ai_run,
)

logger = logging.getLogger(__name__)


class AIApplicationService:
    def __init__(
        self,
        db: Session,
        provider: BaseChatProvider | None = None,
        *,
        provider_factory: Any | None = None,
    ) -> None:
        self.db = db
        if provider is not None and provider_factory is not None:
            raise ValueError("ai_provider_and_factory_are_mutually_exclusive")
        # ``provider`` is retained solely as an explicit test injection. Normal
        # application construction always resolves a family-owned provider at
        # the run boundary through ``FamilyChatProviderFactory``.
        self.provider_factory = (
            provider_factory
            if provider_factory is not None
            else (FixedChatProviderFactory(provider) if provider is not None else FamilyChatProviderFactory())
        )
        self.provider = provider

    def chat(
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
        from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

        return WorkspaceHarnessRunner(self).invoke_user_message(
            family_id=family_id,
            user_id=user_id,
            message=message,
            conversation_id=conversation_id,
            client_message_id=client_message_id,
            client_run_id=client_run_id,
            quick_task=quick_task,
            subject=subject,
            attachments=attachments,
            thinking_tier=thinking_tier,
            generation_contracts=frozenset(generation_contracts or ()),
        )

    def stream_chat(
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
        from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

        return WorkspaceHarnessRunner(self).stream_user_message(
            family_id=family_id,
            user_id=user_id,
            message=message,
            conversation_id=conversation_id,
            client_message_id=client_message_id,
            client_run_id=client_run_id,
            quick_task=quick_task,
            subject=subject,
            attachments=attachments,
            thinking_tier=thinking_tier,
            generation_contracts=frozenset(generation_contracts or ()),
            discard_history_on_terminal=discard_history_on_terminal,
            emit_timeline_prelude=emit_timeline_prelude,
        )

    def normalize_subject(self, *, family_id: str, subject: dict[str, Any] | None) -> dict[str, Any]:
        return normalize_workspace_subject(self.db, family_id=family_id, subject=subject)

    def find_idempotent_run(
        self,
        *,
        family_id: str,
        user_id: str,
        client_message_id: str | None,
        client_run_id: str | None,
    ) -> AIAgentRun | None:
        return find_idempotent_run(
            self.db,
            family_id=family_id,
            user_id=user_id,
            client_message_id=client_message_id,
            client_run_id=client_run_id,
        )

    def find_active_conversation_run(self, *, family_id: str, conversation_id: str) -> AIAgentRun | None:
        return find_active_conversation_run(self.db, family_id=family_id, conversation_id=conversation_id)

    def generate_recipe_draft(
        self,
        *,
        family_id: str,
        user_id: str,
        prompt: str,
        subject: dict[str, Any],
        generate_image: bool,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        selection = self.provider_factory.for_active_family(self.db, family_id=family_id)
        provider = selection.primary
        draft_input = RecipeDraftGenerationInput(prompt=prompt, subject=subject)
        context = load_agent_context(
            self.db,
            family_id=family_id,
            mode=AiMode.RECIPE_DRAFT,
            subject=subject,
            include_inventory=False,
            include_meal_logs=False,
        )
        system, user_prompt = build_recipe_draft_messages(context, draft_input)
        run = AIAgentRun(
            id=create_id("agent_run"),
            family_id=family_id,
            config_revision_id=selection.config_revision_id,
            agent_key="recipe_draft_agent",
            feature_key="aiRecipeDraft",
            intent="recipe_draft",
            input_summary=prompt[:255],
            context_summary=context.to_record(),
            output_summary="",
            status="running",
            model=getattr(provider, "model_name", ""),
            input={
                "prompt": prompt,
                "subject": subject,
                "responseFormat": "recipe_draft_tool_call",
                "context": context.to_record(),
            },
            output={},
            tool_calls=[],
            error=None,
            created_by=user_id,
        )
        self.db.add(run)
        self.db.flush()
        run_id = run.id
        tracer = AIRunTracer(
            db=self.db,
            family_id=family_id,
            run_id=run_id,
            conversation_id=None,
            user_id=user_id,
        )
        tracer.record_event(
            "run",
            "recipe_draft.initialize",
            payload={"subjectKeys": sorted(subject.keys()), "generateImage": generate_image},
        )
        # Claim lease, install ExecutionFence, commit the initial running record
        # + lease (releasing the DB connection before LLM network I/O), and
        # register with the shared RunHeartbeatManager via the same
        # RunExecutionScope lifecycle used by workspace chat runs.
        scope = RunExecutionScope(self.db, family_id=family_id, run_id=run_id)
        scope.start()
        guarded_provider = GuardedChatProvider(provider, scope.before_dispatch)
        db_bind = self.db.get_bind()
        bind_dialect = getattr(getattr(db_bind, "dialect", None), "name", None)
        is_sqlite_static_pool = (
            bind_dialect == "sqlite"
            and isinstance(getattr(db_bind, "pool", None), StaticPool)
        )
        release_read_tx_after_tool = not is_sqlite_static_pool
        tool_executor = ToolExecutor(
            build_workspace_tool_registry(),
            ToolContext(
                db=self.db,
                family_id=family_id,
                user_id=user_id,
                conversation_id="recipe-draft",
                run_id=run_id,
                generation_contracts=frozenset(generation_contracts or ()),
            ),
            allowed_tools={"ingredient.search", "recipe.create_draft"},
            allowed_side_effects={"read", "draft"},
        )
        recipe_tool = tool_executor.registry.get("recipe.create_draft")
        ingredient_search_tool = tool_executor.registry.get("ingredient.search")
        draft_output: dict[str, Any] | None = None

        def call_recipe_tool(name: str, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal draft_output
            if name not in {"ingredient.search", "recipe.create_draft"}:
                return {"error": f"独立菜谱生成不允许调用 {name}", "code": "unavailable_tool"}
            try:
                output = tool_executor.call(name, payload)
                if name == "recipe.create_draft":
                    draft_output = output.get("draft") if isinstance(output.get("draft"), dict) else None
                return output
            finally:
                if (
                    release_read_tx_after_tool
                    and self.db.in_transaction()
                    and not self.db.new
                    and not self.db.dirty
                    and not self.db.deleted
                ):
                    self.db.rollback()

        draft: dict[str, Any] | None = None
        image_render_payload: dict[str, Any] | None = None
        status = "failed"
        error: str | None = None
        scope_failed = True
        lease_lost = False
        try:
            try:
                provider_kwargs: dict[str, Any] = {
                    "system": system,
                    "user": user_prompt,
                    "tools": lambda: [ingredient_search_tool, recipe_tool],
                    "tool_handler": call_recipe_tool,
                    "max_rounds": 4,
                }
                if "trace_recorder" in inspect.signature(provider.generate_with_tools).parameters:
                    provider_kwargs["trace_recorder"] = LLMExchangeRecorder(
                        db=self.db,
                        family_id=family_id,
                        run_id=run_id,
                        conversation_id=None,
                        trace_id=tracer.trace_id,
                        user_id=user_id,
                        binding=getattr(provider, "binding", None),
                    )
                if "usage_attribution" in inspect.signature(provider.generate_with_tools).parameters:
                    provider_kwargs["usage_attribution"] = UsageAttribution(
                        family_id=family_id,
                        attribution_kind=ModelUsageAttributionKind.USER,
                        actor_user_id=user_id,
                        operation_source=ModelUsageOperationSource.INTERACTIVE,
                        logical_operation_id=run_id,
                    )
                result = guarded_provider.generate_with_tools(**provider_kwargs)
            except ExecutionLeaseLost:
                raise
            except Exception as exc:
                result = None
                error = str(exc)
            else:
                error = result.error

            if result is not None and result.status == "completed" and draft_output:
                draft = draft_output
                status = "completed"
                error = None
                image_render_payload = build_recipe_image_render_payload(draft) if generate_image else None
            elif result is not None and result.status == "completed":
                error = error or "model did not call recipe.create_draft"
            else:
                error = error or "AI recipe draft provider is unavailable"

            assert scope.fence is not None
            scope.fence.check(force=True)
            persisted = self.db.scalar(
                select(AIAgentRun)
                .where(AIAgentRun.id == run_id, AIAgentRun.family_id == family_id)
                .execution_options(populate_existing=True)
            )
            if persisted is not None:
                run = persisted
            run.output_summary = "已生成可编辑的菜谱草稿。" if status == "completed" else "AI 菜谱生成失败，请稍后重试。"
            run.status = status
            run.model = (result.model if result is not None else None) or getattr(provider, "model_name", "")
            run.output = {"recipeDraft": draft, "imageRenderPayload": image_render_payload}
            run.tool_calls = tool_executor.records()
            run.error = error
            self.db.flush()
            scope_failed = False
        except ExecutionLeaseLost:
            lease_lost = True
        finally:
            try:
                scope.close(failed=scope_failed)
            except ExecutionLeaseLost:
                lease_lost = True

        if lease_lost:
            try:
                persisted = self.db.scalar(
                    select(AIAgentRun)
                    .where(AIAgentRun.id == run_id, AIAgentRun.family_id == family_id)
                    .execution_options(populate_existing=True)
                )
                recovered_error = (
                    persisted.error
                    if persisted is not None and persisted.error
                    else "处理因执行租约失效而中止，模型调用结果未确认。未自动重发；手动重试可能再次计费。"
                )
            finally:
                if (
                    release_read_tx_after_tool
                    and self.db.in_transaction()
                    and not self.db.new
                    and not self.db.dirty
                    and not self.db.deleted
                ):
                    self.db.rollback()
            return {
                "draft": None,
                "agent_run_id": run_id,
                "status": "failed",
                "error": recovered_error,
                "image_render_payload": None,
            }

        return {
            "draft": draft,
            "agent_run_id": run_id,
            "status": status,
            "error": error,
            "image_render_payload": image_render_payload,
        }

    def record_recommendation_selection(
        self,
        *,
        family_id: str,
        user_id: str,
        message_id: str,
        part_id: str,
        card_id: str,
        entity_id: str,
        food_plan_item_id: str,
    ) -> AIMessage:
        require_ai_message_access(
            self.db,
            family_id=family_id,
            user_id=user_id,
            message_id=message_id,
            capability="contribute",
        )
        return record_recommendation_selection_for_card(
            self.db,
            family_id=family_id,
            user_id=user_id,
            message_id=message_id,
            part_id=part_id,
            card_id=card_id,
            entity_id=entity_id,
            food_plan_item_id=food_plan_item_id,
        )

    def create_inventory_quick_draft(
        self,
        *,
        family_id: str,
        user_id: str,
        message_id: str,
        part_id: str,
        card_id: str,
        item_id: str,
        action: str,
    ) -> AIMessage:
        require_ai_message_access(
            self.db,
            family_id=family_id,
            user_id=user_id,
            message_id=message_id,
            capability="contribute",
        )
        return create_inventory_quick_draft_from_card(
            self.db,
            family_id=family_id,
            user_id=user_id,
            message_id=message_id,
            part_id=part_id,
            card_id=card_id,
            item_id=item_id,
            action=action,
            create_draft_approval=self._create_draft_approval,
        )

    def pending_approvals(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        viewer_capabilities: DraftContractCapabilities | None = None,
    ) -> list[dict[str, Any]]:
        self._require_conversation(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="view",
        )
        capabilities = viewer_capabilities or DraftContractCapabilities(values=frozenset())
        approvals = list(
            self.db.scalars(
                select(AIApprovalRequest)
                .where(
                    AIApprovalRequest.family_id == family_id,
                    AIApprovalRequest.conversation_id == conversation_id,
                    AIApprovalRequest.status == "pending",
                )
                .order_by(AIApprovalRequest.created_at.asc())
            )
        )
        for item in approvals:
            require_viewer_contract(approval_contract_schema(item), capabilities)
        return [
            project_ai_approval(serialize_ai_approval_request(item), capabilities)
            for item in approvals
        ]

    def require_approval_viewer_contract(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        approval_id: str,
        capabilities: DraftContractCapabilities,
    ) -> AIApprovalRequest:
        self._require_conversation(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="contribute",
        )
        approval = self.db.scalar(
            select(AIApprovalRequest).where(
                AIApprovalRequest.id == approval_id,
                AIApprovalRequest.family_id == family_id,
                AIApprovalRequest.conversation_id == conversation_id,
            )
        )
        if approval is None:
            raise LookupError("审批请求不存在")
        require_viewer_contract(approval_contract_schema(approval), capabilities)
        return approval

    def record_run_cancellation(self, *, family_id: str, user_id: str, run_id: str) -> dict[str, Any]:
        request = record_run_cancellation_request(
            self.db,
            family_id=family_id,
            user_id=user_id,
            run_id=run_id,
        )
        return {"run_id": request.run_id, "status": request.status}

    def apply_run_cancellation(self, *, family_id: str, user_id: str, run_id: str) -> dict[str, Any]:
        return serialize_run_cancellation_result(
            apply_run_cancellation_request(
                self.db,
                family_id=family_id,
                user_id=user_id,
                run_id=run_id,
            )
        )

    def get_run_cancellation(self, *, family_id: str, user_id: str, run_id: str) -> dict[str, Any]:
        return serialize_run_cancellation_result(
            get_run_cancellation_result(
                self.db,
                family_id=family_id,
                user_id=user_id,
                run_id=run_id,
            )
        )

    def enqueue_run_steer(
        self,
        *,
        family_id: str,
        user_id: str,
        run_id: str,
        content: str,
        client_message_id: str,
    ) -> dict[str, Any]:
        return enqueue_run_steer_message(
            self.db,
            family_id=family_id,
            user_id=user_id,
            run_id=run_id,
            content=content,
            client_message_id=client_message_id,
        )

    def prepare_retry_run(
        self,
        *,
        family_id: str,
        user_id: str,
        run_id: str,
    ) -> tuple[str, dict[str, Any]]:
        require_ai_run_access(
            self.db,
            family_id=family_id,
            user_id=user_id,
            run_id=run_id,
            capability="contribute",
        )
        draft_resolution = recover_or_replay_draft_run(
            self.db,
            family_id=family_id,
            actor_user_id=user_id,
            run_id=run_id,
        )
        if draft_resolution is not None:
            from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

            return (
                "draft_replay",
                WorkspaceHarnessRunner(self)._chat_response(
                    draft_resolution.conversation_id,
                    draft_resolution.run_id,
                ),
            )
        retry_request = build_retry_chat_request(self.db, family_id=family_id, run_id=run_id)
        return ("chat", retry_request)

    def retry_run(
        self,
        *,
        family_id: str,
        user_id: str,
        run_id: str,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        mode, prepared = self.prepare_retry_run(
            family_id=family_id,
            user_id=user_id,
            run_id=run_id,
        )
        if mode == "draft_replay":
            return prepared
        return self.chat(
            family_id=family_id,
            user_id=user_id,
            message=prepared["message"],
            conversation_id=prepared["conversation_id"],
            client_message_id=prepared["client_message_id"],
            quick_task=prepared["quick_task"],
            subject=prepared["subject"],
            generation_contracts=frozenset(generation_contracts or ()),
        )

    def regenerate_part(
        self,
        *,
        family_id: str,
        user_id: str,
        message_id: str,
        part_id: str,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
    ) -> dict[str, Any]:
        require_ai_message_access(
            self.db,
            family_id=family_id,
            user_id=user_id,
            message_id=message_id,
            capability="contribute",
        )
        regenerate_request = build_regenerate_part_chat_request(
            self.db,
            family_id=family_id,
            message_id=message_id,
            part_id=part_id,
        )
        return self.chat(
            family_id=family_id,
            user_id=user_id,
            message=regenerate_request["message"],
            conversation_id=regenerate_request["conversation_id"],
            client_message_id=regenerate_request["client_message_id"],
            quick_task=regenerate_request["quick_task"],
            subject=regenerate_request["subject"],
            generation_contracts=frozenset(generation_contracts or ()),
        )

    def decide_approval(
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
        changeset_version: int | None = None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
        viewer_capabilities: DraftContractCapabilities | None = None,
    ) -> dict[str, Any]:
        from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

        self._require_conversation(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="contribute",
        )
        if viewer_capabilities is not None:
            self.require_approval_viewer_contract(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                approval_id=approval_id,
                capabilities=viewer_capabilities,
            )
        return WorkspaceHarnessRunner(self).apply_approval_decision_fast(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=decision,
            draft_version=draft_version,
            changeset_version=changeset_version,
            values=values,
            comment=comment,
            generation_contracts=frozenset(generation_contracts or ()),
        )

    def stream_approval_decision(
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
        changeset_version: int | None = None,
        generation_contracts: frozenset[str] | set[str] | list[str] | None = None,
        viewer_capabilities: DraftContractCapabilities | None = None,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

        self._require_conversation(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="contribute",
        )
        if viewer_capabilities is not None:
            self.require_approval_viewer_contract(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation_id,
                approval_id=approval_id,
                capabilities=viewer_capabilities,
            )
        return WorkspaceHarnessRunner(self).stream_resume_approval(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=decision,
            draft_version=draft_version,
            changeset_version=changeset_version,
            values=values,
            comment=comment,
            generation_contracts=frozenset(generation_contracts or ()),
        )

    def revert_changeset(
        self,
        *,
        family_id: str,
        actor_user_id: str,
        actor_role: Any,
        changeset_id: str,
        client_request_id: str,
    ) -> dict[str, Any]:
        return revert_changeset_service(
            self.db,
            family_id=family_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            changeset_id=changeset_id,
            client_request_id=client_request_id,
            now=utcnow(),
        )

    def respond_human_input(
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
        from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

        self._require_conversation(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="contribute",
        )
        return WorkspaceHarnessRunner(self).resume_human_input(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=request_id,
            selected_option_ids=selected_option_ids,
            text=text,
            generation_contracts=frozenset(generation_contracts or ()),
        )

    def stream_human_input_response(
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
        from app.ai.harness.workspace_runner import WorkspaceHarnessRunner

        self._require_conversation(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="contribute",
        )
        return WorkspaceHarnessRunner(self).stream_resume_human_input(
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=request_id,
            selected_option_ids=selected_option_ids,
            text=text,
            generation_contracts=frozenset(generation_contracts or ()),
        )

    def _apply_approval_decision(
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
        changeset_version: int | None = None,
    ) -> dict[str, Any]:
        return apply_ai_approval_decision(
            self.db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            approval_id=approval_id,
            decision=decision,
            draft_version=draft_version,
            changeset_version=changeset_version,
            values=values,
            resolve_user_id=self._resolve_conversation_user_id,
            comment=comment,
        )

    def _get_or_create_conversation(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str | None,
        prompt: str,
        quick_task: str | None,
    ) -> AIConversation:
        return get_or_create_conversation(
            self.db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            prompt=prompt,
            quick_task=quick_task,
        )

    def _require_conversation(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        capability: ConversationCapability = "view",
    ) -> AIConversation:
        return require_conversation(
            self.db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability=capability,
        )

    def _resolve_conversation_user_id(self, conversation_id: str) -> str | None:
        return resolve_conversation_user_id(self.db, conversation_id)

    def _create_draft_approval(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        message_id: str,
        run_id: str | None,
        draft_payload: dict[str, Any],
    ) -> tuple[AITaskDraft, AIApprovalRequest]:
        draft_type = str(draft_payload.get("draft_type") or "")
        if not draft_operation_registry.supports(draft_type):
            raise ValueError("暂不支持的草稿类型")
        payload = self._validate_draft_payload(
            draft_type=draft_type,
            family_id=family_id,
            conversation_id=conversation_id,
            payload=dict(draft_payload.get("payload") or {}),
        )
        summary = self._draft_preview_summary(draft_type, payload)
        continuation = draft_payload.get("continuation") if isinstance(draft_payload.get("continuation"), dict) else {}
        ai_metadata = {
            "toolName": str(draft_payload.get("tool") or ""),
            **({"continuation": continuation} if continuation else {}),
        }
        intent_validation = (
            draft_payload.get("intent_evidence_validation")
            if isinstance(draft_payload.get("intent_evidence_validation"), dict)
            else None
        )
        return create_ai_draft_approval(
            self.db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=message_id,
            run_id=run_id,
            draft_type=draft_type,
            schema_version=draft_payload.get("schema_version"),
            payload=payload,
            preview_summary=summary,
            ai_metadata=ai_metadata,
            intent_clarity=(
                str(intent_validation.get("clarity") or "inferred")
                if intent_validation is not None
                else None
            ),
            intent_evidence_json=intent_validation,
        )

    def _operation_current_value(self, *, family_id: str, draft_type: str, target_id: str) -> dict[str, Any] | None:
        return load_operation_current_value(
            self.db,
            family_id=family_id,
            draft_type=draft_type,
            target_id=target_id,
        )

    def _validate_draft_payload(self, *, draft_type: str, family_id: str, conversation_id: str, payload: Any) -> dict[str, Any]:
        return normalize_ai_draft_payload(
            self.db,
            draft_type=draft_type,
            family_id=family_id,
            user_id=self._resolve_conversation_user_id(conversation_id),
            conversation_id=conversation_id,
            payload=payload,
        )

    def _draft_preview_summary(self, draft_type: str, payload: dict[str, Any]) -> str:
        return draft_preview_summary(draft_type, payload)

    def _append_message_result_card(self, decision_result: dict[str, Any]) -> None:
        append_message_result_card(self.db, decision_result=decision_result)

    def _approval_decision_artifacts(self, decision_result: dict[str, Any]) -> list[dict[str, Any]]:
        return approval_decision_artifacts_for_decision(decision_result)
