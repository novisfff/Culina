from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.ai_contracts.errors import AIConflictError
from app.ai.harness.workspace_state import (
    find_suspended_run_id_for_conversation,
    snapshot_from_run,
)
from app.ai.workflows.conversations import require_conversation
from app.ai.workflows.runner_support.approval_resume import approval_resume_payload_hash
from app.ai.workflows.runner_support.human_input_resume_claim import (
    STREAM_APPROVAL_RESUME_CLAIM_KIND,
    STREAM_RESUME_CLAIM_TOKEN_KEY,
    claim_stream_resume,
    current_stream_resume_claim,
)
from app.services.ai_contracts.run_status import WAITING_APPROVAL
from app.models.domain import AIApprovalRequest, AIConversation
from app.services.ai_operations.run_cancellation import (
    cancellation_wins,
    finalize_run_cancellation,
    lock_run_for_transition,
)

logger = logging.getLogger("app.ai.harness.workspace_runner")


@dataclass
class PreparedApprovalResume:
    config: dict[str, Any]
    snapshot: Any
    pending: AIApprovalRequest
    run_id: str
    resume_payload: dict[str, Any]


class ApprovalResumePreparer:
    def __init__(
        self,
        *,
        db: Session,
        build_resume_payload: Callable[..., dict[str, Any]],
    ) -> None:
        self.db = db
        self.build_resume_payload = build_resume_payload

    def prepare(
        self,
        *,
        family_id: str,
        user_id: str,
        conversation_id: str,
        approval_id: str,
        decision: str,
        draft_version: int,
        values: dict[str, Any],
        comment: str | None,
        stream: bool,
        changeset_version: int | None = None,
    ) -> PreparedApprovalResume:
        conversation = require_conversation(
            self.db,
            family_id=family_id,
            user_id=user_id,
            conversation_id=conversation_id,
            capability="contribute",
        )
        config = {"configurable": {"thread_id": conversation_id}}
        pending = self.db.scalar(
            select(AIApprovalRequest).where(
                AIApprovalRequest.id == approval_id,
                AIApprovalRequest.family_id == family_id,
                AIApprovalRequest.conversation_id == conversation_id,
            )
        )
        if pending is None:
            if not stream:
                logger.warning(
                    "AI harness approval resume missing approval family_id=%s user_id=%s conversation_id=%s approval_id=%s",
                    family_id,
                    user_id,
                    conversation_id,
                    approval_id,
                )
            raise LookupError("确认请求不存在")
        run_id = str(pending.run_id or "").strip() or (
            find_suspended_run_id_for_conversation(
                self.db,
                family_id=family_id,
                conversation_id=conversation_id,
            )
            or ""
        )
        if not run_id:
            logger.warning(
                "AI harness approval %sresume missing execution_state family_id=%s user_id=%s conversation_id=%s approval_id=%s",
                "stream " if stream else "",
                family_id,
                user_id,
                conversation_id,
                approval_id,
            )
            raise AIConflictError("确认请求缺少可恢复的运行状态，请重新生成草稿")
        run = lock_run_for_transition(
            self.db,
            family_id=family_id,
            run_id=run_id,
        )
        if run.status == "running":
            refreshed_conversation = self.db.scalar(
                select(AIConversation)
                .where(
                    AIConversation.id == conversation_id,
                    AIConversation.family_id == family_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if refreshed_conversation is not None:
                conversation = refreshed_conversation
        fast_decisions = (
            conversation.context.get("fastApprovalDecisions")
            if isinstance(conversation.context, dict)
            and isinstance(conversation.context.get("fastApprovalDecisions"), dict)
            else {}
        )
        has_recorded_fast_decision = approval_id in fast_decisions
        if run.conversation_id != conversation_id or (
            run.status != WAITING_APPROVAL
            and not (run.status == "running" and has_recorded_fast_decision)
        ):
            raise AIConflictError("确认请求关联的运行状态已变化，请刷新后重试")
        if cancellation_wins(self.db, run=run, lock_request=False):
            finalize_run_cancellation(self.db, run=run)
            raise AIConflictError("运行任务已取消，不能继续提交确认")
        snapshot = snapshot_from_run(run)
        checkpoint_run_id = str((snapshot.values or {}).get("run_id") or "")
        if not snapshot.values or not snapshot.next or checkpoint_run_id != run.id:
            raise AIConflictError("确认请求缺少可恢复的运行状态，请重新生成草稿")
        if current_stream_resume_claim(run) is not None:
            raise AIConflictError("这次恢复任务正在处理中，请稍后刷新")
        resume_payload = self.build_resume_payload(
            approval_id=approval_id,
            decision=decision,
            draft_version=draft_version,
            changeset_version=changeset_version,
            values=values,
            comment=comment,
            user_id=user_id,
            family_id=family_id,
        )
        claim = claim_stream_resume(
            self.db,
            run=run,
            kind=STREAM_APPROVAL_RESUME_CLAIM_KIND,
            request_id=approval_id,
            user_id=user_id,
            payload_hash=approval_resume_payload_hash(
                decision=decision,
                draft_version=draft_version,
                values=values,
                comment=comment,
            ),
        )
        resume_payload = {
            **resume_payload,
            STREAM_RESUME_CLAIM_TOKEN_KEY: claim.token,
        }
        return PreparedApprovalResume(
            config=config,
            snapshot=snapshot,
            pending=pending,
            run_id=run_id,
            resume_payload=resume_payload,
        )
