from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
import logging
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.services.ai_contracts.errors import AIConflictError
from app.ai.workflows.conversations import (
    ACTIVE_CONVERSATION_RUN_STATUSES,
    find_active_conversation_run,
    find_idempotent_run,
    get_or_create_conversation,
    normalize_workspace_subject,
)
from app.ai.workflows.orchestrator.profiles import ORCHESTRATOR_PROFILE_REGISTRY
from app.ai.workflows.runner_support.attachments import (
    attachment_summaries,
    build_user_message_parts,
)
from app.ai.workflows.runner_support.message_parts import text_message_part
from app.services.ai_contracts.run_status import CANCELLED
from app.ai.workflows.timeline import build_orchestrator_conversation
from app.core.utils import create_id, utcnow
from app.models.domain import AIAgentRun, AIConversation, AIMessage, MediaAsset
from app.services.ai_timeline import AITimelineService
from app.services.ai_operations.run_cancellation import (
    consume_precreated_run_cancellation,
    finalize_run_cancellation,
)
from app.services.family_model_settings.reasoning_profile import normalize_thinking_tier
from app.services.media import active_media_asset_condition

logger = logging.getLogger("app.ai.harness.workspace_runner")


@dataclass
class PreparedUserMessage:
    existing: bool
    conversation_id: str
    run_id: str
    user_message_id: str | None
    assistant_message_id: str
    subject: dict[str, Any]
    attachments: list[dict[str, Any]]
    thinking_tier: str = "standard"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class UserMessagePreparer:
    def __init__(
        self,
        *,
        db: Session,
        provider_factory: Any,
        json_record: Callable[[Any], Any],
    ) -> None:
        self.db = db
        self.provider_factory = provider_factory
        self.json_record = json_record
        self.timeline = AITimelineService(db)

    def prepare(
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
    ) -> PreparedUserMessage:
        normalized_subject = normalize_workspace_subject(self.db, family_id=family_id, subject=subject)
        existing = find_idempotent_run(
            self.db,
            family_id=family_id,
            user_id=user_id,
            client_message_id=client_message_id,
            client_run_id=client_run_id,
        )
        if existing is not None:
            return self._prepared_existing_run(existing, normalized_subject)

        # Resolve before any run row is written. The selected immutable
        # revision is persisted with the run and will be reconstructed by
        # retries, resumes and background stream workers.
        selection = self.provider_factory.for_active_family(self.db, family_id=family_id)
        profile = ORCHESTRATOR_PROFILE_REGISTRY.resolve(
            quick_task=quick_task,
            subject=normalized_subject,
        )

        conversation = get_or_create_conversation(
            self.db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            prompt=message_summary,
            quick_task=quick_task,
        )
        active_run = find_active_conversation_run(
            self.db,
            family_id=family_id,
            conversation_id=conversation.id,
        )
        if active_run is not None or conversation.last_run_status in ACTIVE_CONVERSATION_RUN_STATUSES:
            raise AIConflictError("当前会话已有 AI 任务正在处理中，请稍后再发送。")

        conv_context = conversation.context if isinstance(conversation.context, dict) else {}
        if thinking_tier is not None:
            resolved_thinking_tier = normalize_thinking_tier(thinking_tier)
        elif profile.key == "recipe_cook_page":
            resolved_thinking_tier = "fast"
        else:
            resolved_thinking_tier = normalize_thinking_tier(conv_context.get("thinking_tier"))

        attachment_assets = self._load_attachment_assets(family_id=family_id, attachments=attachments or [])
        user_attachment_summaries = attachment_summaries(attachment_assets)
        requires_vision = bool(attachment_assets)

        selected_tier = (
            "fast"
            if (profile.key == "recipe_cook_page" or resolved_thinking_tier == "fast")
            else "primary"
        )
        if hasattr(selection, "provider_for_tier"):
            if requires_vision:
                try:
                    selected_provider = selection.provider_for_tier(
                        selected_tier,
                        requires_vision=True,
                    )
                except TypeError:
                    selected_provider = selection.provider_for_tier(selected_tier)
            else:
                selected_provider = selection.provider_for_tier(selected_tier)
        else:
            selected_provider = selection.primary
        try:
            user_message = self._create_user_message(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation.id,
                prompt=prompt,
                message_summary=message_summary,
                client_message_id=client_message_id,
                attachment_assets=attachment_assets,
            )
            self._bind_attachments_to_message(attachment_assets, user_message.id)
            run = self._create_agent_run(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation.id,
                user_message_id=user_message.id,
                prompt=prompt,
                message_summary=message_summary,
                client_run_id=client_run_id,
                quick_task=quick_task,
                subject=normalized_subject,
                attachments=user_attachment_summaries,
                config_revision_id=selection.config_revision_id,
                model=getattr(selected_provider, "model_name", ""),
                thinking_tier=resolved_thinking_tier,
            )
            # The run must exist before the canonical assistant message can be
            # linked to it.  Both messages, their events and the run still commit
            # atomically at the preparation boundary below.
            self.db.flush()
            assistant_message = self._create_assistant_message(
                family_id=family_id,
                user_id=user_id,
                conversation_id=conversation.id,
                run=run,
            )
            conversation.prompt = message_summary
            conversation.last_message_at = utcnow()
            conversation.last_run_status = "running"
            next_context = {
                **conv_context,
                "activeRunId": run.id,
            }
            if profile.key != "recipe_cook_page" or thinking_tier is not None:
                next_context["thinking_tier"] = resolved_thinking_tier
            conversation.context = self.json_record(next_context)
            cancelled_before_start = consume_precreated_run_cancellation(
                self.db,
                family_id=family_id,
                user_id=user_id,
                run_id=run.id,
            )
            if cancelled_before_start:
                self._finalize_precreated_cancellation(
                    run=run,
                    conversation=conversation,
                    assistant_message=assistant_message,
                    user_id=user_id,
                )
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            existing = find_idempotent_run(
                self.db,
                family_id=family_id,
                user_id=user_id,
                client_message_id=client_message_id,
                client_run_id=client_run_id,
            )
            if existing is None:
                raise
            return self._prepared_existing_run(existing, normalized_subject)
        logger.info(
            "AI run prepared run_id=%s conversation_id=%s family_id=%s user_id=%s client_message_id=%s",
            run.id,
            conversation.id,
            family_id,
            user_id,
            client_message_id,
        )
        return PreparedUserMessage(
            existing=cancelled_before_start,
            conversation_id=conversation.id,
            run_id=run.id,
            user_message_id=user_message.id,
            assistant_message_id=assistant_message.id,
            subject=normalized_subject,
            attachments=user_attachment_summaries,
            thinking_tier=resolved_thinking_tier,
        )

    def _finalize_precreated_cancellation(
        self,
        *,
        run: AIAgentRun,
        conversation: AIConversation,
        assistant_message: AIMessage,
        user_id: str,
    ) -> None:
        text = "已中止这次处理。"
        self.timeline.append_part(
            family_id=run.family_id,
            conversation_id=conversation.id,
            message_id=assistant_message.id,
            run_id=run.id,
            part=text_message_part(part_id=create_id("ai_part"), text=text),
            created_by=user_id,
        )
        self.timeline.terminal(
            family_id=run.family_id,
            conversation_id=conversation.id,
            message_id=assistant_message.id,
            run_id=run.id,
            status=CANCELLED,
            content=text,
            created_by=user_id,
        )
        finalize_run_cancellation(self.db, run=run)
        run.output_summary = text
        run.output = self.json_record({"text": text, "cards": [], "routing": {}})
        conversation.response = text
        conversation.summary = text[:255]
        conversation.last_message_at = utcnow()
        conversation.last_run_status = CANCELLED
        context = dict(conversation.context or {})
        context.pop("activeRunId", None)
        conversation.context = self.json_record(context)

    def _prepared_existing_run(self, run: AIAgentRun, subject: dict[str, Any]) -> PreparedUserMessage:
        if run.status in {"pending", "running"}:
            raise AIConflictError("该消息正在处理中")
        if not run.conversation_id:
            raise AIConflictError("已有运行缺少会话，不能重复执行")
        assistant_message = self.db.scalar(
            select(AIMessage.id).where(
                AIMessage.family_id == run.family_id,
                AIMessage.run_id == run.id,
                AIMessage.role == "assistant",
            )
        )
        if assistant_message is None:
            raise AIConflictError("该消息已处理，但没有可复用的回复")
        return PreparedUserMessage(
            existing=True,
            conversation_id=run.conversation_id,
            run_id=run.id,
            user_message_id=run.message_id,
            assistant_message_id=assistant_message,
            subject=subject,
            attachments=[],
        )

    def _load_attachment_assets(
        self,
        *,
        family_id: str,
        attachments: list[dict[str, Any]],
    ) -> list[MediaAsset]:
        if not attachments:
            return []
        media_ids = [str(item["media_id"]) for item in attachments]
        assets = list(
            self.db.scalars(
                select(MediaAsset)
                .where(
                    MediaAsset.family_id == family_id,
                    MediaAsset.id.in_(media_ids),
                    active_media_asset_condition(),
                )
                .order_by(MediaAsset.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        assets_by_id = {asset.id: asset for asset in assets}
        missing_ids = [media_id for media_id in media_ids if media_id not in assets_by_id]
        if missing_ids:
            raise LookupError("图片附件不存在或不属于当前家庭")

        ordered_assets = [assets_by_id[media_id] for media_id in media_ids]
        already_bound = [asset for asset in ordered_assets if asset.entity_type or asset.entity_id]
        if already_bound:
            raise ValueError("已绑定到业务对象的图片暂不能作为 AI 附件发送")
        return ordered_assets

    def _create_user_message(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        prompt: str,
        message_summary: str,
        client_message_id: str | None,
        attachment_assets: list[MediaAsset],
    ) -> AIMessage:
        user_message_parts = build_user_message_parts(prompt, attachment_assets)
        mutation = self.timeline.create_message(
            family_id=family_id,
            conversation_id=conversation_id,
            role="user",
            content=message_summary,
            content_type="parts" if attachment_assets else "text",
            parts=self.json_record(user_message_parts),
            status="completed",
            client_message_id=client_message_id,
            created_by=user_id,
        )
        user_message = mutation.message
        if user_message is None:
            raise RuntimeError("用户消息时间线事件缺少物化消息")
        return user_message

    def _create_assistant_message(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        run: AIAgentRun,
    ) -> AIMessage:
        mutation = self.timeline.create_message(
            family_id=family_id,
            conversation_id=conversation_id,
            role="assistant",
            content="",
            content_type="parts",
            parts=[],
            run_id=run.id,
            status="running",
            metadata={
                "intent": run.intent or "workspace_orchestrator",
                "agentKey": run.agent_key or "workspace_orchestrator",
            },
            created_by=user_id,
        )
        message = mutation.message
        if message is None:
            raise RuntimeError("助手消息时间线事件缺少物化消息")
        return message

    def _bind_attachments_to_message(self, attachment_assets: list[MediaAsset], message_id: str) -> None:
        if not attachment_assets:
            return
        family_id = attachment_assets[0].family_id
        ids = [asset.id for asset in attachment_assets]
        result = self.db.execute(
            update(MediaAsset)
            .where(
                MediaAsset.family_id == family_id,
                MediaAsset.id.in_(ids),
                MediaAsset.entity_type.is_(None),
                MediaAsset.entity_id.is_(None),
            )
            .values(
                entity_type="ai_message",
                entity_id=message_id,
                detached_at=None,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != len(ids):
            raise LookupError("图片附件不存在或不属于当前家庭")
        for asset in attachment_assets:
            set_committed_value(asset, "entity_type", "ai_message")
            set_committed_value(asset, "entity_id", message_id)
            set_committed_value(asset, "detached_at", None)

    def _create_agent_run(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        user_message_id: str,
        prompt: str,
        message_summary: str,
        client_run_id: str | None,
        quick_task: str | None,
        subject: dict[str, Any],
        attachments: list[dict[str, Any]],
        config_revision_id: str | None,
        model: str,
        thinking_tier: str = "standard",
    ) -> AIAgentRun:
        timeline = build_orchestrator_conversation(
            self.db,
            family_id=family_id,
            conversation_id=conversation_id,
            quick_task=quick_task,
        )
        run = AIAgentRun(
            id=client_run_id or create_id("agent_run"),
            family_id=family_id,
            config_revision_id=config_revision_id,
            conversation_id=conversation_id,
            message_id=user_message_id,
            agent_key="workspace_orchestrator",
            feature_key="ai_workspace_chat",
            intent="",
            input_summary=message_summary[:255],
            context_summary={"harness": {"runtime": "agent_loop", "threadId": conversation_id}},
            output_summary="",
            status="running",
            model=model,
            input={
                "prompt": prompt,
                "attachments": attachments,
                "quickTask": quick_task,
                "thinkingTier": thinking_tier,
                "subject": subject,
                "conversation": timeline,
            },
            output={},
            tool_calls=[],
            duration_ms=0,
            created_by=user_id,
        )
        self.db.add(run)
        return run
