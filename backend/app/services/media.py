from __future__ import annotations
from io import BytesIO
import logging
from pathlib import Path
from threading import Lock
from typing import Any, Iterable
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import HTTPException, UploadFile, status
from minio import Minio
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.core.config import get_settings
from app.core.enums import ImageGenerationMode, MediaSource
from app.core.utils import create_id, utcnow
from app.models.domain import Family, MediaAsset
from app.services.access_tickets import MediaVariantName, create_media_access_ticket
from app.services.media_storage import (
    LocalMediaStorage,
    MediaContentStream,
    MediaStorageBackend,
    MinioMediaStorage,
)

DEFAULT_MEDIA_MAX_IMAGE_PIXELS = 36_000_000
DEFAULT_MEDIA_FAMILY_QUOTA_BYTES = 2 * 1024 * 1024 * 1024
MEDIA_GC_DELETING_ENTITY_TYPE = "__gc_deleting__"
MEDIA_QUOTA_EXCEEDED_DETAIL = "家庭媒体存储空间已达到上限，请清理不需要的图片后再试"
logger = logging.getLogger(__name__)


class MediaQuotaExceededError(HTTPException):
    def __init__(self, detail: str = MEDIA_QUOTA_EXCEEDED_DETAIL) -> None:
        super().__init__(
            status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
            detail=detail,
        )


def active_media_asset_condition():
    return or_(
        MediaAsset.entity_type.is_(None),
        MediaAsset.entity_type != MEDIA_GC_DELETING_ENTITY_TYPE,
    )
# Bound Pillow's global decompression bomb limit alongside per-request checks.
Image.MAX_IMAGE_PIXELS = max(DEFAULT_MEDIA_MAX_IMAGE_PIXELS, 64_000_000)

_MINIO_CLIENT_LOCK = Lock()
_MINIO_CLIENT_CACHE: tuple[tuple[str, str, str, bool], Minio] | None = None

ALLOWED_CONTENT_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}

GENERATED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".svg"}
MEDIA_VARIANT_SPECS = {
    "thumb": 320,
    "card": 640,
    "large": 1024,
}
MEDIA_VARIANT_CONTENT_TYPE = "image/webp"
MEDIA_VARIANT_QUALITY = 82
MEDIA_VARIANT_METHOD = 6
AI_IMAGE_INPUT_MAX_EDGE = 1536
AI_IMAGE_INPUT_CONTENT_TYPE = "image/jpeg"
AI_IMAGE_INPUT_QUALITY = 86


def _detect_image_content_type(payload: bytes) -> str | None:
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if payload.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if payload.startswith(b"BM"):
        return "image/bmp"
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "image/webp"
    return None


def _sanitize_basename(name: str) -> str:
    cleaned = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in name)
    return cleaned[:80] or "media"


def _storage_client() -> Minio:
    global _MINIO_CLIENT_CACHE
    settings = get_settings()
    cache_key = (
        settings.minio_endpoint,
        settings.minio_access_key,
        settings.minio_secret_key,
        bool(settings.minio_secure),
    )
    cached = _MINIO_CLIENT_CACHE
    if cached is not None and cached[0] == cache_key:
        return cached[1]
    with _MINIO_CLIENT_LOCK:
        cached = _MINIO_CLIENT_CACHE
        if cached is not None and cached[0] == cache_key:
            return cached[1]
        client = Minio(
            settings.minio_endpoint,
            access_key=settings.minio_access_key,
            secret_key=settings.minio_secret_key,
            secure=settings.minio_secure,
        )
        _MINIO_CLIENT_CACHE = (cache_key, client)
        return client


def _media_storage() -> MediaStorageBackend:
    settings = get_settings()
    backend = str(getattr(settings, "media_storage_backend", "minio")).strip().lower()
    if backend == "local":
        root_dir = str(getattr(settings, "media_local_root", "storage/media"))
        return LocalMediaStorage(root_dir=root_dir)
    return MinioMediaStorage(
        bucket=settings.minio_bucket,
        client_factory=_storage_client,
    )


def ensure_media_bucket() -> None:
    _media_storage().ensure_ready()


def _object_key(*, family_id: str, file_name: str) -> str:
    return f"{family_id}/{file_name}"


def _public_url(object_key: str) -> str:
    return f"/media/{object_key}"


def signed_media_content_access(asset: MediaAsset, variant: MediaVariantName) -> dict[str, Any]:
    ticket = create_media_access_ticket(
        media_id=asset.id,
        family_id=asset.family_id,
        variant=variant,
    )
    query = urlencode(
        {
            "variant": variant,
            "ticket": ticket.token,
            "expires_at": ticket.expires_at.isoformat(),
        }
    )
    return {
        "url": f"/api/media/{asset.id}/content?{query}",
        "url_expires_at": ticket.expires_at,
    }


def signed_media_content_url(asset: MediaAsset, variant: MediaVariantName) -> str:
    return str(signed_media_content_access(asset, variant)["url"])


def signed_media_variants(asset: MediaAsset) -> dict[str, dict[str, Any]] | None:
    if not asset.variants:
        return None
    signed: dict[str, dict[str, Any]] = {}
    for variant in ("thumb", "card", "large"):
        value = asset.variants.get(variant)
        if not isinstance(value, dict):
            continue
        signed[variant] = {
            **value,
            **signed_media_content_access(asset, variant),
        }
    return signed or None


def _put_media_object(*, object_key: str, payload: bytes, content_type: str) -> None:
    _media_storage().put_object(
        object_key=object_key,
        payload=payload,
        content_type=content_type,
    )


def _remove_object(object_key: str, *, ignore_errors: bool = True) -> bool:
    try:
        return _media_storage().remove_object(object_key)
    except Exception:
        if not ignore_errors:
            raise
        logger.warning("Best-effort media object cleanup failed key=%s", object_key, exc_info=True)
        return False


def _object_key_from_public_url(url: str) -> str | None:
    prefix = "/media/"
    if not url.startswith(prefix):
        return None
    return url[len(prefix) :]


def _variant_object_key(*, family_id: str, asset_id: str, variant_name: str) -> str:
    return f"{family_id}/variants/{asset_id}/{variant_name}.webp"


def _serialize_variant(*, object_key: str, width: int, height: int, byte_size: int) -> dict[str, Any]:
    return {
        "url": _public_url(object_key),
        "width": width,
        "height": height,
        "content_type": MEDIA_VARIANT_CONTENT_TYPE,
        "byte_size": byte_size,
    }


def _normalize_raster_image(image: Image.Image) -> Image.Image:
    normalized = ImageOps.exif_transpose(image)
    if normalized.mode in {"RGBA", "LA"} or (normalized.mode == "P" and "transparency" in normalized.info):
        background = Image.new("RGB", normalized.size, (255, 255, 255))
        alpha = normalized.convert("RGBA")
        background.paste(alpha, mask=alpha.getchannel("A"))
        return background
    if normalized.mode != "RGB":
        return normalized.convert("RGB")
    return normalized


def _configured_max_image_pixels() -> int:
    settings = get_settings()
    raw = getattr(settings, "media_max_image_pixels", DEFAULT_MEDIA_MAX_IMAGE_PIXELS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MEDIA_MAX_IMAGE_PIXELS
    return value if value > 0 else DEFAULT_MEDIA_MAX_IMAGE_PIXELS


def _decode_and_normalize_raster_image(
    payload: bytes,
    *,
    max_pixels: int | None = None,
    corrupt_detail: str = "图片文件已损坏或无法解析，请重新选择",
) -> Image.Image:
    pixel_limit = max_pixels if max_pixels is not None else _configured_max_image_pixels()
    try:
        with Image.open(BytesIO(payload)) as source:
            width, height = source.size
            if width <= 0 or height <= 0 or (width * height) > pixel_limit:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="图片分辨率超过安全限制，请缩放后重试",
                )
            source.load()
            return _normalize_raster_image(source)
    except HTTPException:
        raise
    except Image.DecompressionBombError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="图片分辨率超过安全限制，请缩放后重试",
        ) from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=corrupt_detail,
        ) from exc


def build_media_variants(
    *,
    family_id: str,
    asset_id: str,
    payload: bytes,
    decoded_image: Image.Image | None = None,
) -> dict[str, dict[str, Any]]:
    variants: dict[str, dict[str, Any]] = {}
    if decoded_image is not None:
        image = decoded_image
    else:
        try:
            image = _decode_and_normalize_raster_image(payload)
        except HTTPException:
            return variants

    try:
        for variant_name, max_edge in MEDIA_VARIANT_SPECS.items():
            variant = image.copy()
            variant.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            output = BytesIO()
            variant.save(
                output,
                format="WEBP",
                quality=MEDIA_VARIANT_QUALITY,
                method=MEDIA_VARIANT_METHOD,
            )
            variant_payload = output.getvalue()
            object_key = _variant_object_key(
                family_id=family_id,
                asset_id=asset_id,
                variant_name=variant_name,
            )
            _put_media_object(
                object_key=object_key,
                payload=variant_payload,
                content_type=MEDIA_VARIANT_CONTENT_TYPE,
            )
            variants[variant_name] = _serialize_variant(
                object_key=object_key,
                width=variant.width,
                height=variant.height,
                byte_size=len(variant_payload),
            )
    except Exception:
        delete_media_variants(variants)
        return {}
    return variants


def delete_media_variants(variants: dict[str, Any] | None) -> None:
    if not variants:
        return
    for value in variants.values():
        if not isinstance(value, dict):
            continue
        url = value.get("url")
        if not isinstance(url, str):
            continue
        object_key = _object_key_from_public_url(url)
        if object_key:
            _remove_object(object_key)


def read_media_object(asset: MediaAsset) -> bytes:
    return _media_storage().read_bytes(
        asset.file_path,
        not_found_detail="Reference media file not found",
    )


def resolve_media_asset_object_key(
    asset: MediaAsset,
    variant: MediaVariantName,
) -> str:
    if variant == "original":
        object_key = asset.file_path
        if not object_key or not object_key.startswith(f"{asset.family_id}/"):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Media file not found",
            )
        return object_key
    value = (asset.variants or {}).get(variant)
    url = value.get("url") if isinstance(value, dict) else None
    object_key = _object_key_from_public_url(url) if isinstance(url, str) else None
    if not object_key or not object_key.startswith(f"{asset.family_id}/"):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Media variant not found",
        )
    return object_key


def open_media_object_stream(object_key: str) -> MediaContentStream:
    return _media_storage().open_stream(
        object_key,
        not_found_detail="Media file not found",
    )


def open_media_asset_stream(
    asset: MediaAsset,
    variant: MediaVariantName,
) -> MediaContentStream:
    object_key = resolve_media_asset_object_key(asset, variant)
    return open_media_object_stream(object_key)


def read_media_asset_content(
    asset: MediaAsset,
    variant: MediaVariantName,
) -> tuple[bytes, str]:
    stream = open_media_asset_stream(asset, variant)
    try:
        return b"".join(stream.chunks), stream.content_type
    finally:
        stream.close()


def read_media_object_for_ai(asset: MediaAsset) -> tuple[bytes, str]:
    payload = read_media_object(asset)
    image = _decode_and_normalize_raster_image(
        payload,
        corrupt_detail="AI 图片附件格式不受支持",
    )

    image.thumbnail((AI_IMAGE_INPUT_MAX_EDGE, AI_IMAGE_INPUT_MAX_EDGE), Image.Resampling.LANCZOS)
    output = BytesIO()
    image.save(output, format="JPEG", quality=AI_IMAGE_INPUT_QUALITY, optimize=True)
    return output.getvalue(), AI_IMAGE_INPUT_CONTENT_TYPE


def delete_media_file(asset: MediaAsset) -> None:
    delete_media_variants(asset.variants)
    if asset.file_path:
        _remove_object(asset.file_path)


def _read_validated_upload(upload: UploadFile, max_bytes: int) -> tuple[bytes, str, Image.Image]:
    declared_type = (upload.content_type or "").split(";")[0].strip().lower()
    if declared_type == "image/jpg":
        declared_type = "image/jpeg"
    if declared_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported image type")

    payload = upload.file.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"图片超过上传大小限制（{max_bytes} 字节），请压缩后重试",
        )

    detected_type = _detect_image_content_type(payload)
    if detected_type is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid image file")
    if detected_type != declared_type:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Image content does not match declared type")
    decoded_image = _decode_and_normalize_raster_image(payload)
    return payload, detected_type, decoded_image


def _variants_total_bytes(variants: dict[str, Any] | None) -> int:
    if not variants:
        return 0
    total = 0
    for value in variants.values():
        if isinstance(value, dict):
            byte_size = value.get("byte_size")
            if isinstance(byte_size, int) and byte_size > 0:
                total += byte_size
    return total


def _configured_family_quota_bytes() -> int:
    settings = get_settings()
    raw = getattr(settings, "media_family_quota_bytes", DEFAULT_MEDIA_FAMILY_QUOTA_BYTES)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MEDIA_FAMILY_QUOTA_BYTES
    return max(0, value)


def get_family_media_usage_bytes(
    db: Session,
    *,
    family_id: str,
    for_share: bool = False,
) -> int:
    statement = select(func.coalesce(func.sum(MediaAsset.size_bytes), 0)).where(
        MediaAsset.family_id == family_id,
        active_media_asset_condition(),
    )
    if for_share:
        statement = statement.with_for_update(read=True)
    used = db.scalar(statement)
    return int(used or 0)


def has_family_media_quota_available(
    db: Session,
    *,
    family_id: str,
    incoming_bytes: int = 1,
) -> bool:
    quota_bytes = _configured_family_quota_bytes()
    if quota_bytes <= 0 or incoming_bytes <= 0:
        return True
    used_bytes = get_family_media_usage_bytes(db, family_id=family_id)
    return used_bytes + incoming_bytes <= quota_bytes


def ensure_family_media_quota_available(
    db: Session,
    *,
    family_id: str,
    incoming_bytes: int = 1,
    lock_family: bool = False,
) -> None:
    quota_bytes = _configured_family_quota_bytes()
    if quota_bytes <= 0 or incoming_bytes <= 0:
        return
    if lock_family:
        # Serialize concurrent quota-enforced inserts per family and force an
        # InnoDB current read (LOCK IN SHARE MODE) so REPEATABLE READ sessions
        # with an earlier read view observe commits from prior uploaders.
        db.scalar(select(Family.id).where(Family.id == family_id).with_for_update())
        used_bytes = get_family_media_usage_bytes(db, family_id=family_id, for_share=True)
    else:
        used_bytes = get_family_media_usage_bytes(db, family_id=family_id)
    if used_bytes + incoming_bytes > quota_bytes:
        raise MediaQuotaExceededError()


def _enforce_family_media_quota(
    db: Session,
    *,
    family_id: str,
    incoming_bytes: int,
    lock_family: bool = False,
) -> None:
    ensure_family_media_quota_available(
        db,
        family_id=family_id,
        incoming_bytes=incoming_bytes,
        lock_family=lock_family,
    )


def save_upload(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    upload: UploadFile,
    source: MediaSource,
    alt: str,
) -> MediaAsset:
    settings = get_settings()
    payload, content_type, decoded_image = _read_validated_upload(upload, settings.media_max_upload_bytes)
    try:
        _enforce_family_media_quota(db, family_id=family_id, incoming_bytes=len(payload))
    except Exception:
        decoded_image.close()
        raise
    suffix = ALLOWED_CONTENT_TYPES[content_type]

    file_name = f"{_sanitize_basename(Path(upload.filename or 'media').stem)}_{uuid4().hex}{suffix}"
    object_key = _object_key(family_id=family_id, file_name=file_name)
    try:
        _put_media_object(object_key=object_key, payload=payload, content_type=content_type)
    except Exception:
        decoded_image.close()
        raise

    asset_id = create_id("photo")
    try:
        variants = build_media_variants(
            family_id=family_id,
            asset_id=asset_id,
            payload=payload,
            decoded_image=decoded_image,
        )
    finally:
        decoded_image.close()

    total_bytes = len(payload) + _variants_total_bytes(variants)
    asset = MediaAsset(
        id=asset_id,
        family_id=family_id,
        name=upload.filename or file_name,
        url=_public_url(object_key),
        file_path=object_key,
        source=source,
        alt=alt or (upload.filename or file_name),
        variants=variants or None,
        size_bytes=total_bytes,
        created_at=utcnow(),
        created_by=user_id,
    )
    try:
        _enforce_family_media_quota(
            db,
            family_id=family_id,
            incoming_bytes=total_bytes,
            lock_family=True,
        )
        db.add(asset)
        db.flush()
    except Exception:
        delete_media_file(asset)
        raise
    return asset


def save_svg_asset(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    title: str,
    svg_markup: str,
    source: MediaSource = MediaSource.AI,
    alt: str | None = None,
    generation_mode: ImageGenerationMode | None = None,
    reference_media_id: str | None = None,
    style_key: str | None = None,
    prompt_version: str | None = None,
) -> MediaAsset:
    svg_bytes = svg_markup.encode("utf-8")
    _enforce_family_media_quota(db, family_id=family_id, incoming_bytes=len(svg_bytes))
    file_name = f"{_sanitize_basename(title)}_{uuid4().hex}.svg"
    object_key = _object_key(family_id=family_id, file_name=file_name)
    _put_media_object(object_key=object_key, payload=svg_bytes, content_type="image/svg+xml")

    asset = MediaAsset(
        id=create_id("photo"),
        family_id=family_id,
        name=title,
        url=_public_url(object_key),
        file_path=object_key,
        source=source,
        alt=alt or title,
        generation_mode=generation_mode,
        reference_media_id=reference_media_id,
        style_key=style_key,
        prompt_version=prompt_version,
        size_bytes=len(svg_bytes),
        created_at=utcnow(),
        created_by=user_id,
    )
    try:
        _enforce_family_media_quota(
            db,
            family_id=family_id,
            incoming_bytes=len(svg_bytes),
            lock_family=True,
        )
        db.add(asset)
        db.flush()
    except Exception:
        delete_media_file(asset)
        raise
    return asset


def save_generated_asset(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    title: str,
    binary_payload: bytes,
    file_extension: str,
    source: MediaSource = MediaSource.AI,
    alt: str | None = None,
    generation_mode: ImageGenerationMode | None = None,
    reference_media_id: str | None = None,
    style_key: str | None = None,
    prompt_version: str | None = None,
) -> MediaAsset:
    normalized_extension = file_extension.lower()
    if not normalized_extension.startswith("."):
        normalized_extension = f".{normalized_extension}"
    if normalized_extension not in GENERATED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported generated image type")

    file_name = f"{_sanitize_basename(title)}_{uuid4().hex}{normalized_extension}"
    object_key = _object_key(family_id=family_id, file_name=file_name)
    content_type_by_extension = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
        ".svg": "image/svg+xml",
    }
    content_type = content_type_by_extension.get(normalized_extension, "application/octet-stream")
    decoded_image = (
        _decode_and_normalize_raster_image(
            binary_payload,
            corrupt_detail="Generated image file is invalid or exceeds pixel limits",
        )
        if content_type in ALLOWED_CONTENT_TYPES
        else None
    )
    try:
        _enforce_family_media_quota(db, family_id=family_id, incoming_bytes=len(binary_payload))
        _put_media_object(
            object_key=object_key,
            payload=binary_payload,
            content_type=content_type,
        )
    except Exception:
        if decoded_image is not None:
            decoded_image.close()
        raise

    asset_id = create_id("photo")
    try:
        variants = (
            build_media_variants(
                family_id=family_id,
                asset_id=asset_id,
                payload=binary_payload,
                decoded_image=decoded_image,
            )
            if decoded_image is not None
            else {}
        )
    finally:
        if decoded_image is not None:
            decoded_image.close()
    total_bytes = len(binary_payload) + _variants_total_bytes(variants)
    asset = MediaAsset(
        id=asset_id,
        family_id=family_id,
        name=title,
        url=_public_url(object_key),
        file_path=object_key,
        source=source,
        alt=alt or title,
        generation_mode=generation_mode,
        reference_media_id=reference_media_id,
        style_key=style_key,
        prompt_version=prompt_version,
        variants=variants or None,
        size_bytes=total_bytes,
        created_at=utcnow(),
        created_by=user_id,
    )
    try:
        _enforce_family_media_quota(
            db,
            family_id=family_id,
            incoming_bytes=total_bytes,
            lock_family=True,
        )
        db.add(asset)
        db.flush()
    except Exception:
        delete_media_file(asset)
        raise
    return asset


def get_media_asset(
    db: Session,
    *,
    family_id: str,
    media_id: str,
    for_update: bool = False,
) -> MediaAsset | None:
    statement = select(MediaAsset).where(
        MediaAsset.family_id == family_id,
        MediaAsset.id == media_id,
        active_media_asset_condition(),
    )
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return db.scalar(statement)


def build_ai_cover_svg(title: str) -> str:
    palette = ["#f28f60", "#e56b6f", "#f7b267", "#7a9e7e", "#4c82a4"]
    seed = sum(ord(char) for char in title)
    primary = palette[seed % len(palette)]
    secondary = palette[(seed + 2) % len(palette)]
    shift_x = (seed % 58) - 29
    shift_y = (seed % 44) - 22
    tilt = (seed % 18) - 9
    return f"""
    <svg width="1200" height="800" viewBox="0 0 1200 800" fill="none" xmlns="http://www.w3.org/2000/svg">
      <rect width="1200" height="800" rx="72" fill="#FFF6EE"/>
      <circle cx="{240 + shift_x}" cy="{180 + shift_y / 2}" r="180" fill="{secondary}" opacity="0.18"/>
      <circle cx="{980 - shift_x}" cy="{140 - shift_y / 3}" r="140" fill="{primary}" opacity="0.14"/>
      <circle cx="{920 - shift_x / 2}" cy="{620 + shift_y}" r="210" fill="{secondary}" opacity="0.14"/>
      <rect x="92" y="92" width="1016" height="616" rx="56" fill="url(#warm)"/>
      <ellipse cx="{520 + shift_x / 3}" cy="{442 + shift_y / 2}" rx="196" ry="214" fill="white" fill-opacity="0.22"/>
      <ellipse cx="{468 + shift_x}" cy="{432 + shift_y}" rx="128" ry="176" transform="rotate({tilt} {468 + shift_x} {432 + shift_y})" fill="white" fill-opacity="0.28"/>
      <ellipse cx="{626 - shift_x / 2}" cy="{418 - shift_y / 2}" rx="142" ry="184" transform="rotate({-tilt} {626 - shift_x / 2} {418 - shift_y / 2})" fill="{primary}" fill-opacity="0.18"/>
      <path d="M760 270C783.452 245.617 815.117 233.964 849.619 233.964C841.992 268.208 822.17 299.774 795.779 322.466C772.327 346.849 740.662 358.502 706.16 358.502C713.787 324.258 733.609 292.692 760 270Z" fill="white" fill-opacity="0.76"/>
      <path d="M700 308C719.62 287.604 746.12 277.852 774.989 277.852C768.607 306.505 752.01 332.919 729.92 351.912C710.3 372.308 683.8 382.06 654.931 382.06C661.313 353.407 677.91 326.993 700 308Z" fill="{secondary}" fill-opacity="0.34"/>
      <ellipse cx="588" cy="432" rx="72" ry="98" fill="white" fill-opacity="0.22"/>
      <defs>
        <linearGradient id="warm" x1="92" y1="92" x2="1108" y2="708" gradientUnits="userSpaceOnUse">
          <stop stop-color="{primary}"/>
          <stop offset="1" stop-color="{secondary}"/>
        </linearGradient>
      </defs>
    </svg>
    """.strip()


def _validated_binding_assets(db: Session, *, family_id: str, media_ids: Iterable[str]) -> list[MediaAsset]:
    ids = list(dict.fromkeys(media_ids))
    if not ids:
        return []
    assets = list(
        db.scalars(
            select(MediaAsset)
            .where(
                MediaAsset.family_id == family_id,
                MediaAsset.id.in_(ids),
                active_media_asset_condition(),
            )
            .order_by(MediaAsset.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if len(assets) != len(ids):
        # Missing and cross-family IDs have the same response. Validate the
        # entire selection before changing any existing binding.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="所选图片不存在或不可用，请重新选择")
    by_id = {asset.id: asset for asset in assets}
    return [by_id[media_id] for media_id in ids]


def _atomic_bind_active_media_assets(
    db: Session,
    *,
    family_id: str,
    assets: list[MediaAsset],
    entity_type: str,
    entity_id: str,
) -> None:
    ids = [asset.id for asset in assets]
    if not ids:
        return
    # Guard against concurrent GC tombstoning even on dialects without row locks
    # (e.g., SQLite tests): a row transitioned to __gc_deleting__ can never be
    # silently overwritten back to a live entity binding.
    result = db.execute(
        update(MediaAsset)
        .where(
            MediaAsset.family_id == family_id,
            MediaAsset.id.in_(ids),
            active_media_asset_condition(),
        )
        .values(
            entity_type=entity_type,
            entity_id=entity_id,
            detached_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != len(ids):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="所选图片不存在或不可用，请重新选择",
        )
    for asset in assets:
        set_committed_value(asset, "entity_type", entity_type)
        set_committed_value(asset, "entity_id", entity_id)
        set_committed_value(asset, "detached_at", None)


def validate_media_assets_for_binding(
    db: Session,
    *,
    family_id: str,
    media_ids: Iterable[str],
) -> list[MediaAsset]:
    return _validated_binding_assets(db, family_id=family_id, media_ids=media_ids)


def bind_media_assets(
    db: Session,
    *,
    family_id: str,
    media_ids: Iterable[str],
    entity_type: str,
    entity_id: str,
) -> list[MediaAsset]:
    assets = _validated_binding_assets(db, family_id=family_id, media_ids=media_ids)
    _atomic_bind_active_media_assets(
        db,
        family_id=family_id,
        assets=assets,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    return assets


def replace_media_assets(
    db: Session,
    *,
    family_id: str,
    media_ids: Iterable[str],
    entity_type: str,
    entity_id: str,
) -> list[MediaAsset]:
    assets = _validated_binding_assets(db, family_id=family_id, media_ids=media_ids)
    keep_ids = {asset.id for asset in assets}
    current_assets = list(
        db.scalars(
            select(MediaAsset).where(
                MediaAsset.family_id == family_id,
                MediaAsset.entity_type == entity_type,
                MediaAsset.entity_id == entity_id,
            )
        )
    )
    # Bind incoming active assets first so a concurrent GC tombstone rejects
    # with 404 before detaching existing entity media.
    _atomic_bind_active_media_assets(
        db,
        family_id=family_id,
        assets=assets,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    detached_at = utcnow()
    for asset in current_assets:
        if asset.id in keep_ids:
            continue
        asset.entity_type = None
        asset.entity_id = None
        asset.detached_at = detached_at
    # An empty selection still detaches existing media, but leaves flushing to
    # the caller so unrelated entity edits do not advance their version early.
    if assets:
        db.flush()
    return assets
