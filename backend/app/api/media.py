from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.deps import get_current_auth
from app.core.enums import ImageGenerationMode, MediaSource
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.schemas.media import AiRenderResponse, CreateAiRenderRequest, MediaAssetOut, UploadMediaResponse
from app.ai.images.generation import ImageGenerationRequest
from app.ai.images.jobs import (
    attach_image_generation_job_to_entity,
    enqueue_image_generation,
    get_image_generation_job,
    image_job_can_retry,
    list_active_image_generation_jobs,
    retry_failed_image_generation_job,
    safe_image_job_error,
)
from app.services.media import (
    delete_media_file,
    ensure_family_media_quota_available,
    get_media_asset,
    open_media_object_stream,
    read_media_object,
    resolve_media_asset_object_key,
    save_upload,
)
from app.services.access_tickets import (
    AccessTicketInvalid,
    MediaVariantName,
    decode_media_access_ticket,
)
from app.services.ai_image_enqueue import ArchivedImageTargetError
from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.serializers import serialize_media
from app.models.domain import AIImageGenerationJob, Family, Food, FoodScene, Ingredient, MealLog, Membership, Recipe, User

router = APIRouter(tags=["media"])

MEAL_TYPE_LABELS = {
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "snack": "加餐",
}


@router.post("/api/media/upload", response_model=UploadMediaResponse, status_code=status.HTTP_201_CREATED)
def upload_media(
    file: UploadFile = File(...),
    source: MediaSource = Form(MediaSource.UPLOAD),
    alt: str = Form(""),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    asset = save_upload(
        db,
        family_id=membership.family_id,
        user_id=user.id,
        upload=file,
        source=source,
        alt=alt,
    )
    commit_session(db, on_error=lambda: delete_media_file(asset))
    return serialize_media(asset)


def _build_image_generation_request(
    *,
    payload: CreateAiRenderRequest,
    family_id: str,
    db: Session,
) -> tuple[ImageGenerationRequest, dict | None]:
    reference_asset = None
    reference_bytes = None
    reference_filename = None
    if payload.mode == ImageGenerationMode.REFERENCE:
        if not payload.reference_media_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing reference media")
        reference_asset = get_media_asset(db, family_id=family_id, media_id=payload.reference_media_id)
        if reference_asset is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reference media not found")
        if reference_asset.source != MediaSource.UPLOAD:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Reference media must be an uploaded image")
        reference_bytes = read_media_object(reference_asset)
        reference_filename = reference_asset.name

    request = ImageGenerationRequest(
        entity_type=payload.entity_type,
        mode=payload.mode,
        title=payload.title,
        category=payload.category,
        notes=payload.notes,
        tags=payload.tags,
        scene=payload.scene,
        meal_type=payload.meal_type,
        food_names=payload.food_names,
        ingredient_names=payload.ingredient_names,
        size=payload.size,
        reference_image_bytes=reference_bytes,
        reference_filename=reference_filename,
    )
    return request, serialize_media(reference_asset) if reference_asset else None


def _resolve_job_target_name(job: AIImageGenerationJob, *, db: Session, family_id: str) -> str | None:
    request_payload = job.request_payload or {}
    fallback = str(request_payload.get("title") or "").strip() or None
    if not job.target_entity_type or not job.target_entity_id:
        return fallback

    entity_type = job.target_entity_type
    entity_id = job.target_entity_id
    if entity_type == "food":
        return db.scalar(select(Food.name).where(Food.family_id == family_id, Food.id == entity_id)) or fallback
    if entity_type == "ingredient":
        return db.scalar(select(Ingredient.name).where(Ingredient.family_id == family_id, Ingredient.id == entity_id)) or fallback
    if entity_type == "recipe":
        return db.scalar(select(Recipe.title).where(Recipe.family_id == family_id, Recipe.id == entity_id)) or fallback
    if entity_type == "food_scene":
        return db.scalar(select(FoodScene.name).where(FoodScene.family_id == family_id, FoodScene.id == entity_id)) or fallback
    if entity_type == "family":
        return db.scalar(select(Family.name).where(Family.id == family_id, Family.id == entity_id)) or fallback
    if entity_type == "user":
        return db.scalar(
            select(User.display_name)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.family_id == family_id, User.id == entity_id)
        ) or fallback
    if entity_type == "meal_log":
        meal_log = db.scalar(select(MealLog).where(MealLog.family_id == family_id, MealLog.id == entity_id))
        if meal_log:
            meal_type = getattr(meal_log.meal_type, "value", str(meal_log.meal_type))
            return f"{meal_log.date.isoformat()} {MEAL_TYPE_LABELS.get(meal_type, '餐食')}记录"
    return fallback


def _render_job_response(job: AIImageGenerationJob, *, db: Session, family_id: str) -> dict:
    reference_asset = get_media_asset(db, family_id=family_id, media_id=job.reference_media_id) if job.reference_media_id else None
    generated_asset_model = get_media_asset(db, family_id=family_id, media_id=job.generated_media_id) if job.generated_media_id else None
    request_payload = job.request_payload or {}
    return {
        "job_id": job.id,
        "status": job.status,
        "error": safe_image_job_error(job),
        "error_code": job.error_code,
        "can_retry": image_job_can_retry(job),
        "generated_asset": serialize_media(generated_asset_model) if generated_asset_model else None,
        "reference_asset": serialize_media(reference_asset) if reference_asset else None,
        "style_key": generated_asset_model.style_key if generated_asset_model else None,
        "prompt_version": generated_asset_model.prompt_version if generated_asset_model else None,
        "generation_mode": str(request_payload.get("mode") or ImageGenerationMode.TEXT.value),
        "target_entity_type": job.target_entity_type,
        "target_entity_id": job.target_entity_id,
        "target_entity_name": _resolve_job_target_name(job, db=db, family_id=family_id),
        "bind_status": job.bind_status,
        "created_at": job.created_at,
        "completed_at": job.completed_at,
    }


@router.post("/api/media/ai-render", response_model=AiRenderResponse, status_code=status.HTTP_202_ACCEPTED)
def render_ai_image(
    payload: CreateAiRenderRequest,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    user, membership = auth
    if (payload.target_entity_type and not payload.target_entity_id) or (payload.target_entity_id and not payload.target_entity_type):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Image render target is incomplete")
    ensure_family_media_quota_available(db, family_id=membership.family_id)
    request, _reference_asset = _build_image_generation_request(payload=payload, family_id=membership.family_id, db=db)
    try:
        job = enqueue_image_generation(
            db,
            family_id=membership.family_id,
            user_id=user.id,
            request=request,
            reference_media_id=payload.reference_media_id,
            target_entity_type=payload.target_entity_type,
            target_entity_id=payload.target_entity_id,
            replace_anchor_media_id=payload.replace_anchor_media_id,
        )
    except ArchivedImageTargetError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    except FamilyModelSettingsError as exc:
        # Image rendering is available to members, but configuration is owned
        # by the household. Keep the stable reason code so the client can show
        # a non-diagnostic unavailable state without exposing a provider.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": exc.code},
        ) from exc
    if payload.target_entity_type and payload.target_entity_id:
        try:
            attach_image_generation_job_to_entity(
                db,
                family_id=membership.family_id,
                job_id=job.id,
                entity_type=payload.target_entity_type,
                entity_id=payload.target_entity_id,
                replace_anchor_media_id=payload.replace_anchor_media_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    commit_session(db)
    return _render_job_response(job, db=db, family_id=membership.family_id)


@router.get("/api/media/ai-render/active", response_model=list[AiRenderResponse])
def list_active_ai_image_render_jobs(
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    _, membership = auth
    return [_render_job_response(job, db=db, family_id=membership.family_id) for job in list_active_image_generation_jobs(db, family_id=membership.family_id)]


@router.get("/api/media/ai-render/{job_id}", response_model=AiRenderResponse)
def get_ai_image_render_job(
    job_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    job = get_image_generation_job(db, family_id=membership.family_id, job_id=job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI image render job not found")
    return _render_job_response(job, db=db, family_id=membership.family_id)


@router.post("/api/media/ai-render/{job_id}/retry", response_model=AiRenderResponse, status_code=status.HTTP_202_ACCEPTED)
def retry_ai_image_render_job(
    job_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    try:
        job = retry_failed_image_generation_job(db, family_id=membership.family_id, job_id=job_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI image render job not found")
    commit_session(db)
    return _render_job_response(job, db=db, family_id=membership.family_id)


@router.get("/api/media/{media_id}/access", response_model=MediaAssetOut)
def get_media_access(
    media_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    asset = get_media_asset(
        db,
        family_id=membership.family_id,
        media_id=media_id,
    )
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Media asset not found",
        )
    return serialize_media(asset)


def _release_db_session_before_stream(db: Session) -> None:
    bind = db.get_bind() if hasattr(db, "get_bind") else None
    pool = getattr(bind, "pool", None)
    if isinstance(pool, StaticPool):
        return
    if hasattr(db, "close"):
        db.close()


def _build_media_etag(*, media_id: str, variant: MediaVariantName, object_key: str) -> str:
    digest = hashlib.sha256(f"{media_id}:{variant}:{object_key}".encode("utf-8")).hexdigest()[:32]
    return f'"{digest}"'


def _if_none_match_matches(header_value: str | None, etag: str) -> bool:
    if not header_value:
        return False
    for raw_candidate in header_value.split(","):
        candidate = raw_candidate.strip()
        if not candidate:
            continue
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == etag:
            return True
    return False


def _media_cache_control(expires_at) -> str:
    remaining_seconds = max(0, int((expires_at - utcnow()).total_seconds()))
    if remaining_seconds <= 0:
        return "private, no-store"
    return f"private, max-age={remaining_seconds}, immutable"


class _ClosableStreamingResponse(StreamingResponse):
    """Ensure the underlying media stream is closed even if the ASGI client
    disconnects before the first chunk is iterated or raises ClientDisconnect.
    """

    def __init__(
        self,
        content,
        *,
        close_callback,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        media_type: str | None = None,
    ) -> None:
        super().__init__(
            content,
            status_code=status_code,
            headers=headers,
            media_type=media_type,
        )
        self._close_callback = close_callback

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._close_callback()


@router.get("/api/media/{media_id}/content")
def get_media_content(
    media_id: str,
    variant: MediaVariantName = Query(default="original"),
    ticket: str | None = Query(default=None),
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    db: Session = Depends(get_db),
) -> Response:
    try:
        claims = decode_media_access_ticket(ticket or "")
    except AccessTicketInvalid as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Media access ticket is invalid or expired",
        ) from exc
    if claims.media_id != media_id or claims.variant != variant:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Media access ticket scope is invalid",
        )
    asset = get_media_asset(
        db,
        family_id=claims.family_id,
        media_id=claims.media_id,
    )
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Media asset not found",
        )
    object_key = resolve_media_asset_object_key(asset, variant)
    etag = _build_media_etag(media_id=asset.id, variant=variant, object_key=object_key)
    cache_headers = {
        "Cache-Control": _media_cache_control(claims.expires_at),
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    _release_db_session_before_stream(db)
    if _if_none_match_matches(if_none_match, etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers=cache_headers,
        )
    stream = open_media_object_stream(object_key)
    headers = dict(cache_headers)
    if stream.content_length is not None:
        headers["Content-Length"] = str(stream.content_length)
    return _ClosableStreamingResponse(
        stream.chunks,
        close_callback=stream.close,
        media_type=stream.content_type,
        headers=headers,
    )
