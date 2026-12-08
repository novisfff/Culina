"""cleanup removed llm:fallback and realtime_audio model bindings

Revision ID: v4d5e6f7a8b9
Revises: u3c4d5e6f7a8
Create Date: 2026-12-08 14:40:00.000000
"""

from __future__ import annotations

import json
from typing import Any

from alembic import op
import sqlalchemy as sa


revision = "v4d5e6f7a8b9"
down_revision = "u3c4d5e6f7a8"
branch_labels = None
depends_on = None


def _table_exists(bind: sa.Connection, table_name: str) -> bool:
    return table_name in set(sa.inspect(bind).get_table_names())


def _is_removed_slot(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    capability = item.get("capability")
    variant_key = item.get("variant_key")
    if capability == "realtime_audio":
        return True
    return capability == "llm" and variant_key == "fallback"


def _parse_json_object(raw: object) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="ignore")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _clean_draft_payload(
    payload: dict[str, Any],
    *,
    removed_profile_ids: set[str],
) -> tuple[dict[str, Any], bool]:
    changed = False
    cleaned = dict(payload)

    bindings = cleaned.get("bindings")
    if isinstance(bindings, list):
        next_bindings: list[object] = []
        for item in bindings:
            if _is_removed_slot(item):
                changed = True
                continue
            if (
                isinstance(item, dict)
                and removed_profile_ids
                and item.get("provider_profile_id") in removed_profile_ids
            ):
                updated_item = dict(item)
                updated_item["enabled"] = False
                updated_item["provider_profile_id"] = None
                next_bindings.append(updated_item)
                changed = True
                continue
            next_bindings.append(item)
        if changed:
            cleaned["bindings"] = next_bindings

    price_rates = cleaned.get("price_rates")
    if isinstance(price_rates, list):
        next_rates = [item for item in price_rates if not _is_removed_slot(item)]
        if len(next_rates) != len(price_rates):
            cleaned["price_rates"] = next_rates
            changed = True

    price_draft = cleaned.get("price_draft")
    if isinstance(price_draft, dict) and isinstance(price_draft.get("rates"), list):
        raw_draft_rates = price_draft["rates"]
        next_draft_rates = [item for item in raw_draft_rates if not _is_removed_slot(item)]
        if len(next_draft_rates) != len(raw_draft_rates):
            updated_price_draft = dict(price_draft)
            updated_price_draft["rates"] = next_draft_rates
            cleaned["price_draft"] = updated_price_draft
            changed = True

    return cleaned, changed


def upgrade() -> None:
    bind = op.get_bind()

    # 1. Remove decommissioned llm:fallback and realtime_audio bindings.
    if _table_exists(bind, "family_model_capability_bindings"):
        bind.execute(
            sa.text(
                "DELETE FROM family_model_capability_bindings "
                "WHERE capability = 'realtime_audio' "
                "OR (capability = 'llm' AND variant_key = 'fallback')"
            )
        )

    # 2. Remove matching price rate rows while preserving historical model_usage_events.
    if _table_exists(bind, "model_usage_price_rates"):
        bind.execute(
            sa.text(
                "DELETE FROM model_usage_price_rates "
                "WHERE capability = 'realtime_audio' "
                "OR (capability = 'llm' AND variant_key = 'fallback')"
            )
        )

    # 3. Clean up openai_realtime provider profiles (if any exist) after detaching
    #    historical RESTRICT foreign keys so GET /api/family/model-settings stays valid.
    removed_profile_ids: set[str] = set()
    if (
        _table_exists(bind, "family_model_provider_profiles")
        and _table_exists(bind, "family_model_provider_profile_versions")
    ):
        realtime_version_rows = bind.execute(
            sa.text(
                "SELECT id, profile_id FROM family_model_provider_profile_versions "
                "WHERE adapter_kind = 'openai_realtime'"
            )
        ).fetchall()
        version_ids = [str(row[0]) for row in realtime_version_rows if row[0]]
        candidate_profile_ids = {str(row[1]) for row in realtime_version_rows if row[1]}

        # Defensive guard: never delete a profile referenced by a search profile.
        if candidate_profile_ids and _table_exists(bind, "family_search_profiles"):
            search_profile_refs = {
                str(row[0])
                for row in bind.execute(
                    sa.text("SELECT DISTINCT provider_profile_id FROM family_search_profiles")
                ).fetchall()
                if row[0]
            }
            candidate_profile_ids -= search_profile_refs

        removed_profile_ids = candidate_profile_ids
        profile_ids = sorted(removed_profile_ids)

        if profile_ids:
            # Detach historical RESTRICT references first (mirrors deletion._detach_historical_references).
            if _table_exists(bind, "family_model_capability_bindings"):
                bind.execute(
                    sa.text(
                        "UPDATE family_model_capability_bindings "
                        "SET provider_profile_id = NULL, provider_profile_version_id = NULL "
                        "WHERE provider_profile_id IN :profile_ids"
                    ).bindparams(sa.bindparam("profile_ids", expanding=True)),
                    {"profile_ids": profile_ids},
                )
            if _table_exists(bind, "model_usage_events"):
                bind.execute(
                    sa.text(
                        "UPDATE model_usage_events "
                        "SET provider_profile_id = NULL, provider_profile_version_id = NULL "
                        "WHERE provider_profile_id IN :profile_ids"
                    ).bindparams(sa.bindparam("profile_ids", expanding=True)),
                    {"profile_ids": profile_ids},
                )
            if _table_exists(bind, "ai_run_llm_exchanges"):
                bind.execute(
                    sa.text(
                        "UPDATE ai_run_llm_exchanges "
                        "SET provider_profile_id = NULL, provider_profile_version_id = NULL "
                        "WHERE provider_profile_id IN :profile_ids"
                    ).bindparams(sa.bindparam("profile_ids", expanding=True)),
                    {"profile_ids": profile_ids},
                )

            # Break circular RESTRICT FKs on family_model_provider_profiles.
            bind.execute(
                sa.text(
                    "UPDATE family_model_provider_profiles "
                    "SET current_profile_version_id = NULL, current_secret_version_id = NULL "
                    "WHERE id IN :profile_ids"
                ).bindparams(sa.bindparam("profile_ids", expanding=True)),
                {"profile_ids": profile_ids},
            )
            bind.execute(
                sa.text(
                    "DELETE FROM family_model_provider_profile_versions "
                    "WHERE profile_id IN :profile_ids"
                ).bindparams(sa.bindparam("profile_ids", expanding=True)),
                {"profile_ids": profile_ids},
            )
            if _table_exists(bind, "family_model_secret_versions"):
                bind.execute(
                    sa.text(
                        "DELETE FROM family_model_secret_versions "
                        "WHERE profile_id IN :profile_ids"
                    ).bindparams(sa.bindparam("profile_ids", expanding=True)),
                    {"profile_ids": profile_ids},
                )
            bind.execute(
                sa.text(
                    "DELETE FROM family_model_provider_profiles "
                    "WHERE id IN :profile_ids"
                ).bindparams(sa.bindparam("profile_ids", expanding=True)),
                {"profile_ids": profile_ids},
            )
        elif version_ids:
            # Edge case: orphaned openai_realtime version rows on a kept profile.
            bind.execute(
                sa.text(
                    "DELETE FROM family_model_provider_profile_versions "
                    "WHERE id IN :version_ids"
                ).bindparams(sa.bindparam("version_ids", expanding=True)),
                {"version_ids": version_ids},
            )

    # 4. Scrub removed slots and deleted profile references from config drafts JSON.
    if _table_exists(bind, "family_model_config_drafts"):
        drafts_table = sa.table(
            "family_model_config_drafts",
            sa.column("family_id", sa.String(64)),
            sa.column("payload_json", sa.JSON()),
            sa.column("validation_status", sa.String(32)),
            sa.column("validation_errors_json", sa.JSON()),
        )
        rows = bind.execute(
            sa.select(drafts_table.c.family_id, drafts_table.c.payload_json)
        ).fetchall()
        for family_id, raw_payload in rows:
            payload = _parse_json_object(raw_payload)
            if payload is None:
                continue
            cleaned, changed = _clean_draft_payload(
                payload,
                removed_profile_ids=removed_profile_ids,
            )
            if changed:
                bind.execute(
                    sa.update(drafts_table)
                    .where(drafts_table.c.family_id == family_id)
                    .values(
                        payload_json=cleaned,
                        validation_status="unknown",
                        validation_errors_json=[],
                    )
                )


def downgrade() -> None:
    # Data cleanup migration: decommissioned llm:fallback / realtime_audio
    # bindings and openai_realtime profiles cannot be reconstructed on downgrade.
    pass
