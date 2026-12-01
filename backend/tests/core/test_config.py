from __future__ import annotations

import base64
import json

from pydantic import SecretStr
import pytest

from app.core.config import LOCAL_DEVELOPMENT_JWT_SECRET, Settings


def production_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "production",
        "frontend_origin": "https://culina.example.com",
        "mysql_password": "safe-password",
        "jwt_secret": "safe-production-secret-with-32-plus-bytes",
        "minio_secret_key": "safe-minio-secret",
        "qdrant_api_key": "safe-production-qdrant-api-key",
        "model_usage_required": True,
        "family_model_credential_active_key_id": "test-key",
        "family_model_credential_keys_json": SecretStr(
            json.dumps(
                {
                    "test-key": base64.b64encode(b"t" * 32).decode("ascii"),
                }
            )
        ),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_family_model_platform_limits_have_safe_defaults() -> None:
    settings = Settings(_env_file=None)

    assert settings.db_pool_size == 8
    assert settings.db_max_overflow == 12
    assert settings.access_token_expire_minutes == 15
    assert settings.refresh_session_expire_days == 30
    assert settings.refresh_rotation_grace_seconds == 10
    assert settings.family_model_allow_insecure_public_transports is False
    assert settings.family_model_audio_upload_max_bytes == 10 * 1024 * 1024
    assert settings.family_model_stt_max_duration_seconds == 60
    assert settings.family_model_tts_max_characters == 4096
    assert settings.family_model_realtime_session_max_seconds == 300
    assert settings.media_access_url_ttl_seconds == 3600
    assert settings.realtime_websocket_ticket_ttl_seconds == 45
    assert settings.model_usage_mode == "simple"


def test_local_default_jwt_secret_is_non_empty_and_hs256_sized() -> None:
    settings = Settings(_env_file=None)

    assert settings.jwt_secret == LOCAL_DEVELOPMENT_JWT_SECRET
    assert len(settings.jwt_secret.encode("utf-8")) >= 32


def test_security_ticket_ttls_reject_unsafe_ranges() -> None:
    for field, value in (
        ("media_access_url_ttl_seconds", 29),
        ("media_access_url_ttl_seconds", 7201),
        ("realtime_websocket_ticket_ttl_seconds", 29),
        ("realtime_websocket_ticket_ttl_seconds", 61),
    ):
        try:
            Settings(_env_file=None, **{field: value})
        except ValueError:
            continue
        raise AssertionError(f"{field} accepted unsafe value {value}")


def test_production_rejects_long_lived_access_tokens() -> None:
    with pytest.raises(ValueError, match="ACCESS_TOKEN_EXPIRE_MINUTES"):
        production_settings(access_token_expire_minutes=31)


def test_production_requires_https_frontend_origin() -> None:
    with pytest.raises(ValueError, match="FRONTEND_ORIGIN"):
        production_settings(frontend_origin="http://culina.example.com")


@pytest.mark.parametrize(
    "frontend_origin",
    [
        "https://user@culina.example.com",
        "https://culina.example.com/app",
        "https://culina.example.com?tenant=family-a",
        "https://culina.example.com#login",
    ],
)
def test_production_frontend_origin_must_be_an_origin(frontend_origin: str) -> None:
    with pytest.raises(ValueError, match="FRONTEND_ORIGIN"):
        production_settings(frontend_origin=frontend_origin)


def test_production_rejects_known_default_initial_admin_password() -> None:
    with pytest.raises(ValueError, match="INITIAL_ADMIN_PASSWORD"):
        production_settings(initial_admin_password="CulinaAdmin123!")


def test_production_rejects_short_jwt_secret_and_missing_qdrant_api_key() -> None:
    with pytest.raises(ValueError, match="JWT_SECRET"):
        production_settings(jwt_secret="too-short-secret")
    with pytest.raises(ValueError, match="QDRANT_API_KEY"):
        production_settings(qdrant_api_key="")
    # Disabling vector search does not require a Qdrant API key.
    disabled = production_settings(search_vector_backend="disabled", qdrant_api_key="")
    assert disabled.search_vector_backend == "disabled"


def test_media_storage_backend_validation_and_local_production_mode() -> None:
    local_prod = production_settings(
        media_storage_backend="local",
        media_local_root="/app/storage/media",
        minio_secret_key="",
    )
    assert local_prod.media_storage_backend == "local"
    assert local_prod.media_max_image_pixels == 36_000_000

    with pytest.raises(ValueError, match="MEDIA_STORAGE_BACKEND"):
        Settings(_env_file=None, media_storage_backend="s3")
    with pytest.raises(ValueError, match="MEDIA_LOCAL_ROOT"):
        Settings(_env_file=None, media_storage_backend="local", media_local_root="   ")
    with pytest.raises(ValueError, match="MEDIA_MAX_IMAGE_PIXELS"):
        Settings(_env_file=None, media_max_image_pixels=0)
    with pytest.raises(ValueError, match="MEDIA_FAMILY_QUOTA_BYTES"):
        Settings(_env_file=None, media_family_quota_bytes=-1)
    with pytest.raises(ValueError, match="MEDIA_GC_INTERVAL_SECONDS"):
        Settings(_env_file=None, media_gc_interval_seconds=0)
    with pytest.raises(ValueError, match="MEDIA_GC_ORPHAN_TTL_HOURS"):
        Settings(_env_file=None, media_gc_orphan_ttl_hours=0)
    with pytest.raises(ValueError, match="MEDIA_GC_BATCH_SIZE"):
        Settings(_env_file=None, media_gc_batch_size=0)


def test_model_usage_mode_validation_and_production_without_strict_ledger() -> None:
    off_prod = production_settings(model_usage_mode="off", model_usage_required=False)
    assert off_prod.model_usage_mode == "off"

    simple_prod = production_settings(model_usage_mode="SIMPLE", model_usage_required=False)
    assert simple_prod.model_usage_mode == "simple"

    with pytest.raises(ValueError, match="MODEL_USAGE_MODE"):
        Settings(_env_file=None, model_usage_mode="strict")
