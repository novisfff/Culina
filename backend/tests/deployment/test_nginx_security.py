from __future__ import annotations

from pathlib import Path
import subprocess

import pytest
import yaml


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def test_nginx_proxies_websockets_without_logging_queries() -> None:
    config = (REPOSITORY_ROOT / "frontend" / "nginx.conf").read_text()

    assert "proxy_set_header Upgrade $http_upgrade;" in config
    assert "proxy_set_header Connection $connection_upgrade;" in config
    assert "proxy_read_timeout 360s;" in config
    assert "proxy_send_timeout 360s;" in config
    assert "log_format culina_access" in config
    assert '"$request_method $uri $server_protocol"' in config
    assert "$request_uri" not in config
    assert "location ~ ^/api/media/[^/]+/content$" in config
    assert "error_log /dev/stderr crit;" in config
    assert 'location /media/' not in config
    assert "proxy_pass http://minio" not in config


def test_nginx_rate_limits_auth_sensitive_and_general_api_traffic() -> None:
    config = (REPOSITORY_ROOT / "frontend" / "nginx.conf").read_text()

    assert '"POST:/api/auth/login" login;' in config
    assert '"POST:/api/auth/refresh" refresh;' in config
    assert '"PATCH:/api/auth/password" sensitive;' in config
    assert "/api/family/model-settings" in config
    assert "/api/model-usage" in config
    assert "zone=culina_login:10m rate=5r/m" in config
    assert "zone=culina_refresh:10m rate=60r/m" in config
    assert "zone=culina_sensitive:10m rate=10r/m" in config
    assert "zone=culina_api:10m rate=300r/m" in config
    assert "limit_req zone=culina_login burst=5 nodelay;" in config
    assert "limit_req_status 429;" in config
    assert '"code":"rate_limited"' in config


def test_nginx_isolates_bursty_media_reads_from_the_general_api_budget() -> None:
    config = (REPOSITORY_ROOT / "frontend" / "nginx.conf").read_text()
    rate_map = config[config.index('map "$request_method:$uri"'):config.index("log_format culina_access")]
    content_location = config[
        config.index("location ~ ^/api/media/[^/]+/content$"):config.index("location /api/")
    ]
    api_location_start = config.index("location /api/")
    api_location = config[api_location_start:config.index("\n    location / {", api_location_start)]

    assert "~^GET:/api/media/[^/]+/access$ media_access;" in rate_map
    assert "~^GET:/api/media/[^/]+/content$ media_content;" in rate_map
    assert rate_map.index("media_access;") < rate_map.index("~^[A-Z]+:/api/ general;")
    assert rate_map.index("media_content;") < rate_map.index("~^[A-Z]+:/api/ general;")
    assert "zone=culina_media_access:10m" in rate_map
    assert "zone=culina_media_content:10m" in rate_map
    assert "limit_req zone=culina_media_content" in content_location
    assert "limit_req zone=culina_api" not in content_location
    assert "limit_req zone=culina_media_access" in api_location


def test_nginx_ai_stream_location_disables_buffering_and_preserves_rate_limit() -> None:
    config = (REPOSITORY_ROOT / "frontend" / "nginx.conf").read_text()
    api_idx = config.index("location /api/ {")
    ai_idx = config.index("location /api/ai/ {")
    root_idx = config.index("\n    location / {", api_idx)
    assert api_idx < ai_idx < root_idx

    ai_block = config[ai_idx:root_idx]
    assert "limit_req zone=culina_api burst=100 nodelay;" in ai_block
    assert "proxy_buffering off;" in ai_block
    assert "proxy_cache off;" in ai_block
    assert "proxy_read_timeout 600s;" in ai_block
    assert "proxy_send_timeout 600s;" in ai_block
    assert "proxy_http_version 1.1;" in ai_block


def test_nginx_emits_browser_security_headers() -> None:
    config = (REPOSITORY_ROOT / "frontend" / "nginx.conf").read_text()

    assert "Content-Security-Policy" in config
    assert "default-src 'self'" in config
    assert "script-src 'self' 'wasm-unsafe-eval';" in config
    assert "'unsafe-eval'" not in config
    assert "https://fonts.googleapis.com" in config
    assert "https://fonts.gstatic.com" in config
    assert "img-src 'self' data: blob:" in config
    assert "media-src 'self' data: blob:" in config
    assert "connect-src 'self' ws://$http_host wss://$http_host" in config
    assert "Strict-Transport-Security" in config
    assert "Referrer-Policy" in config
    assert "Permissions-Policy" in config
    assert "microphone=(self)" in config
    assert "camera=()" in config
    assert "geolocation=()" in config
    assert "X-Content-Type-Options" in config
    assert "X-Frame-Options" in config


def test_nginx_static_cache_locations_preserve_all_security_headers() -> None:
    config = (REPOSITORY_ROOT / "frontend" / "nginx.conf").read_text()
    required_security_headers = (
        "add_header Content-Security-Policy",
        "add_header Strict-Transport-Security",
        "add_header Referrer-Policy",
        "add_header Permissions-Policy",
        "add_header X-Content-Type-Options",
        "add_header X-Frame-Options",
    )
    expected_blocks = (
        ("location = /sw.js {", 'add_header Cache-Control "no-cache, no-store, must-revalidate" always;'),
        ("location = /sw-precache-manifest.json {", 'add_header Cache-Control "no-cache, no-store, must-revalidate" always;'),
        ("location = /index.html {", 'add_header Cache-Control "no-cache" always;'),
        ("location = /manifest.webmanifest {", 'add_header Cache-Control "no-cache" always;'),
        (
            r'location ~* "^/assets/.*-[A-Za-z0-9_-]{8,}\.(?:js|css)$" {',
            'add_header Cache-Control "public, max-age=31536000, immutable";',
        ),
        ("location /assets/ {", 'add_header Cache-Control "public, max-age=3600, must-revalidate";'),
        (
            r'location ~* "^/voice-models/v[0-9]+/.*\.(?:wasm|onnx|js)$" {',
            'add_header Cache-Control "public, max-age=31536000, immutable";',
        ),
        ("location /voice-models/ {", 'add_header Cache-Control "public, max-age=300, must-revalidate";'),
        ("location /worklets/ {", 'add_header Cache-Control "public, max-age=3600, must-revalidate";'),
    )
    for marker, expected_cache_control in expected_blocks:
        start = config.index(marker)
        end = config.index("\n    }", start)
        block = config[start:end]
        assert expected_cache_control in block, f"Missing expected Cache-Control in {marker}"
        for header in required_security_headers:
            assert f"{header} " in block and 'always;' in block, f"Missing {header} inside {marker}"
    hashed_start = config.index(r'location ~* "^/assets/.*-[A-Za-z0-9_-]{8,}\.(?:js|css)$" {')
    hashed_block = config[hashed_start:config.index("\n    }", hashed_start)]
    assert "try_files $uri =404;" in hashed_block
    assert 'immutable" always;' not in hashed_block
    assets_start = config.index("location /assets/ {")
    assets_block = config[assets_start:config.index("\n    }", assets_start)]
    assert "try_files $uri =404;" in assets_block
    assert "immutable" not in assets_block
    voice_immutable_start = config.index(r'location ~* "^/voice-models/v[0-9]+/.*\.(?:wasm|onnx|js)$" {')
    voice_immutable_block = config[voice_immutable_start:config.index("\n    }", voice_immutable_start)]
    assert "try_files $uri =404;" in voice_immutable_block
    assert 'immutable" always;' not in voice_immutable_block
    voice_meta_start = config.index("location /voice-models/ {")
    voice_meta_block = config[voice_meta_start:config.index("\n    }", voice_meta_start)]
    assert "try_files $uri =404;" in voice_meta_block
    assert "immutable" not in voice_meta_block
    worklets_start = config.index("location /worklets/ {")
    worklets_block = config[worklets_start:config.index("\n    }", worklets_start)]
    assert "try_files $uri =404;" in worklets_block
    assert "immutable" not in worklets_block


def test_nginx_only_honors_forwarded_ips_from_an_explicit_trusted_proxy() -> None:
    config = (REPOSITORY_ROOT / "frontend" / "nginx.conf").read_text()
    compose = yaml.safe_load((REPOSITORY_ROOT / "deploy" / "docker-compose.yml").read_text())

    assert "set_real_ip_from ${TRUSTED_PROXY_CIDR};" in config
    assert "real_ip_header X-Forwarded-For;" in config
    assert "real_ip_recursive on;" in config
    proxy_cidr = compose["services"]["frontend"]["environment"]["TRUSTED_PROXY_CIDR"]
    assert proxy_cidr == "${TRUSTED_PROXY_CIDR:-127.0.0.1/32}"
    assert "0.0.0.0/0" not in config
    assert "0.0.0.0/0" not in proxy_cidr


def test_compose_uses_short_auth_lifetimes() -> None:
    compose = yaml.safe_load((REPOSITORY_ROOT / "deploy" / "docker-compose.yml").read_text())
    environment = compose["services"]["backend"]["environment"]

    assert environment["ACCESS_TOKEN_EXPIRE_MINUTES"] == "${ACCESS_TOKEN_EXPIRE_MINUTES:-15}"
    assert environment["REFRESH_SESSION_EXPIRE_DAYS"] == "${REFRESH_SESSION_EXPIRE_DAYS:-30}"
    assert environment["REFRESH_ROTATION_GRACE_SECONDS"] == "${REFRESH_ROTATION_GRACE_SECONDS:-10}"


def test_qdrant_is_loopback_only_and_shares_auth_configuration_with_backend() -> None:
    compose = yaml.safe_load((REPOSITORY_ROOT / "deploy" / "docker-compose.yml").read_text())
    qdrant = compose["services"]["qdrant"]
    assert qdrant["ports"] == ["127.0.0.1:${QDRANT_PORT:-6333}:6333"]
    assert qdrant["environment"]["QDRANT__SERVICE__API_KEY"] == "${QDRANT_API_KEY:-}"
    assert qdrant["environment"]["QDRANT__SERVICE__API_KEY"] == compose["services"]["backend"]["environment"]["QDRANT_API_KEY"]


def test_mysql_and_minio_ports_are_loopback_only() -> None:
    compose = yaml.safe_load((REPOSITORY_ROOT / "deploy" / "docker-compose.yml").read_text())
    assert compose["services"]["mysql"]["ports"] == ["127.0.0.1:${MYSQL_PORT:-3306}:3306"]
    assert compose["services"]["minio"]["ports"] == [
        "127.0.0.1:${MINIO_API_PORT:-9000}:9000",
        "127.0.0.1:${MINIO_CONSOLE_PORT:-9001}:9001",
    ]


@pytest.mark.parametrize("api_key", ["", "local-test-key"])
def test_qdrant_startup_unsets_only_empty_api_keys(tmp_path: Path, api_key: str) -> None:
    compose = yaml.safe_load((REPOSITORY_ROOT / "deploy" / "docker-compose.yml").read_text())
    # Model Compose's escaped-dollar handling, then observe the environment
    # inherited by the image's entrypoint without requiring Docker in CI.
    command = [part.replace("$$", "$") for part in compose["services"]["qdrant"]["command"]]
    entrypoint = tmp_path / "entrypoint.sh"
    entrypoint.write_text(
        '#!/bin/sh\n'
        'if [ "${QDRANT__SERVICE__API_KEY+x}" = x ]; then\n'
        '  printf "configured:%s" "$QDRANT__SERVICE__API_KEY"\n'
        'else\n'
        '  printf "unconfigured"\n'
        'fi\n'
    )
    entrypoint.chmod(0o755)
    result = subprocess.run(
        command, cwd=tmp_path, env={"QDRANT__SERVICE__API_KEY": api_key},
        capture_output=True, text=True, check=True, timeout=5,
    )
    assert result.stdout == (f"configured:{api_key}" if api_key else "unconfigured")


def test_vite_development_server_proxies_same_origin_api_and_websockets() -> None:
    config = (REPOSITORY_ROOT / "frontend" / "vite.config.ts").read_text()

    assert "'/api':" in config
    assert "target: 'http://127.0.0.1:8010'" in config
    assert "ws: true" in config


@pytest.mark.parametrize("file_limit", [31457280, 52428800])
def test_nginx_upload_limit_tracks_backend_with_multipart_headroom(file_limit: int) -> None:
    compose = yaml.safe_load((REPOSITORY_ROOT / "deploy" / "docker-compose.yml").read_text())
    backend_limit = compose["services"]["backend"]["environment"]["MEDIA_MAX_UPLOAD_BYTES"]
    assert compose["services"]["frontend"]["environment"]["MEDIA_MAX_UPLOAD_BYTES"] == backend_limit
    script = REPOSITORY_ROOT / "frontend" / "docker" / "19-media-upload-limit.envsh"
    result = subprocess.run(
        ['sh', '-ec', '. "$1"; printf "%s" "$CULINA_MAX_REQUEST_BYTES"', 'test', str(script)],
        env={"MEDIA_MAX_UPLOAD_BYTES": str(file_limit)}, capture_output=True, text=True, check=True,
    )
    assert int(result.stdout) == file_limit + 1048576
    config = (REPOSITORY_ROOT / "frontend" / "nginx.conf").read_text()
    assert 'client_max_body_size ${CULINA_MAX_REQUEST_BYTES};' in config
    assert 'error_page 413 = @upload_too_large;' in config
    assert 'default_type application/json;' in config
    assert '请压缩文件后重试' in config


def test_backend_container_disables_query_bearing_uvicorn_access_log() -> None:
    dockerfile = (REPOSITORY_ROOT / "backend" / "Dockerfile").read_text()

    assert "--no-access-log" in dockerfile


def test_backend_waits_for_healthy_minio_before_privacy_bootstrap() -> None:
    compose = yaml.safe_load((REPOSITORY_ROOT / "deploy" / "docker-compose.yml").read_text())

    minio = compose["services"]["minio"]
    backend = compose["services"]["backend"]
    assert minio["healthcheck"]["test"] == [
        "CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:9000/minio/health/ready",
    ]
    assert backend["depends_on"]["minio"]["condition"] == "service_healthy"


def test_compose_decouples_migrate_and_backend_serve_responsibilities() -> None:
    compose = yaml.safe_load((REPOSITORY_ROOT / "deploy" / "docker-compose.yml").read_text())

    migrate = compose["services"]["migrate"]
    backend = compose["services"]["backend"]
    assert migrate["command"] == ["migrate"]
    assert migrate["restart"] == "no"
    assert migrate["depends_on"]["mysql"]["condition"] == "service_healthy"
    assert backend["environment"]["CULINA_AUTO_MIGRATE"] == "false"
    assert backend["depends_on"]["migrate"]["condition"] == "service_completed_successfully"


@pytest.mark.parametrize(
    ("args", "env_overrides", "expected_lines"),
    [
        (["migrate"], {}, ["alembic:upgrade head"]),
        (
            ["serve", "uvicorn", "app.main:app", "--no-access-log"],
            {"CULINA_AUTO_MIGRATE": "false"},
            ["uvicorn:app.main:app --no-access-log"],
        ),
        (
            ["serve", "uvicorn", "app.main:app", "--no-access-log"],
            {},
            ["alembic:upgrade head", "uvicorn:app.main:app --no-access-log"],
        ),
        (
            ["uvicorn", "tests.deployment.websocket_echo_server:app", "--port", "8010"],
            {},
            ["uvicorn:tests.deployment.websocket_echo_server:app --port 8010"],
        ),
    ],
)
def test_backend_entrypoint_routes_migrate_serve_and_custom_commands(
    tmp_path: Path,
    args: list[str],
    env_overrides: dict[str, str],
    expected_lines: list[str],
) -> None:
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    for tool in ("alembic", "uvicorn"):
        stub = stub_bin / tool
        stub.write_text(f'#!/bin/sh\nprintf "{tool}:%s\\n" "$*"\n')
        stub.chmod(0o755)

    entrypoint = REPOSITORY_ROOT / "backend" / "docker-entrypoint.sh"
    env = {"PATH": f"{stub_bin}:/usr/bin:/bin", **env_overrides}
    result = subprocess.run(
        ["sh", str(entrypoint), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    assert result.stdout.splitlines() == expected_lines


def test_lite_compose_is_minimal_secure_and_uses_local_media_with_disabled_vector_backend() -> None:
    lite = yaml.safe_load((REPOSITORY_ROOT / "deploy" / "docker-compose.lite.yml").read_text())

    assert set(lite["services"].keys()) == {"mysql", "migrate", "backend", "frontend"}
    assert "minio" not in lite["services"]
    assert "qdrant" not in lite["services"]

    mysql_service = lite["services"]["mysql"]
    migrate_service = lite["services"]["migrate"]
    backend_service = lite["services"]["backend"]
    frontend_service = lite["services"]["frontend"]
    backend_env = backend_service["environment"]

    assert mysql_service["ports"] == ["127.0.0.1:${MYSQL_PORT:-3306}:3306"]
    assert migrate_service["command"] == ["migrate"]
    assert migrate_service["restart"] == "no"
    assert migrate_service["depends_on"]["mysql"]["condition"] == "service_healthy"

    assert backend_env["CULINA_AUTO_MIGRATE"] == "false"
    assert backend_env["MEDIA_STORAGE_BACKEND"] == "local"
    assert backend_env["MEDIA_LOCAL_ROOT"] == "/app/storage/media"
    assert backend_env["SEARCH_VECTOR_BACKEND"] == "disabled"
    assert backend_env["MODEL_USAGE_MODE"] == "${MODEL_USAGE_MODE:-simple}"
    assert backend_env["DB_POOL_SIZE"] == "${DB_POOL_SIZE:-8}"
    assert backend_env["DB_MAX_OVERFLOW"] == "${DB_MAX_OVERFLOW:-12}"
    assert backend_env["ACCESS_TOKEN_EXPIRE_MINUTES"] == "${ACCESS_TOKEN_EXPIRE_MINUTES:-15}"
    assert backend_env["REFRESH_SESSION_EXPIRE_DAYS"] == "${REFRESH_SESSION_EXPIRE_DAYS:-30}"
    assert backend_env["REFRESH_ROTATION_GRACE_SECONDS"] == "${REFRESH_ROTATION_GRACE_SECONDS:-10}"
    assert backend_service["depends_on"]["mysql"]["condition"] == "service_healthy"
    assert backend_service["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert f"culina_lite_media_data:{backend_env['MEDIA_LOCAL_ROOT']}" in backend_service["volumes"]
    assert "culina_lite_backend_secrets:/app/storage/secrets" in backend_service["volumes"]

    assert frontend_service["environment"]["TRUSTED_PROXY_CIDR"] == "${TRUSTED_PROXY_CIDR:-127.0.0.1/32}"
    assert frontend_service["environment"]["MEDIA_MAX_UPLOAD_BYTES"] == backend_env["MEDIA_MAX_UPLOAD_BYTES"]
    assert frontend_service["depends_on"]["backend"]["condition"] == "service_healthy"
