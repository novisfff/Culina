from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import HTTPException, UploadFile
from minio.error import S3Error
from PIL import Image
import pytest
from starlette.requests import ClientDisconnect

from app.api.media import _ClosableStreamingResponse, _release_db_session_before_stream
from app.core.enums import MediaSource
from app.models.domain import MediaAsset
import app.services.media as media_service
from app.services.media import (
    _put_media_object,
    _read_validated_upload,
    _storage_client,
    build_media_variants,
    open_media_asset_stream,
    read_media_asset_content,
    save_generated_asset,
)
from app.services.media_storage import LocalMediaStorage


def _make_png(width: int = 8, height: int = 6) -> bytes:
    output = BytesIO()
    Image.new("RGB", (width, height), (210, 107, 51)).save(output, format="PNG")
    return output.getvalue()


def _s3_error(code: str) -> S3Error:
    return S3Error(
        code=code,
        message=code,
        resource="/bucket",
        request_id="req-1",
        host_id="host-1",
        response=MagicMock(),
    )


def test_minio_storage_client_is_process_singleton_keyed_by_settings() -> None:
    created: list[tuple[tuple, dict]] = []

    def fake_minio(*args, **kwargs):
        instance = SimpleNamespace(args=args, kwargs=kwargs)
        created.append((args, kwargs))
        return instance

    settings_a = SimpleNamespace(
        minio_endpoint="127.0.0.1:9000",
        minio_access_key="key-a",
        minio_secret_key="secret-a",
        minio_secure=False,
    )
    settings_b = SimpleNamespace(
        minio_endpoint="127.0.0.1:9001",
        minio_access_key="key-a",
        minio_secret_key="secret-a",
        minio_secure=False,
    )

    old_cache = media_service._MINIO_CLIENT_CACHE
    media_service._MINIO_CLIENT_CACHE = None
    try:
        with patch("app.services.media.Minio", side_effect=fake_minio):
            with patch("app.services.media.get_settings", return_value=settings_a):
                first = _storage_client()
                second = _storage_client()
            assert first is second
            assert len(created) == 1

            with patch("app.services.media.get_settings", return_value=settings_b):
                third = _storage_client()
            assert third is not first
            assert len(created) == 2
    finally:
        media_service._MINIO_CLIENT_CACHE = old_cache


def test_put_media_object_avoids_bucket_admin_amplification_and_recovers_missing_bucket() -> None:
    client = MagicMock()
    settings = SimpleNamespace(minio_bucket="culina-media", media_storage_backend="minio")

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media._storage_client", return_value=client),
    ):
        _put_media_object(object_key="fam/orig.png", payload=_make_png(), content_type="image/png")
        build_media_variants(family_id="fam", asset_id="photo-1", payload=_make_png())

    assert client.put_object.call_count == 4
    client.bucket_exists.assert_not_called()
    client.delete_bucket_policy.assert_not_called()

    # Lazy recovery once on NoSuchBucket (e.g., standalone migration scripts).
    client_missing = MagicMock()
    client_missing.bucket_exists.return_value = False
    client_missing.put_object.side_effect = [_s3_error("NoSuchBucket"), None]
    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media._storage_client", return_value=client_missing),
    ):
        _put_media_object(object_key="fam/recover.png", payload=b"abc", content_type="image/png")

    assert client_missing.put_object.call_count == 2
    client_missing.make_bucket.assert_called_once_with("culina-media")
    client_missing.delete_bucket_policy.assert_called_once_with("culina-media")


def test_minio_streaming_skips_stat_object_and_releases_connection_on_early_close() -> None:
    fake_response = MagicMock()
    fake_response.headers = {"Content-Type": "image/webp", "Content-Length": "10"}
    fake_response.stream.return_value = iter((b"hello", b"world"))

    client = MagicMock()
    client.get_object.return_value = fake_response
    asset = MediaAsset(
        id="photo-1",
        family_id="fam-1",
        name="dish.png",
        url="/media/fam-1/dish.png",
        file_path="fam-1/dish.png",
        source=MediaSource.UPLOAD,
        alt="dish",
    )

    with (
        patch(
            "app.services.media.get_settings",
            return_value=SimpleNamespace(minio_bucket="culina-media", media_storage_backend="minio"),
        ),
        patch("app.services.media._storage_client", return_value=client),
    ):
        stream = open_media_asset_stream(asset, "original")
        assert stream.content_type == "image/webp"
        assert stream.content_length == 10
        client.stat_object.assert_not_called()

        # Simulate client disconnect after reading only the first chunk.
        first_chunk = next(stream.chunks)
        assert first_chunk == b"hello"
        stream.chunks.close()

    fake_response.close.assert_called_once()
    fake_response.release_conn.assert_called_once()

    # Full read helper also works without stat_object.
    fake_response_full = MagicMock()
    fake_response_full.headers = {"Content-Type": "image/png", "Content-Length": "4"}
    fake_response_full.stream.return_value = iter((b"ab", b"cd"))
    client.get_object.return_value = fake_response_full
    with (
        patch(
            "app.services.media.get_settings",
            return_value=SimpleNamespace(minio_bucket="culina-media", media_storage_backend="minio"),
        ),
        patch("app.services.media._storage_client", return_value=client),
    ):
        payload, content_type = read_media_asset_content(asset, "original")
    assert payload == b"abcd"
    assert content_type == "image/png"
    client.stat_object.assert_not_called()


def test_release_db_session_before_stream_closes_non_static_pool_sessions() -> None:
    pooled_db = MagicMock()
    pooled_db.get_bind.return_value = SimpleNamespace(pool=object())
    _release_db_session_before_stream(pooled_db)
    pooled_db.close.assert_called_once()


def test_local_media_storage_roundtrip_and_path_traversal_symlink_guards(tmp_path: Path) -> None:
    storage_root = tmp_path / "media-root"
    storage = LocalMediaStorage(root_dir=storage_root)
    storage.ensure_ready()

    storage.put_object(object_key="fam-1/dish.png", payload=b"png-bytes", content_type="image/png")
    assert storage.read_bytes("fam-1/dish.png", not_found_detail="missing") == b"png-bytes"

    stream = storage.open_stream("fam-1/dish.png", not_found_detail="missing")
    assert stream.content_type == "image/png"
    assert stream.content_length == 9
    assert b"".join(stream.chunks) == b"png-bytes"

    storage.remove_object("fam-1/dish.png")
    with pytest.raises(HTTPException) as missing_exc:
        storage.open_stream("fam-1/dish.png", not_found_detail="missing")
    assert missing_exc.value.status_code == 404

    for bad_key in ("../escape.png", "/abs.png", "fam-1/../other.png", "fam-1\\win.png", "fam-1/\x00.png"):
        with pytest.raises(ValueError):
            storage.put_object(object_key=bad_key, payload=b"x", content_type="image/png")
        with pytest.raises(HTTPException) as bad_read:
            storage.open_stream(bad_key, not_found_detail="missing")
        assert bad_read.value.status_code == 404

    outside = tmp_path / "secret.txt"
    outside.write_bytes(b"secret")
    fam_dir = storage_root / "fam-1"
    fam_dir.mkdir(parents=True, exist_ok=True)
    symlink_file = fam_dir / "link.png"
    symlink_file.symlink_to(outside)
    with pytest.raises(HTTPException) as sym_exc:
        storage.open_stream("fam-1/link.png", not_found_detail="missing")
    assert sym_exc.value.status_code == 404

    symlink_root = tmp_path / "symlink-root"
    symlink_root.symlink_to(storage_root)
    with pytest.raises(RuntimeError, match="symlink"):
        LocalMediaStorage(root_dir=symlink_root).ensure_ready()


def test_upload_and_generated_asset_reject_corrupt_images_and_pixel_bombs() -> None:
    corrupt_png = UploadFile(
        filename="broken.png",
        file=BytesIO(b"\x89PNG\r\n\x1a\n" + b"corrupted-not-a-valid-ihdr"),
        headers={"content-type": "image/png"},
    )
    with patch(
        "app.services.media.get_settings",
        return_value=SimpleNamespace(media_max_image_pixels=36_000_000),
    ):
        with pytest.raises(HTTPException) as corrupt_exc:
            _read_validated_upload(corrupt_png, 1024 * 1024)
    assert corrupt_exc.value.status_code == 400
    assert "损坏" in corrupt_exc.value.detail

    # Exceeding configured pixel limit must be rejected before full decode.
    bomb_upload = UploadFile(
        filename="huge.png",
        file=BytesIO(_make_png(20, 20)),
        headers={"content-type": "image/png"},
    )
    with patch(
        "app.services.media.get_settings",
        return_value=SimpleNamespace(media_max_image_pixels=100),
    ):
        with pytest.raises(HTTPException) as bomb_exc:
            _read_validated_upload(bomb_upload, 1024 * 1024)
    assert bomb_exc.value.status_code == 400
    assert "分辨率" in bomb_exc.value.detail

    # Raster AI generated assets also enforce pixel limits before writing storage.
    db = MagicMock()
    with (
        patch(
            "app.services.media.get_settings",
            return_value=SimpleNamespace(media_max_image_pixels=100),
        ),
        patch("app.services.media._put_media_object") as put_object,
    ):
        with pytest.raises(HTTPException) as gen_exc:
            save_generated_asset(
                db,
                family_id="fam-1",
                user_id="user-1",
                title="bomb",
                binary_payload=_make_png(20, 20),
                file_extension=".png",
            )
    assert gen_exc.value.status_code == 400
    put_object.assert_not_called()


def test_closable_streaming_response_releases_minio_stream_on_early_disconnect_before_first_chunk() -> None:
    asset = MediaAsset(
        id="photo-early-disconnect",
        family_id="fam-1",
        name="dish.png",
        url="/media/fam-1/dish.png",
        file_path="fam-1/dish.png",
        source=MediaSource.UPLOAD,
        alt="dish",
    )

    def _open_mock_stream():
        fake_response = MagicMock()
        fake_response.headers = {"Content-Type": "image/png", "Content-Length": "10"}
        fake_response.stream.return_value = iter((b"hello", b"world"))
        client = MagicMock()
        client.get_object.return_value = fake_response
        with (
            patch(
                "app.services.media.get_settings",
                return_value=SimpleNamespace(minio_bucket="culina-media", media_storage_backend="minio"),
            ),
            patch("app.services.media._storage_client", return_value=client),
        ):
            stream = open_media_asset_stream(asset, "original")
        return stream, fake_response

    # Case 1: ASGI < 2.4 client disconnects immediately before the first chunk is iterated.
    stream_23, response_23 = _open_mock_stream()
    asgi_response_23 = _ClosableStreamingResponse(
        stream_23.chunks,
        close_callback=stream_23.close,
        media_type=stream_23.content_type,
    )

    async def _run_disconnect_asgi_23() -> None:
        async def receive():
            return {"type": "http.disconnect"}

        async def send(_message):
            await asyncio.sleep(0.05)

        await asgi_response_23(
            {"type": "http", "asgi": {"spec_version": "2.3"}},
            receive,
            send,
        )

    asyncio.run(_run_disconnect_asgi_23())
    response_23.close.assert_called_once()
    response_23.release_conn.assert_called_once()

    # Case 2: ASGI >= 2.4 send raises OSError (translated to ClientDisconnect).
    stream_24, response_24 = _open_mock_stream()
    asgi_response_24 = _ClosableStreamingResponse(
        stream_24.chunks,
        close_callback=stream_24.close,
        media_type=stream_24.content_type,
    )

    async def _run_disconnect_asgi_24() -> None:
        async def receive():
            return {"type": "http.disconnect"}

        async def send(_message):
            raise OSError("broken pipe")

        with pytest.raises(ClientDisconnect):
            await asgi_response_24(
                {"type": "http", "asgi": {"spec_version": "2.4"}},
                receive,
                send,
            )

    asyncio.run(_run_disconnect_asgi_24())
    response_24.close.assert_called_once()
    response_24.release_conn.assert_called_once()
