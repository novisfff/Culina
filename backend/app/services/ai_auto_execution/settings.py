from __future__ import annotations

from sqlalchemy.orm import Session

from app.services.ai_auto_execution.catalog import (
    AUTO_EXECUTION_CATALOG,
    CATALOG_VERSION,
)
from app.services.ai_auto_execution.policy_types import EffectiveAuthorization


def resolve_effective_authorization(
    db: Session,
    *,
    family_id: str,
    actor_user_id: str,
    action_key: str,
    policy_version: str,
    for_update: bool = False,
) -> EffectiveAuthorization:
    """Authorize catalog actions by default based on the server-side catalog."""
    _ = (db, family_id, actor_user_id, for_update)
    if action_key not in AUTO_EXECUTION_CATALOG:
        return EffectiveAuthorization(
            enabled=False,
            source=None,
            snapshot={
                "source": None,
                "action_key": action_key,
                "catalog_version": CATALOG_VERSION,
                "policy_version": policy_version,
            },
            reason_codes=("action_not_allowed",),
        )

    return EffectiveAuthorization(
        enabled=True,
        source="catalog_default",
        snapshot={
            "source": "catalog_default",
            "action_key": action_key,
            "catalog_version": CATALOG_VERSION,
            "policy_version": policy_version,
        },
        reason_codes=(),
    )
