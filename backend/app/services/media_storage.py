from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from io import BytesIO
import os
from pathlib import Path
import stat
import tempfile
from threading import Lock
from typing import Any, Protocol

from fastapi import HTTPException, status
from minio.error import S3Error

MEDIA_STREAM_CHUNK_BYTES = 64 * 1024

CONTENT_TYPES_BY_EXTENSION = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}


def content_type_for_object_key(object_key: str) -> str:
    return CONTENT_TYPES_BY_EXTENSION.get(Path(object_key).suffix.lower(), "application/octet-stream")


def _parse_content_length(raw: object) -> int | None:
    if raw is None:
        return None
    try:
        parsed = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _noop_close() -> None:
    return None


@dataclass(slots=True)
class MediaContentStream:
    chunks: Iterator[bytes]
    content_type: str
    content_length: int | None = None
    close: Callable[[], None] = _noop_close


class MediaStorageBackend(Protocol):
    def ensure_ready(self) -> None: ...

    def put_object(self, *, object_key: str, payload: bytes, content_type: str) -> None: ...

    def read_bytes(self, object_key: str, *, not_found_detail: str) -> bytes: ...

    def open_stream(self, object_key: str, *, not_found_detail: str) -> MediaContentStream: ...

    def remove_object(self, object_key: str) -> bool: ...


class MinioMediaStorage:
    def __init__(self, *, bucket: str, client_factory: Callable[[], Any]) -> None:
        self._bucket = bucket
        self._client_factory = client_factory

    def ensure_ready(self) -> None:
        client = self._client_factory()
        if not client.bucket_exists(self._bucket):
            try:
                client.make_bucket(self._bucket)
            except S3Error as exc:
                if exc.code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                    raise
        try:
            client.delete_bucket_policy(self._bucket)
        except S3Error as exc:
            if exc.code != "NoSuchBucketPolicy":
                raise

    def put_object(self, *, object_key: str, payload: bytes, content_type: str) -> None:
        client = self._client_factory()
        try:
            client.put_object(
                self._bucket,
                object_key,
                BytesIO(payload),
                length=len(payload),
                content_type=content_type,
            )
        except S3Error as exc:
            if exc.code != "NoSuchBucket":
                raise
            # Lazily recover once for standalone scripts run outside app lifespan.
            self.ensure_ready()
            client.put_object(
                self._bucket,
                object_key,
                BytesIO(payload),
                length=len(payload),
                content_type=content_type,
            )

    def read_bytes(self, object_key: str, *, not_found_detail: str) -> bytes:
        response = None
        try:
            response = self._client_factory().get_object(self._bucket, object_key)
            return response.read()
        except S3Error as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=not_found_detail,
            ) from exc
        finally:
            if response is not None:
                try:
                    response.close()
                finally:
                    release = getattr(response, "release_conn", None)
                    if callable(release):
                        release()

    def open_stream(self, object_key: str, *, not_found_detail: str) -> MediaContentStream:
        try:
            response = self._client_factory().get_object(self._bucket, object_key)
        except S3Error as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=not_found_detail,
            ) from exc

        headers = getattr(response, "headers", None) or {}
        content_type = headers.get("Content-Type") or headers.get("content-type") or content_type_for_object_key(object_key)
        content_length = _parse_content_length(
            headers.get("Content-Length") if "Content-Length" in headers else headers.get("content-length")
        )
        closed = False
        close_lock = Lock()

        def _close() -> None:
            nonlocal closed
            with close_lock:
                if closed:
                    return
                closed = True
            try:
                response.close()
            finally:
                release = getattr(response, "release_conn", None)
                if callable(release):
                    release()

        def _iter_chunks() -> Iterator[bytes]:
            try:
                stream_fn = getattr(response, "stream", None)
                if callable(stream_fn):
                    for chunk in stream_fn(MEDIA_STREAM_CHUNK_BYTES):
                        if chunk:
                            yield chunk
                else:
                    while True:
                        chunk = response.read(MEDIA_STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        yield chunk
            finally:
                _close()

        return MediaContentStream(
            chunks=_iter_chunks(),
            content_type=str(content_type),
            content_length=content_length,
            close=_close,
        )

    def remove_object(self, object_key: str) -> bool:
        try:
            self._client_factory().remove_object(self._bucket, object_key)
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchBucket"}:
                return False
            raise
        return True


def _validate_object_key_parts(object_key: str) -> tuple[str, ...]:
    if not object_key or "\x00" in object_key or "\\" in object_key or object_key.startswith("/"):
        raise ValueError("Invalid media object key")
    parts = tuple(object_key.split("/"))
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Invalid media object key")
    return parts


class LocalMediaStorage:
    def __init__(self, *, root_dir: str | Path) -> None:
        self._root = Path(root_dir)

    def _validated_root(self, *, create: bool) -> Path:
        if self._root.is_symlink():
            raise RuntimeError("MEDIA_LOCAL_ROOT must not be a symlink")
        if create:
            self._root.mkdir(parents=True, exist_ok=True)
        if not self._root.exists() or not self._root.is_dir():
            raise RuntimeError("MEDIA_LOCAL_ROOT must be a directory")
        return self._root.resolve(strict=True)

    def _safe_target_path(self, object_key: str, *, create_parents: bool) -> Path:
        parts = _validate_object_key_parts(object_key)
        root_resolved = self._validated_root(create=create_parents)
        current = root_resolved
        for part in parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise ValueError("Symlink directory is not permitted in media storage")
            if create_parents and not current.exists():
                current.mkdir(exist_ok=True)
        target = current / parts[-1]
        if target.is_symlink():
            raise ValueError("Symlink file is not permitted in media storage")
        resolved_target = target.resolve(strict=False)
        if not resolved_target.is_relative_to(root_resolved):
            raise ValueError("Media object path escapes MEDIA_LOCAL_ROOT")
        return resolved_target

    def ensure_ready(self) -> None:
        root_resolved = self._validated_root(create=True)
        fd, probe_path = tempfile.mkstemp(dir=root_resolved, prefix=".culina-media-probe-")
        try:
            os.close(fd)
        finally:
            Path(probe_path).unlink(missing_ok=True)

    def put_object(self, *, object_key: str, payload: bytes, content_type: str) -> None:
        _ = content_type
        target = self._safe_target_path(object_key, create_parents=True)
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-media-")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
            os.replace(tmp_path, target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def read_bytes(self, object_key: str, *, not_found_detail: str) -> bytes:
        stream = self.open_stream(object_key, not_found_detail=not_found_detail)
        try:
            return b"".join(stream.chunks)
        finally:
            stream.close()

    def open_stream(self, object_key: str, *, not_found_detail: str) -> MediaContentStream:
        try:
            target = self._safe_target_path(object_key, create_parents=False)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=not_found_detail,
            ) from exc

        if not target.is_file() or target.is_symlink():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=not_found_detail,
            )

        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(target, flags)
        except OSError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=not_found_detail,
            ) from exc

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                os.close(fd)
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=not_found_detail,
                )
            content_length = st.st_size
            handle = os.fdopen(fd, "rb")
        except HTTPException:
            raise
        except OSError as exc:
            os.close(fd)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=not_found_detail,
            ) from exc

        closed = False
        close_lock = Lock()

        def _close() -> None:
            nonlocal closed
            with close_lock:
                if closed:
                    return
                closed = True
            handle.close()

        def _iter_chunks() -> Iterator[bytes]:
            try:
                while True:
                    chunk = handle.read(MEDIA_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    yield chunk
            finally:
                _close()

        return MediaContentStream(
            chunks=_iter_chunks(),
            content_type=content_type_for_object_key(object_key),
            content_length=content_length,
            close=_close,
        )

    def remove_object(self, object_key: str) -> bool:
        try:
            root_resolved = self._validated_root(create=False)
            target = self._safe_target_path(object_key, create_parents=False)
        except (ValueError, RuntimeError):
            return False
        try:
            target.unlink()
        except FileNotFoundError:
            return False
        current = target.parent
        while current != root_resolved and current.is_relative_to(root_resolved):
            try:
                current.rmdir()
            except OSError:
                break
            current = current.parent
        return True
