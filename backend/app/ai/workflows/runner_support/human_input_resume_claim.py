from __future__ import annotations

import secrets

from sqlalchemy.orm import Session

from app.core.utils import utcnow
from app.models.domain import AIAgentRun
from app.services.ai_contracts.errors import AIConflictError
from app.services.ai_contracts.resume_claims import (
    STREAM_APPROVAL_RESUME_CLAIM_KIND,
    STREAM_RESUME_CLAIM_CONTEXT_KEY,
    STREAM_RESUME_CLAIM_KIND,
    STREAM_RESUME_CLAIM_TOKEN_KEY,
    STREAM_RESUME_CLAIM_TTL,
    StreamResumeClaim,
    _stream_resume_claim_expired,
    claim_matches_resume,
    claim_matches_stream_resume,
    clear_stream_resume_claim,
    current_stream_resume_claim,
    stream_resume_claim_token,
)
from app.services.ai_operations.execution_lease import require_execution_idle


def claim_stream_resume(
    db: Session,
    *,
    run: AIAgentRun,
    kind: str,
    request_id: str,
    user_id: str,
    payload_hash: str = "",
) -> StreamResumeClaim:
    """Persist and commit one stream-resume claim for an already locked Run."""

    if current_stream_resume_claim(run) is not None:
        raise AIConflictError("这次恢复任务正在处理中，请稍后刷新")
    require_execution_idle(db, run)

    token = secrets.token_urlsafe(32)
    claimed_at = utcnow().isoformat()
    claim = StreamResumeClaim(
        token=token,
        request_id=str(request_id),
        user_id=str(user_id),
        run_id=run.id,
        claimed_at=claimed_at,
        payload_hash=str(payload_hash),
    )
    summary = dict(run.context_summary or {})
    summary[STREAM_RESUME_CLAIM_CONTEXT_KEY] = {
        "kind": str(kind),
        "token": claim.token,
        "requestId": claim.request_id,
        "userId": claim.user_id,
        "runId": claim.run_id,
        "claimedAt": claim.claimed_at,
        "payloadHash": claim.payload_hash,
    }
    run.context_summary = summary
    db.flush()
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return claim


def claim_stream_human_input_resume(
    db: Session,
    *,
    run: AIAgentRun,
    request_id: str,
    user_id: str,
    payload_hash: str = "",
) -> StreamResumeClaim:
    return claim_stream_resume(
        db,
        run=run,
        kind=STREAM_RESUME_CLAIM_KIND,
        request_id=request_id,
        user_id=user_id,
        payload_hash=payload_hash,
    )


__all__ = [
    "STREAM_APPROVAL_RESUME_CLAIM_KIND",
    "STREAM_RESUME_CLAIM_CONTEXT_KEY",
    "STREAM_RESUME_CLAIM_KIND",
    "STREAM_RESUME_CLAIM_TOKEN_KEY",
    "STREAM_RESUME_CLAIM_TTL",
    "StreamResumeClaim",
    "_stream_resume_claim_expired",
    "claim_matches_resume",
    "claim_matches_stream_resume",
    "claim_stream_human_input_resume",
    "claim_stream_resume",
    "clear_stream_resume_claim",
    "current_stream_resume_claim",
    "stream_resume_claim_token",
]
