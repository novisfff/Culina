from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.api.family_model_settings import (
    serialize_owner_model_prices,
    serialize_owner_model_settings,
)
from app.core.enums import MembershipStatus, UserRole
from app.db.base import Base
from app import models  # noqa: F401
from app.models.domain import Family, Membership, User
from app.services.family_model_settings.drafts import load_config_draft
from app.services.family_model_settings.status import project_member_safe_ai_status
from app.services.model_usage.queries import (
    get_family_usage_breakdown,
    get_family_usage_overview,
)


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "v4d5e6f7a8b9_cleanup_fallback_and_realtime_model_bindings.py"
)


def _load_migration() -> ModuleType:
    spec = spec_from_file_location("pr8_fallback_realtime_cleanup_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pr8_migration_cleans_fallback_and_realtime_while_preserving_usage_history(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "pr8_cleanup.db"
    engine = sa.create_engine(f"sqlite:///{db_file}", future=True)
    Base.metadata.create_all(engine)

    now = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)
    period_start = datetime(2026, 6, 30, 16, 0, tzinfo=timezone.utc)
    period_end = datetime(2026, 7, 31, 16, 0, tzinfo=timezone.utc)

    with Session(engine) as seed_db:
        seed_db.add(Family(id="fam-1", name="Test Family"))
        seed_db.add(
            User(
                id="usr-1",
                username="owner",
                display_name="Owner",
                avatar_seed="O",
            )
        )
        seed_db.add(
            Membership(
                id="mem-1",
                family_id="fam-1",
                user_id="usr-1",
                role=UserRole.OWNER,
                status=MembershipStatus.ACTIVE,
            )
        )
        seed_db.commit()

    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys = ON")
        # Active HTTP profile + legacy openai_realtime profile.
        conn.execute(
            sa.text(
                "INSERT INTO family_model_provider_profiles "
                "(id, family_id, display_name, credential_scope_checksum, current_profile_version_id, current_secret_version_id, status, version_number, created_at, updated_at) "
                "VALUES "
                "('prof-http', 'fam-1', 'Primary HTTP', 'chk-http', NULL, NULL, 'active', 1, :now, :now), "
                "('prof-rt', 'fam-1', 'Realtime Legacy', 'chk-rt', NULL, NULL, 'active', 1, :now, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO family_model_provider_profile_versions "
                "(id, family_id, profile_id, version_number, adapter_kind, auth_mode, api_base_url, websocket_base_url, options_json, credential_scope_checksum, endpoint_fingerprint, created_at) "
                "VALUES "
                "('profv-http', 'fam-1', 'prof-http', 1, 'openai_compatible_http', 'api_key', 'https://api.example.com/v1', NULL, '{}', 'chk-http', 'fp-http', :now), "
                "('profv-rt', 'fam-1', 'prof-rt', 1, 'openai_realtime', 'api_key', 'wss://api.example.com/v1/realtime', NULL, '{}', 'chk-rt', 'fp-rt', :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO family_model_secret_versions "
                "(id, family_id, profile_id, version_number, encryption_key_id, nonce, ciphertext, auth_tag, secret_fingerprint, status, created_at) "
                "VALUES "
                "('sec-http', 'fam-1', 'prof-http', 1, 'k1', X'01', X'02', X'03', 'sf-http', 'active', :now), "
                "('sec-rt', 'fam-1', 'prof-rt', 1, 'k1', X'04', X'05', X'06', 'sf-rt', 'active', :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "UPDATE family_model_provider_profiles "
                "SET current_profile_version_id = 'profv-http', current_secret_version_id = 'sec-http' "
                "WHERE id = 'prof-http'"
            )
        )
        conn.execute(
            sa.text(
                "UPDATE family_model_provider_profiles "
                "SET current_profile_version_id = 'profv-rt', current_secret_version_id = 'sec-rt' "
                "WHERE id = 'prof-rt'"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO family_model_config_revisions "
                "(id, family_id, version_number, base_revision_id, config_checksum, status, search_profile_id, change_note, published_by, published_at) "
                "VALUES ('rev-1', 'fam-1', 1, NULL, 'cfg-chk-1', 'published', NULL, '', 'usr-1', :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO model_usage_price_versions "
                "(id, family_id, config_revision_id, search_profile_id, base_price_version_id, purpose, published_by, version_number, status, effective_from, reviewed_at, source_ref, change_note, operator, change_ticket, manifest_checksum, model_aliases_json, fx_rates_json, created_at, updated_at) "
                "VALUES ('pv-1', 'fam-1', 'rev-1', NULL, NULL, 'active', 'usr-1', 1, 'published', :now, :now, 'family-managed-model-settings', '', 'usr-1', NULL, 'price-chk-1', '{}', '{\"CNY\":\"1\"}', :now, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO family_model_settings "
                "(family_id, active_config_revision_id, active_price_version_id, active_search_profile_id, version_number, created_at, updated_at) "
                "VALUES ('fam-1', 'rev-1', 'pv-1', NULL, 1, :now, :now)"
            ),
            {"now": now},
        )
        # Bindings: llm:primary (kept), llm:fallback (removed), realtime_audio:default (removed)
        conn.execute(
            sa.text(
                "INSERT INTO family_model_capability_bindings "
                "(id, family_id, config_revision_id, capability, variant_key, enabled, provider_profile_id, provider_profile_version_id, requested_model, options_json, billing_scheme_key, identity_checksum, created_at) "
                "VALUES "
                "('bind-primary', 'fam-1', 'rev-1', 'llm', 'primary', 1, 'prof-http', 'profv-http', 'gpt-4.1', '{}', 'llm-split-v1', 'id-1', :now), "
                "('bind-fallback', 'fam-1', 'rev-1', 'llm', 'fallback', 1, 'prof-http', 'profv-http', 'gpt-4.1-mini', '{}', 'llm-split-v1', 'id-2', :now), "
                "('bind-rt', 'fam-1', 'rev-1', 'realtime_audio', 'default', 1, 'prof-rt', 'profv-rt', 'gpt-realtime', '{}', 'realtime-asr-seconds-tts-characters-v1', 'id-3', :now)"
            ),
            {"now": now},
        )
        # Price rates for primary, fallback, realtime_audio
        conn.execute(
            sa.text(
                "INSERT INTO model_usage_price_rates "
                "(id, price_version_id, provider, billing_model, capability, variant_key, billing_scheme_key, meter, meter_role, unit_quantity, unit_price, source_currency, fx_to_cny, unit_price_cny, reported_model_aliases, created_at) "
                "VALUES "
                "('rate-1', 'pv-1', 'prof-http', 'gpt-4.1', 'llm', 'primary', 'llm-split-v1', 'uncached_input_tokens', 'billable', 1000000, 1, 'CNY', 1, 1, '[]', :now), "
                "('rate-2', 'pv-1', 'prof-http', 'gpt-4.1-mini', 'llm', 'fallback', 'llm-split-v1', 'uncached_input_tokens', 'billable', 1000000, 1, 'CNY', 1, 1, '[]', :now), "
                "('rate-3', 'pv-1', 'prof-rt', 'gpt-realtime', 'realtime_audio', 'default', 'realtime-asr-seconds-tts-characters-v1', 'audio_input_seconds', 'billable', 60, 1, 'CNY', 1, 1, '[]', :now)"
            ),
            {"now": now},
        )
        draft_payload = {
            "base_config_revision_id": "rev-1",
            "search_profile_id": None,
            "bindings": [
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "enabled": True,
                    "provider_profile_id": "prof-http",
                    "requested_model": "gpt-4.1",
                    "billing_scheme_key": "llm-split-v1",
                    "max_output_tokens": 32768,
                    "supports_vision": False,
                    "prompt_cache_enabled": True,
                    "runtime_protocol": "chat_completions",
                },
                {
                    "capability": "llm",
                    "variant_key": "fallback",
                    "enabled": True,
                    "provider_profile_id": "prof-http",
                    "requested_model": "gpt-4.1-mini",
                    "billing_scheme_key": "llm-split-v1",
                    "max_output_tokens": 32768,
                    "supports_vision": False,
                    "prompt_cache_enabled": True,
                    "runtime_protocol": "chat_completions",
                },
                {
                    "capability": "realtime_audio",
                    "variant_key": "default",
                    "enabled": True,
                    "provider_profile_id": "prof-rt",
                    "requested_model": "gpt-realtime",
                    "billing_scheme_key": "realtime-asr-seconds-tts-characters-v1",
                    "voice": None,
                    "language_hint": None,
                },
            ],
            "price_rates": [
                {
                    "capability": "llm",
                    "variant_key": "primary",
                    "meter": "uncached_input_tokens",
                    "unit_quantity": "1000000",
                    "unit_price": "1",
                    "source_currency": "CNY",
                    "fx_to_cny": "1",
                    "reported_model_aliases": [],
                },
                {
                    "capability": "llm",
                    "variant_key": "fallback",
                    "meter": "uncached_input_tokens",
                    "unit_quantity": "1000000",
                    "unit_price": "1",
                    "source_currency": "CNY",
                    "fx_to_cny": "1",
                    "reported_model_aliases": [],
                },
                {
                    "capability": "realtime_audio",
                    "variant_key": "default",
                    "meter": "audio_input_seconds",
                    "unit_quantity": "60",
                    "unit_price": "1",
                    "source_currency": "CNY",
                    "fx_to_cny": "1",
                    "reported_model_aliases": [],
                },
            ],
            "price_draft": {
                "base_price_version_id": "pv-1",
                "change_note": "",
                "rates": [
                    {
                        "capability": "llm",
                        "variant_key": "primary",
                        "meter": "uncached_input_tokens",
                        "unit_quantity": "1000000",
                        "unit_price": "1",
                        "source_currency": "CNY",
                        "fx_to_cny": "1",
                        "reported_model_aliases": [],
                    },
                    {
                        "capability": "realtime_audio",
                        "variant_key": "default",
                        "meter": "audio_input_seconds",
                        "unit_quantity": "60",
                        "unit_price": "1",
                        "source_currency": "CNY",
                        "fx_to_cny": "1",
                        "reported_model_aliases": [],
                    },
                ],
            },
            "change_note": "",
        }
        conn.execute(
            sa.text(
                "INSERT INTO family_model_config_drafts "
                "(family_id, base_config_revision_id, draft_version_number, payload_json, validation_status, validation_errors_json, created_at, updated_at) "
                "VALUES ('fam-1', 'rev-1', 2, :payload, 'invalid', :errors, :now, :now)"
            ),
            {
                "payload": json.dumps(draft_payload),
                "errors": json.dumps([{"code": "family_model_llm_fallback_protocol_mismatch", "field": "bindings.1"}]),
                "now": now,
            },
        )
        # Historical usage event with capability='realtime_audio' referencing prof-rt!
        conn.execute(
            sa.text(
                "INSERT INTO model_usage_subjects "
                "(id, subject_key, family_id, user_id, subject_kind, dimension_key, anonymized_label, created_at) "
                "VALUES ('subj-1', 'sk-1', 'fam-1', 'usr-1', 'user', 'user:usr-1', NULL, :now)"
            ),
            {"now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO model_usage_events "
                "(id, recovery_source, attempt_key, fingerprint, client_attempt_id, family_id, subject_id, subject_key, capability, provider, requested_model, reported_model, billing_model, variant_key, billing_scheme_key, pricing_status, config_revision_id, provider_profile_id, provider_profile_version_id, search_profile_id, price_version_id, price_snapshot_checksum, period_start, period_end, provider_outcome, execution_certainty, measurement_status, cost_cny, dispatched_at, completed_at, created_at) "
                "VALUES "
                "('evt-rt', 'simple', 'realtime:sess-1', 'fp-evt', 'ca-1', 'fam-1', 'subj-1', 'sk-1', 'realtime_audio', 'prof-rt', 'gpt-realtime', 'gpt-realtime', 'gpt-realtime', 'default', 'realtime-asr-seconds-tts-characters-v1', 'priced', 'rev-1', 'prof-rt', 'profv-rt', NULL, 'pv-1', 'price-chk-1', :pstart, :pend, 'succeeded', 'confirmed_executed', 'exact', 0.25, :now, :now, :now)"
            ),
            {"pstart": period_start, "pend": period_end, "now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO model_usage_event_meters "
                "(id, event_id, meter_key, meter, meter_role, quantity, quantity_source, unit_quantity, source_unit_price, source_currency, fx_to_cny, unit_price_cny, cost_cny) "
                "VALUES ('em-1', 'evt-rt', 'audio_input_seconds', 'audio_input_seconds', 'billable', 15.0, 'server_measured', 60, 1, 'CNY', 1, 1, 0.25)"
            )
        )

        # Execute PR 8 migration upgrade -> downgrade -> idempotent re-upgrade under FK enforcement.
        migration = _load_migration()
        migration.op = Operations(MigrationContext.configure(conn))
        migration.upgrade()
        migration.downgrade()
        migration.upgrade()
        fk_violations = conn.execute(sa.text("PRAGMA foreign_key_check")).fetchall()
        assert fk_violations == []

    with Session(engine) as db:
        # 1. Removed bindings, rates, and openai_realtime profile are gone.
        binding_ids = {
            row[0]
            for row in db.execute(
                sa.text("SELECT id FROM family_model_capability_bindings")
            ).fetchall()
        }
        assert binding_ids == {"bind-primary"}

        rate_ids = {
            row[0]
            for row in db.execute(sa.text("SELECT id FROM model_usage_price_rates")).fetchall()
        }
        assert rate_ids == {"rate-1"}

        profile_ids = {
            row[0]
            for row in db.execute(
                sa.text("SELECT id FROM family_model_provider_profiles")
            ).fetchall()
        }
        assert profile_ids == {"prof-http"}

        secret_ids = {
            row[0]
            for row in db.execute(
                sa.text("SELECT id FROM family_model_secret_versions")
            ).fetchall()
        }
        assert secret_ids == {"sec-http"}

        # 2. Owner settings, prices, draft, and member status all serialize cleanly without 500s.
        settings_out = serialize_owner_model_settings(db, family_id="fam-1")
        assert [p.id for p in settings_out.provider_profiles] == ["prof-http"]

        prices_out = serialize_owner_model_prices(db, family_id="fam-1")
        assert [(r.capability, r.variant_key) for r in prices_out.current_rates] == [
            ("llm", "primary")
        ]
        assert prices_out.draft is not None
        assert [(r.capability, r.variant_key) for r in prices_out.draft.rates] == [
            ("llm", "primary")
        ]

        draft_snapshot = load_config_draft(db, family_id="fam-1")
        assert draft_snapshot is not None
        assert draft_snapshot.validation_status == "unknown"
        assert draft_snapshot.validation_errors == ()
        assert [
            (b["capability"], b["variant_key"])
            for b in draft_snapshot.payload["bindings"]
        ] == [("llm", "primary")]
        assert [
            (r["capability"], r["variant_key"])
            for r in draft_snapshot.payload["price_rates"]
        ] == [("llm", "primary")]

        member_status = project_member_safe_ai_status(db, family_id="fam-1")
        assert "realtime_audio" not in member_status["capabilities"]
        assert member_status["capabilities"]["llm"] == "available"

        # 3. Historical realtime_audio usage event is preserved (with detached profile FK) and readable!
        overview = get_family_usage_overview(db, family_id="fam-1", period="2026-07", now=now)
        assert overview.aggregate.request_count == 1
        assert overview.aggregate.known_priced_cost_cny == Decimal("0.250000000000")

        breakdown = get_family_usage_breakdown(
            db, family_id="fam-1", period="2026-07", group_by="capability", now=now
        )
        assert len(breakdown.items) == 1
        assert breakdown.items[0].label == "realtime_audio"

    engine.dispose()
