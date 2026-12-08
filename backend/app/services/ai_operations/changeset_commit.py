"""Atomic Changeset Approval Commit & 1-Hour Bundle Revert (Spec §3.6 & §7.2, PR-H2-02).

Facade module preserving stable imports across:
- `changeset_locking.py`: M1-ordered domain row prelocking & idempotency helpers
- `changeset_projection.py`: combined result projection, replay & conflict entries
- `changeset_approval.py`: atomic changeset approval commit orchestration
- `changeset_revert.py`: atomic reverse-order 1-hour bundle revert

AST boundary: MUST NEVER import `app.ai.*`.
"""

from __future__ import annotations

from app.services.ai_operations.changeset_approval import (
    ResolveUserId,
    _AtomicChangesetRollback,
    _normalize_submitted_bundle,
    _validate_changeset_item_approval_value,
    apply_changeset_approval_decision,
)
from app.services.ai_operations.changeset_locking import (
    _canonical_hash,
    _child_revert_request_id,
    _extract_all_draft_media_ids,
    _has_overlapping_revert_targets,
    _lock_domain_ids_m1_order,
    _operation_revert_request_id,
    _prelock_changeset_domain_rows_m1_order,
    _prelock_revert_domain_rows_m1_order,
)
from app.services.ai_operations.changeset_projection import (
    _build_combined_result_projection_and_card,
    _build_runtime_conflict_entry,
    _replay_committed_changeset,
    _sync_changeset_approval_part,
    _upsert_combined_result_part,
)
from app.services.ai_operations.changeset_revert import revert_changeset

__all__ = [
    "ResolveUserId",
    "_AtomicChangesetRollback",
    "_build_combined_result_projection_and_card",
    "_build_runtime_conflict_entry",
    "_canonical_hash",
    "_child_revert_request_id",
    "_extract_all_draft_media_ids",
    "_has_overlapping_revert_targets",
    "_lock_domain_ids_m1_order",
    "_normalize_submitted_bundle",
    "_operation_revert_request_id",
    "_prelock_changeset_domain_rows_m1_order",
    "_prelock_revert_domain_rows_m1_order",
    "_replay_committed_changeset",
    "_sync_changeset_approval_part",
    "_upsert_combined_result_part",
    "_validate_changeset_item_approval_value",
    "apply_changeset_approval_decision",
    "revert_changeset",
]
