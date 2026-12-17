from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import timedelta
import logging
from threading import Event, Thread
from typing import Literal

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.ai.images.generation import (
    ImageGenerationClient,
    ImageGenerationProviderOutcomeUncertain,
    ImageGenerationProviderRejected,
    ImageProviderDependencies,
    ImageGenerationRequest,
    ImageGenerationResult,
    normalize_image_generation_request,
)
from app.core.config import get_settings
from app.core.enums import (
    ImageGenerationMode,
    MealType,
    MediaEntityType,
    MediaSource,
    MembershipStatus,
    ModelUsageAttributionKind,
    ModelUsageMeter,
    ModelUsageOperationSource,
    ModelUsageQuantitySource,
)
from app.core.utils import create_id, utcnow
from app.db.session import SessionLocal
from app.db.transactions import commit_session
from app.models.domain import (
    AIImageGenerationJob,
    Family,
    Food,
    FoodScene,
    Ingredient,
    MealLog,
    MediaAsset,
    Membership,
    Recipe,
    User,
)
from app.services.ai_contracts.image_requests import request_to_payload as _request_to_payload
from app.services.ai_image_enqueue import enqueue_image_generation as _enqueue_image_generation
from app.services.inventory_operation_locking import probe_committed_mysql_ids
from app.services.meal_log_versions import (
    MealLogConflictError,
    bump_meal_log_collection,
    lock_meal_log_write_targets,
)
from app.services.recipe_versions import bump_recipe_collection
from app.services.media import (
    MediaQuotaExceededError,
    active_media_asset_condition,
    delete_media_file,
    ensure_family_media_quota_available,
    get_media_asset,
    read_media_object,
    save_generated_asset,
    save_svg_asset,
)
from app.services.family_model_settings.errors import FamilyModelSettingsError
from app.services.family_model_settings.resolver import FamilyModelConfigurationResolver
from app.services.family_model_settings.transport import ProviderTransport
from app.services.family_model_settings.types import ResolvedCapabilityBinding
from app.services.model_usage.errors import ModelUsageError
from app.services.model_usage.simple_recorder import (
    build_simple_usage_record_for_binding,
    record_simple_usage,
    simple_meter,
)
from app.services.model_usage.types import UsageAttribution

ImageJobStatus = Literal["queued", "running", "succeeded", "failed"]
ImageJobBindStatus = Literal["pending", "bound", "skipped", "unbound"]
ImageProviderExecutionStatus = Literal[
    "not_started",
    "dispatching",
    "confirmed_not_executed",
    "uncertain",
    "confirmed",
]
IMAGE_BIND_STRATEGY_APPEND = "append"

MAX_ATTEMPTS = 3
JOB_LOCK_STALE_AFTER = timedelta(minutes=10)
ACTIVE_COMPLETED_WINDOW = timedelta(minutes=10)
WORKER_SCAN_INTERVAL_SECONDS = 2.0
MAX_ATTEMPTS_EXHAUSTED_ERROR = "服务重启或后台任务中断，图片生成已达到最大重试次数，请重新发起图片生成。"

logger = logging.getLogger(__name__)


_IMAGE_JOB_ERROR_MESSAGES: dict[str, str] = {
    "image_provider_request_rejected": "图片生成请求暂时无法处理，请检查图片设置后再试。",
    "image_reference_invalid": "参考图片暂时无法使用，请重新选择一张图片后再试。",
    "image_provider_outcome_uncertain": "图片生成服务的执行结果暂时无法确认；为避免重复生成，本次不会自动重试。",
    "image_usage_settlement_failed": "图片生成已发送，但用量记录未能确认；为避免重复生成，本次不会自动重试。",
    "image_post_provider_persistence_failed": "图片已生成，但保存生成图时失败；为避免重复生成，本次不能直接重试。",
    "image_storage_quota_exceeded": "家庭媒体存储空间已达到上限，请清理不需要的图片后再重试。",
    "image_post_provider_storage_quota_exceeded": "图片已生成，但家庭媒体存储空间已达到上限，无法保存；为避免重复生成，请清理空间后重新发起生成。",
    "image_bind_failed": "图片已生成，但暂时无法绑定到目标资料；可以重试绑定。",
    "image_request_unavailable": "图片生成所需的资料暂时不可用，请检查后重新发起生成。",
    "family_model_settings_not_configured": "该图片生成能力尚未由家庭主理人配置。",
    "family_model_capability_disabled": "该图片生成能力当前未启用，请联系家庭主理人检查设置。",
    "family_model_provider_disabled": "家庭图片生成服务当前不可用，请联系家庭主理人检查设置。",
    "family_model_configuration_not_found": "该图片任务使用的家庭服务配置已不可用，请重新发起生成。",
    "family_model_secret_unavailable": "家庭图片生成服务凭据暂不可用，请联系家庭主理人检查设置。",
    "model_usage_budget_exceeded": "当前家庭的模型使用预算已达到上限，暂不能生成图片。",
    "model_usage_capability_limit_exceeded": "当前图片生成额度已达到上限，暂不能生成图片。",
    "model_usage_image_variant_not_configured": "图片生成的计量配置暂不可用，请稍后再试。",
    "model_usage_adapter_required": "图片生成的计量服务暂不可用，请稍后再试。",
    "model_usage_contract_error": "图片生成的计量服务暂不可用，请稍后再试。",
}


def _image_job_error_message(error_code: str | None) -> str:
    if error_code and error_code.startswith("model_usage_"):
        return _IMAGE_JOB_ERROR_MESSAGES.get(error_code, "图片生成的计量服务暂不可用，请稍后再试。")
    return _IMAGE_JOB_ERROR_MESSAGES.get(error_code or "", "AI 图片生成未完成，请稍后查看任务状态。")


def safe_image_job_error(job: AIImageGenerationJob) -> str | None:
    """Return only stable, user-safe failure text to API consumers."""

    if job.error_code:
        return _image_job_error_message(job.error_code)
    if job.status == "failed":
        return "AI 图片生成未完成，请稍后查看任务状态。"
    return job.error


def image_job_can_retry(job: AIImageGenerationJob) -> bool:
    if job.status != "failed":
        return False
    if job.error_code and job.error_code.startswith("model_usage_"):
        return False
    if job.generated_media_id and job.error_code == "image_bind_failed":
        return True
    return job.provider_execution_status == "confirmed_not_executed"


def retry_mode_for_image_job(job: AIImageGenerationJob) -> Literal["bind_only", "new_provider_attempt"]:
    if job.generated_media_id and job.error_code == "image_bind_failed":
        return "bind_only"
    if (
        job.provider_execution_status == "confirmed_not_executed"
        and not (job.error_code or "").startswith("model_usage_")
    ):
        return "new_provider_attempt"
    raise ValueError("Image job cannot safely re-run the provider")


def _request_from_payload(
    db: Session,
    *,
    family_id: str,
    payload: dict,
    reference_media_id: str | None,
) -> ImageGenerationRequest:
    mode = ImageGenerationMode(str(payload.get("mode") or ImageGenerationMode.TEXT.value))
    reference_image_bytes = None
    reference_filename = None
    if mode == ImageGenerationMode.REFERENCE:
        if not reference_media_id:
            raise ValueError("Missing reference media")
        reference_asset = get_media_asset(db, family_id=family_id, media_id=reference_media_id)
        if reference_asset is None:
            raise ValueError("Reference media not found")
        if reference_asset.source != MediaSource.UPLOAD:
            raise ValueError("Reference media must be an uploaded image")
        reference_image_bytes = read_media_object(reference_asset)
        reference_filename = reference_asset.name

    meal_type = payload.get("meal_type")
    return ImageGenerationRequest(
        entity_type=MediaEntityType(str(payload.get("entity_type") or MediaEntityType.FOOD.value)),
        mode=mode,
        title=str(payload.get("title") or ""),
        category=str(payload.get("category") or ""),
        notes=str(payload.get("notes") or ""),
        tags=[str(item) for item in payload.get("tags") or []],
        scene=str(payload.get("scene") or ""),
        meal_type=MealType(str(meal_type)) if meal_type else None,
        food_names=[str(item) for item in payload.get("food_names") or []],
        ingredient_names=[str(item) for item in payload.get("ingredient_names") or []],
        size=str(payload.get("size") or ""),
        reference_image_bytes=reference_image_bytes,
        reference_filename=reference_filename,
    )


def enqueue_image_generation(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    request: ImageGenerationRequest,
    reference_media_id: str | None = None,
    target_entity_type: str | None = None,
    target_entity_id: str | None = None,
    replace_anchor_media_id: str | None = None,
    resolver: FamilyModelConfigurationResolver | None = None,
) -> AIImageGenerationJob:
    return _enqueue_image_generation(
        db,
        family_id=family_id,
        user_id=user_id,
        request=request,
        reference_media_id=reference_media_id,
        target_entity_type=target_entity_type,
        target_entity_id=target_entity_id,
        replace_anchor_media_id=replace_anchor_media_id,
        resolver=resolver or FamilyModelConfigurationResolver(db),
    )


def image_binding_for_job(
    db: Session,
    *,
    job: AIImageGenerationJob,
    resolver: FamilyModelConfigurationResolver | None = None,
) -> ResolvedCapabilityBinding:
    """Resolve the immutable image binding persisted with a queued job."""

    if not job.config_revision_id:
        # Historical jobs predate family-managed configuration.  They must not
        # silently acquire today's global/default image provider.
        raise FamilyModelSettingsError("family_model_configuration_not_found")
    try:
        mode = ImageGenerationMode(str((job.request_payload or {}).get("mode") or ""))
    except ValueError as exc:
        raise FamilyModelSettingsError("family_model_capability_disabled") from exc
    return (resolver or FamilyModelConfigurationResolver(db)).resolve_revision(
        job.family_id,
        job.config_revision_id,
        "image_generation",
        mode.value,
    )


def get_image_generation_job(
    db: Session,
    *,
    family_id: str,
    job_id: str,
    for_update: bool = False,
) -> AIImageGenerationJob | None:
    statement = select(AIImageGenerationJob).where(
        AIImageGenerationJob.family_id == family_id,
        AIImageGenerationJob.id == job_id,
    )
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return db.scalar(statement)


def retry_failed_image_generation_job(db: Session, *, family_id: str, job_id: str) -> AIImageGenerationJob | None:
    job = db.scalar(
        select(AIImageGenerationJob)
        .where(
            AIImageGenerationJob.family_id == family_id,
            AIImageGenerationJob.id == job_id,
        )
        .with_for_update()
    )
    if job is None:
        return None
    if job.status != "failed":
        raise ValueError("Only failed AI image render jobs can be retried")

    mode = retry_mode_for_image_job(job)
    if mode == "new_provider_attempt":
        ensure_family_media_quota_available(db, family_id=family_id)

    now = utcnow()
    job.status = "queued"
    job.error = None
    job.error_code = None
    job.locked_at = None
    job.completed_at = None
    if mode == "bind_only":
        # The generated asset and confirmed usage event are the recovery
        # boundary.  Retrying this job must not allocate another image.
        job.bind_status = "pending" if job.target_entity_type and job.target_entity_id else "unbound"
    else:
        # Preserve the monotonic provider-attempt counter.  The next worker
        # execution derives a fresh attempt key from it.
        job.usage_reservation_id = None
        job.usage_event_id = None
        job.provider_execution_status = "not_started"
        job.provider_completed_at = None
    job.updated_at = now
    db.flush()
    return job


def list_active_image_generation_jobs(db: Session, *, family_id: str) -> list[AIImageGenerationJob]:
    cutoff = utcnow() - ACTIVE_COMPLETED_WINDOW
    statement = (
        select(AIImageGenerationJob)
        .where(
            AIImageGenerationJob.family_id == family_id,
            or_(
                AIImageGenerationJob.status.in_(("queued", "running")),
                AIImageGenerationJob.completed_at >= cutoff,
            ),
        )
        .order_by(AIImageGenerationJob.created_at.desc(), AIImageGenerationJob.id)
        .limit(100)
    )
    return list(db.scalars(statement))


def recover_interrupted_image_generation_jobs(
    db: Session,
    *,
    limit: int = 100,
) -> int:
    now = utcnow()
    stale_lock_cutoff = now - JOB_LOCK_STALE_AFTER
    running_filter = and_(
        AIImageGenerationJob.status == "running",
        or_(
            AIImageGenerationJob.locked_at.is_(None),
            AIImageGenerationJob.locked_at < stale_lock_cutoff,
        ),
    )
    statement = (
        select(AIImageGenerationJob)
        .where(running_filter)
        .order_by(AIImageGenerationJob.created_at, AIImageGenerationJob.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    jobs = list(db.scalars(statement))
    for job in jobs:
        # A running job may have crossed the provider boundary even when the
        # process died before it could store the response.  Never turn that
        # ambiguous state into a second image generation request.
        if job.provider_execution_status == "confirmed" and job.generated_media_id:
            job.status = "queued"
            job.error = None
            job.error_code = None
            job.bind_status = "pending" if job.target_entity_type and job.target_entity_id else "unbound"
            job.completed_at = None
        elif job.provider_execution_status == "confirmed_not_executed":
            job.status = "queued"
            job.error = None
            job.error_code = None
            job.completed_at = None
        elif job.provider_execution_status == "confirmed":
            job.status = "failed"
            job.error_code = "image_post_provider_persistence_failed"
            job.error = _image_job_error_message(job.error_code)
            job.completed_at = now
        else:
            job.status = "failed"
            job.error_code = "image_provider_outcome_uncertain"
            job.error = _image_job_error_message(job.error_code)
            job.provider_execution_status = "uncertain"
            job.completed_at = now
        job.locked_at = None
        job.updated_at = now
    if jobs:
        db.commit()
    return len(jobs)


def _target_exists(db: Session, *, family_id: str, entity_type: str, entity_id: str) -> bool:
    if entity_type == "family":
        return db.scalar(select(Family.id).where(Family.id == family_id, Family.id == entity_id)) is not None
    if entity_type == "user":
        return (
            db.scalar(
                select(User.id)
                .join(Membership, Membership.user_id == User.id)
                .where(
                    User.id == entity_id,
                    Membership.family_id == family_id,
                    Membership.status == MembershipStatus.ACTIVE,
                )
            )
            is not None
        )
    model_by_type = {
        "food": Food,
        "ingredient": Ingredient,
        "recipe": Recipe,
        "food_scene": FoodScene,
        "meal_log": MealLog,
    }
    model = model_by_type.get(entity_type)
    if model is None:
        return False
    return db.scalar(select(model.id).where(model.family_id == family_id, model.id == entity_id)) is not None


def _is_matching_locked_target(
    locked_target: MealLog | Recipe | Food | Ingredient | None,
    *,
    family_id: str,
    entity_type: str,
    entity_id: str,
) -> bool:
    return (
        (
            entity_type == "meal_log"
            and isinstance(locked_target, MealLog)
            and locked_target.family_id == family_id
            and locked_target.id == entity_id
        )
        or (
            entity_type == "recipe"
            and isinstance(locked_target, Recipe)
            and locked_target.family_id == family_id
            and locked_target.id == entity_id
        )
        or (
            entity_type == "food"
            and isinstance(locked_target, Food)
            and locked_target.family_id == family_id
            and locked_target.id == entity_id
        )
        or (
            entity_type == "ingredient"
            and isinstance(locked_target, Ingredient)
            and locked_target.family_id == family_id
            and locked_target.id == entity_id
        )
    )


def attach_image_generation_job_to_entity(
    db: Session,
    *,
    family_id: str,
    job_id: str | None,
    entity_type: str,
    entity_id: str,
    replace_anchor_media_id: str | None = None,
    bump_parent: bool = True,
    locked_target: MealLog | Recipe | Food | Ingredient | None = None,
) -> AIImageGenerationJob | None:
    if not job_id:
        return None
    # Lock AIImageGenerationJob first (AIImageGenerationJob -> MealLog/Recipe -> Food -> MediaAsset)
    # with populate_existing=True so MySQL REPEATABLE READ sees latest status/generated_media_id.
    job = get_image_generation_job(db, family_id=family_id, job_id=job_id, for_update=True)
    if job is None:
        raise ValueError("AI image render job not found")
    if job.target_entity_type and job.target_entity_type != entity_type:
        raise ValueError("AI image render job target does not match")
    if job.target_entity_id and job.target_entity_id != entity_id:
        raise ValueError("AI image render job target does not match")
    has_locked_target = _is_matching_locked_target(
        locked_target,
        family_id=family_id,
        entity_type=entity_type,
        entity_id=entity_id,
    )
    if not has_locked_target and not _target_exists(
        db, family_id=family_id, entity_type=entity_type, entity_id=entity_id
    ):
        raise ValueError("AI image render target not found")

    job.target_entity_type = entity_type
    job.target_entity_id = entity_id
    if replace_anchor_media_id is not None:
        job.replace_anchor_media_id = replace_anchor_media_id
    if job.bind_status in {None, "unbound"}:
        job.bind_status = "pending"
    job.updated_at = utcnow()
    if job.status == "succeeded" and job.generated_media_id:
        _bind_generated_asset_to_target(
            db,
            job,
            bump_parent=bump_parent,
            locked_target=locked_target,
        )
    db.flush()
    return job


def _save_render_result(db: Session, *, job: AIImageGenerationJob, request: ImageGenerationRequest, result: ImageGenerationResult) -> MediaAsset:
    generated_title = request.title or "culina-ai-image"
    generated_alt = f"{request.title or '家庭厨房图片'} 的 AI 主图"
    if result.svg_markup is not None:
        return save_svg_asset(
            db,
            family_id=job.family_id,
            user_id=job.user_id,
            title=generated_title,
            alt=generated_alt,
            svg_markup=result.svg_markup,
            source=MediaSource.AI,
            generation_mode=request.mode,
            reference_media_id=job.reference_media_id,
            style_key=result.style_key,
            prompt_version=result.prompt_version,
        )
    if result.binary_content is None:
        raise ValueError("AI 主图生成失败")
    return save_generated_asset(
        db,
        family_id=job.family_id,
        user_id=job.user_id,
        title=generated_title,
        alt=generated_alt,
        binary_payload=result.binary_content,
        file_extension=result.file_extension,
        source=MediaSource.AI,
        generation_mode=request.mode,
        reference_media_id=job.reference_media_id,
        style_key=result.style_key,
        prompt_version=result.prompt_version,
    )


def _list_target_assets(
    db: Session,
    *,
    family_id: str,
    entity_type: str,
    entity_id: str,
    for_update: bool = False,
) -> list[MediaAsset]:
    if for_update:
        id_stmt = select(MediaAsset.id).where(
            MediaAsset.family_id == family_id,
            MediaAsset.entity_type == entity_type,
            MediaAsset.entity_id == entity_id,
        )
        probed, probed_ids = probe_committed_mysql_ids(db, id_stmt)
        if probed:
            candidate_ids = sorted(
                {
                    *(str(asset_id) for asset_id in db.scalars(id_stmt) if asset_id),
                    *probed_ids,
                }
            )
            if not candidate_ids:
                return []
            locked_assets = list(
                db.scalars(
                    select(MediaAsset)
                    .where(
                        MediaAsset.family_id == family_id,
                        MediaAsset.id.in_(candidate_ids),
                    )
                    .order_by(MediaAsset.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            return [
                asset
                for asset in locked_assets
                if asset.entity_type == entity_type and asset.entity_id == entity_id
            ]
    statement = (
        select(MediaAsset)
        .where(
            MediaAsset.family_id == family_id,
            MediaAsset.entity_type == entity_type,
            MediaAsset.entity_id == entity_id,
        )
        .order_by(MediaAsset.id.asc())
    )
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(statement))


def _is_already_bound_idempotently(
    *,
    job: AIImageGenerationJob,
    current_assets: list[MediaAsset],
    append_to_existing: bool,
) -> bool:
    if job.bind_status != "bound" or not job.generated_media_id:
        return False
    if not any(asset.id == job.generated_media_id for asset in current_assets):
        return False
    if append_to_existing:
        return True
    return all(asset.id == job.generated_media_id for asset in current_assets)


def _lock_linked_food_for_recipe(
    db: Session,
    *,
    family_id: str,
    recipe_id: str,
) -> Food | None:
    linked_food_stmt = select(Food.id).where(
        Food.family_id == family_id,
        Food.recipe_id == recipe_id,
    )
    probed, probed_food_ids = probe_committed_mysql_ids(db, linked_food_stmt)
    if probed:
        candidate_food_ids = sorted(
            {
                *(str(food_id) for food_id in db.scalars(linked_food_stmt) if food_id),
                *probed_food_ids,
            }
        )
        locked_foods = (
            list(
                db.scalars(
                    select(Food)
                    .where(Food.family_id == family_id, Food.id.in_(candidate_food_ids))
                    .order_by(Food.id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if candidate_food_ids
            else []
        )
    else:
        locked_foods = list(
            db.scalars(
                select(Food)
                .where(Food.family_id == family_id, Food.recipe_id == recipe_id)
                .order_by(Food.id.asc())
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    return next((food for food in locked_foods if food.recipe_id == recipe_id), None)


def _load_recipe_step_media_ids(db: Session, *, recipe_id: str) -> set[str]:
    from app.models.domain import RecipeStep

    step_id_stmt = select(RecipeStep.id).where(RecipeStep.recipe_id == recipe_id)
    probed, probed_step_ids = probe_committed_mysql_ids(db, step_id_stmt)
    if probed:
        candidate_step_ids = sorted(
            {
                *(str(step_id) for step_id in db.scalars(step_id_stmt) if step_id),
                *probed_step_ids,
            }
        )
        step_rows = (
            list(
                db.scalars(
                    select(RecipeStep)
                    .where(RecipeStep.id.in_(candidate_step_ids))
                    .order_by(RecipeStep.id.asc())
                    .with_for_update(read=True)
                    .execution_options(populate_existing=True)
                )
            )
            if candidate_step_ids
            else []
        )
    else:
        step_rows = list(
            db.scalars(
                select(RecipeStep)
                .where(RecipeStep.recipe_id == recipe_id)
                .order_by(RecipeStep.id.asc())
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
        )
    preserved: set[str] = set()
    for step in step_rows:
        if step.recipe_id != recipe_id or not isinstance(step.step_images, list):
            continue
        for entry in step.step_images:
            if isinstance(entry, dict) and entry.get("media_id"):
                preserved.add(str(entry["media_id"]).strip())
    return preserved


def _should_skip_late_bind(
    *,
    current_assets: list[MediaAsset],
    append_to_existing: bool,
    replace_anchor_media_id: str | None,
) -> bool:
    if append_to_existing:
        return False
    if any(asset.source != MediaSource.AI for asset in current_assets):
        return True
    if replace_anchor_media_id and current_assets and not any(asset.id == replace_anchor_media_id for asset in current_assets):
        return True
    return False


def _bind_generated_asset_to_target(
    db: Session,
    job: AIImageGenerationJob,
    *,
    bump_parent: bool = True,
    locked_target: MealLog | Recipe | Food | Ingredient | None = None,
) -> ImageJobBindStatus:
    if not job.target_entity_type or not job.target_entity_id or not job.generated_media_id:
        job.bind_status = "unbound"
        return "unbound"
    has_locked_target = _is_matching_locked_target(
        locked_target,
        family_id=job.family_id,
        entity_type=job.target_entity_type,
        entity_id=job.target_entity_id,
    )
    if not has_locked_target and not _target_exists(
        db,
        family_id=job.family_id,
        entity_type=job.target_entity_type,
        entity_id=job.target_entity_id,
    ):
        job.bind_status = "skipped"
        return "skipped"

    # Late skip decisions run before parent locks for not-yet-bound standalone jobs:
    # pure skip paths take no MealLog/Recipe locks and do not bump. When the caller
    # already holds the parent lock (has_locked_target) or the job is already bound,
    # skip unlocked snapshot reads and proceed straight to current locking reads so
    # an older MySQL REPEATABLE READ snapshot cannot falsely flip the job to skipped.
    # Final generated MediaAsset existence is always checked via PK locking read below.
    append_to_existing = (job.request_payload or {}).get("bind_strategy") == IMAGE_BIND_STRATEGY_APPEND
    current_assets: list[MediaAsset] = []
    if job.bind_status != "bound" and not has_locked_target:
        current_assets = _list_target_assets(
            db,
            family_id=job.family_id,
            entity_type=job.target_entity_type,
            entity_id=job.target_entity_id,
        )
        if _should_skip_late_bind(
            current_assets=current_assets,
            append_to_existing=append_to_existing,
            replace_anchor_media_id=job.replace_anchor_media_id,
        ):
            job.bind_status = "skipped"
            return "skipped"

    locked_meal_log = None
    locked_recipe = None
    linked_food: Food | None = None
    if job.target_entity_type == "meal_log":
        if (
            isinstance(locked_target, MealLog)
            and locked_target.family_id == job.family_id
            and locked_target.id == job.target_entity_id
        ):
            # Reuse the caller's locked MealLog so populate_existing=True cannot
            # overwrite unflushed edits (e.g. notes/mood/ratings) in outer PATCH.
            locked_meal_log = locked_target
        else:
            try:
                locked_meal_log = lock_meal_log_write_targets(
                    db,
                    family_id=job.family_id,
                    meal_log_id=job.target_entity_id,
                ).meal_log
            except MealLogConflictError:
                job.bind_status = "skipped"
                return "skipped"
        # Current locking read under MealLog lock prevents stale MySQL REPEATABLE READ
        # snapshots from missing concurrent non-AI uploads or anchor changes.
        current_assets = _list_target_assets(
            db,
            family_id=job.family_id,
            entity_type=job.target_entity_type,
            entity_id=job.target_entity_id,
            for_update=True,
        )
        if _is_already_bound_idempotently(
            job=job,
            current_assets=current_assets,
            append_to_existing=append_to_existing,
        ):
            return "bound"
        if _should_skip_late_bind(
            current_assets=current_assets,
            append_to_existing=append_to_existing,
            replace_anchor_media_id=job.replace_anchor_media_id,
        ):
            job.bind_status = "skipped"
            return "skipped"
    elif job.target_entity_type == "recipe":
        if (
            isinstance(locked_target, Recipe)
            and locked_target.family_id == job.family_id
            and locked_target.id == job.target_entity_id
        ):
            locked_recipe = locked_target
        else:
            locked_recipe = db.scalar(
                select(Recipe)
                .where(Recipe.family_id == job.family_id, Recipe.id == job.target_entity_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        if locked_recipe is None or locked_recipe.archived_at is not None:
            job.bind_status = "skipped"
            return "skipped"
        # Lock linked Food BEFORE any MediaAsset row locks to maintain the global
        # AIImageGenerationJob -> Recipe -> Food -> MediaAsset order without gap locks.
        linked_food = _lock_linked_food_for_recipe(
            db,
            family_id=job.family_id,
            recipe_id=locked_recipe.id,
        )
        if linked_food is not None and linked_food.archived_at is not None:
            job.bind_status = "skipped"
            return "skipped"
        # Current locking read under Recipe lock prevents stale MySQL REPEATABLE READ
        # snapshots from missing concurrent non-AI uploads or anchor changes.
        current_assets = _list_target_assets(
            db,
            family_id=job.family_id,
            entity_type=job.target_entity_type,
            entity_id=job.target_entity_id,
            for_update=True,
        )
        if _is_already_bound_idempotently(
            job=job,
            current_assets=current_assets,
            append_to_existing=append_to_existing,
        ):
            return "bound"
        if _should_skip_late_bind(
            current_assets=current_assets,
            append_to_existing=append_to_existing,
            replace_anchor_media_id=job.replace_anchor_media_id,
        ):
            job.bind_status = "skipped"
            return "skipped"
    elif job.target_entity_type in {"food", "ingredient"}:
        target_model = Food if job.target_entity_type == "food" else Ingredient
        if (
            isinstance(locked_target, target_model)
            and locked_target.family_id == job.family_id
            and locked_target.id == job.target_entity_id
        ):
            locked_entity = locked_target
        else:
            locked_entity = db.scalar(
                select(target_model)
                .where(
                    target_model.family_id == job.family_id,
                    target_model.id == job.target_entity_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        if locked_entity is None or locked_entity.archived_at is not None:
            job.bind_status = "skipped"
            return "skipped"
        current_assets = _list_target_assets(
            db,
            family_id=job.family_id,
            entity_type=job.target_entity_type,
            entity_id=job.target_entity_id,
            for_update=True,
        )
        if _is_already_bound_idempotently(
            job=job,
            current_assets=current_assets,
            append_to_existing=append_to_existing,
        ):
            return "bound"
        if _should_skip_late_bind(
            current_assets=current_assets,
            append_to_existing=append_to_existing,
            replace_anchor_media_id=job.replace_anchor_media_id,
        ):
            job.bind_status = "skipped"
            return "skipped"
    elif job.bind_status == "bound":
        current_assets = _list_target_assets(
            db,
            family_id=job.family_id,
            entity_type=job.target_entity_type,
            entity_id=job.target_entity_id,
            for_update=True,
        )
        if _is_already_bound_idempotently(
            job=job,
            current_assets=current_assets,
            append_to_existing=append_to_existing,
        ):
            return "bound"
        if _should_skip_late_bind(
            current_assets=current_assets,
            append_to_existing=append_to_existing,
            replace_anchor_media_id=job.replace_anchor_media_id,
        ):
            job.bind_status = "skipped"
            return "skipped"

    # Lock the generated asset AFTER any MealLog/Recipe/Food target locks (preserving the
    # strict lock order AIImageGenerationJob -> Recipe/MealLog -> Food -> MediaAsset) and
    # atomically require active_media_asset_condition() so a concurrent GC
    # tombstone can never be overwritten back to a live entity binding.
    generated = get_media_asset(
        db,
        family_id=job.family_id,
        media_id=job.generated_media_id,
        for_update=True,
    )
    if generated is None:
        job.bind_status = "skipped"
        return "skipped"

    bind_result = db.execute(
        update(MediaAsset)
        .where(
            MediaAsset.family_id == job.family_id,
            MediaAsset.id == generated.id,
            active_media_asset_condition(),
        )
        .values(
            entity_type=job.target_entity_type,
            entity_id=job.target_entity_id,
            detached_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    if bind_result.rowcount != 1:
        job.bind_status = "skipped"
        return "skipped"
    set_committed_value(generated, "entity_type", job.target_entity_type)
    set_committed_value(generated, "entity_id", job.target_entity_id)
    set_committed_value(generated, "detached_at", None)

    if not append_to_existing:
        preserved_step_media_ids = (
            _load_recipe_step_media_ids(db, recipe_id=job.target_entity_id)
            if job.target_entity_type == "recipe" and job.target_entity_id
            else set()
        )
        detached_at = utcnow()
        for asset in current_assets:
            if asset.id == generated.id:
                continue
            if job.target_entity_type == "recipe" and asset.id in preserved_step_media_ids:
                # Re-home shared step photos onto `recipe_step` instead of detaching into GC.
                asset.entity_type = "recipe_step"
                asset.entity_id = job.target_entity_id
                asset.detached_at = None
                continue
            asset.entity_type = None
            asset.entity_id = None
            asset.detached_at = detached_at

    if job.target_entity_type == "recipe":
        _sync_recipe_image_to_food(
            db,
            job=job,
            generated=generated,
            linked_food=linked_food,
            append_to_existing=append_to_existing,
            previous_recipe_file_paths={asset.file_path for asset in current_assets},
        )
    if locked_meal_log is not None and bump_parent:
        # Bind only attaches media; never overwrite MealLog business fields.
        # When called from a versioned writer (create/update meal log), bump_parent=False
        # so the outer writer performs the single logical row_version bump.
        bump_meal_log_collection(locked_meal_log, user_id=job.user_id)
    if locked_recipe is not None and bump_parent:
        # Standalone/background image bind advances Recipe.row_version once;
        # create_recipe / update_recipe pass bump_parent=False so they own the bump.
        bump_recipe_collection(locked_recipe, user_id=job.user_id)
    job.bind_status = "bound"
    return "bound"


def _sync_recipe_image_to_food(
    db: Session,
    *,
    job: AIImageGenerationJob,
    generated: MediaAsset,
    linked_food: Food | None = None,
    append_to_existing: bool = False,
    previous_recipe_file_paths: set[str] | None = None,
) -> None:
    """Ensure linked self-made foods reflect the recipe's updated cover media.

    Linked self-made foods inherit their linked recipe's authoritative cover via
    ``repos.media.populate_food_media_fallback`` instead of storing duplicate
    ``MediaAsset`` rows. Detach any stale food-bound rows once the recipe has
    cover media so old uploads or pre-P12 copies can be reclaimed by GC.
    """
    from app.services.recipe_food_sync import detach_legacy_synced_food_media

    del append_to_existing
    if not job.target_entity_id:
        return
    food = linked_food
    if food is None:
        food = db.scalar(
            select(Food).where(Food.family_id == job.family_id, Food.recipe_id == job.target_entity_id)
        )
    if food is None:
        return
    extra_paths = set(previous_recipe_file_paths or ())
    extra_paths.add(generated.file_path)
    detach_legacy_synced_food_media(
        db,
        family_id=job.family_id,
        food_id=food.id,
        recipe_id=job.target_entity_id,
        extra_recipe_file_paths=extra_paths,
        detach_ai_assets=True,
    )


def _image_client_for_binding(
    binding: ResolvedCapabilityBinding,
    *,
    session_factory: Callable[[], Session],
    resolver_factory: Callable[[Session], FamilyModelConfigurationResolver] | None = None,
    transport_factory: Callable[[FamilyModelConfigurationResolver], ProviderTransport] | None = None,
) -> ImageGenerationClient:
    """Build a worker-local client without retaining a session or plaintext key."""

    resolver_builder = resolver_factory or (lambda db: FamilyModelConfigurationResolver(db))
    with session_factory() as db:
        resolver = resolver_builder(db)
        transport = (
            transport_factory(resolver)
            if transport_factory is not None
            else ProviderTransport.from_settings(
                get_settings(),
                policy=resolver.network_policy,
            )
        )

    def resolve_dispatch_credential(
        resolved_binding: ResolvedCapabilityBinding,
        secret_version_id: str | None,
    ):
        with session_factory() as credential_db:
            return resolver_builder(credential_db).resolve_dispatch_credential(
                resolved_binding,
                secret_version_id,
            )

    return ImageGenerationClient.for_binding(
        binding,
        dependencies=ImageProviderDependencies(
            transport=transport,
            resolve_dispatch_credential=resolve_dispatch_credential,
        ),
    )


def _claim_image_generation_job(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
    claimed: bool,
) -> bool:
    """Claim worker ownership without falsely recording a provider attempt."""

    with session_factory() as db:
        job = db.scalar(
            select(AIImageGenerationJob)
            .where(AIImageGenerationJob.id == job_id)
            .with_for_update()
        )
        if job is None or job.status != "queued":
            return False
        now = utcnow()
        stale_lock_cutoff = now - JOB_LOCK_STALE_AFTER
        if (
            not claimed
            and job.locked_at is not None
            and job.locked_at > stale_lock_cutoff
        ):
            return False
        job.locked_at = now
        job.updated_at = now
        db.commit()
    return True


def _prepare_image_job_request(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
    resolver_factory: Callable[[Session], FamilyModelConfigurationResolver] | None = None,
) -> tuple[
    Literal["bind_only", "provider"],
    ImageGenerationRequest | None,
    UsageAttribution | None,
    str | None,
    ResolvedCapabilityBinding | None,
] | None:
    """Load request material and durable attempt identity before provider send."""

    with session_factory() as db:
        job = db.scalar(
            select(AIImageGenerationJob)
            .where(AIImageGenerationJob.id == job_id)
            .with_for_update()
        )
        if job is None or job.status != "queued":
            return None
        if (
            job.generated_media_id
            and job.provider_execution_status == "confirmed"
            and job.bind_status != "bound"
        ):
            return ("bind_only", None, None, None, None)

        ensure_family_media_quota_available(db, family_id=job.family_id)

        request = normalize_image_generation_request(
            _request_from_payload(
                db,
                family_id=job.family_id,
                payload=job.request_payload,
                reference_media_id=job.reference_media_id,
            )
        )
        binding = image_binding_for_job(
            db,
            job=job,
            resolver=(resolver_factory(db) if resolver_factory is not None else None),
        )
        attempt_key = f"image-job:{job.id}:attempt:{(job.attempt_count or 0) + 1}"
        job.usage_attempt_key = attempt_key
        job.usage_reservation_id = None
        job.usage_event_id = None
        job.provider_execution_status = "not_started"
        job.provider_completed_at = None
        job.updated_at = utcnow()
        attribution = UsageAttribution(
            family_id=job.family_id,
            attribution_kind=ModelUsageAttributionKind.USER,
            actor_user_id=job.user_id,
            operation_source=ModelUsageOperationSource.IMAGE_JOB,
            logical_operation_id=job.id,
        )
        db.commit()
    return ("provider", request, attribution, attempt_key, binding)


def _mark_image_job_failure(
    job_id: str,
    *,
    error_code: str,
    provider_execution_status: ImageProviderExecutionStatus,
    session_factory: Callable[[], Session],
    usage_event_id: str | None = None,
    provider_completed: bool = False,
) -> None:
    with session_factory() as db:
        job = db.scalar(
            select(AIImageGenerationJob)
            .where(AIImageGenerationJob.id == job_id)
            .with_for_update()
        )
        if job is None:
            return
        now = utcnow()
        job.status = "failed"
        job.error_code = error_code
        job.error = _image_job_error_message(error_code)
        job.provider_execution_status = provider_execution_status
        if usage_event_id is not None:
            job.usage_event_id = usage_event_id
        if provider_completed:
            job.provider_completed_at = now
        job.locked_at = None
        job.completed_at = now
        job.updated_at = now
        db.commit()


def _mark_image_job_provider_start(
    job_id: str,
    *,
    attempt_key: str,
    session_factory: Callable[[], Session],
) -> bool:
    with session_factory() as db:
        job = db.scalar(
            select(AIImageGenerationJob)
            .where(AIImageGenerationJob.id == job_id)
            .with_for_update()
        )
        if (
            job is None
            or job.status != "queued"
            or job.usage_attempt_key != attempt_key
        ):
            return False
        now = utcnow()
        job.status = "running"
        job.error = None
        job.error_code = None
        job.attempt_count = (job.attempt_count or 0) + 1
        job.usage_reservation_id = None
        job.usage_event_id = None
        job.provider_execution_status = "dispatching"
        job.locked_at = now
        job.started_at = job.started_at or now
        job.updated_at = now
        db.commit()
    return True


def _mark_image_job_provider_completed(
    job_id: str,
    *,
    attempt_key: str,
    usage_event_id: str | None,
    session_factory: Callable[[], Session],
) -> bool:
    with session_factory() as db:
        job = db.scalar(
            select(AIImageGenerationJob)
            .where(AIImageGenerationJob.id == job_id)
            .with_for_update()
        )
        if job is None or job.usage_attempt_key != attempt_key:
            return False
        now = utcnow()
        job.provider_execution_status = "confirmed"
        job.provider_completed_at = now
        job.usage_event_id = usage_event_id
        job.error = None
        job.error_code = None
        job.updated_at = now
        db.commit()
    return True


def _persist_generated_image_asset(
    job_id: str,
    *,
    request: ImageGenerationRequest,
    result: ImageGenerationResult,
    session_factory: Callable[[], Session],
) -> bool:
    generated_asset: MediaAsset | None = None
    with session_factory() as db:
        job = db.scalar(
            select(AIImageGenerationJob)
            .where(AIImageGenerationJob.id == job_id)
            .with_for_update()
        )
        if job is None or job.provider_execution_status != "confirmed":
            return False
        generated_asset = _save_render_result(db, job=job, request=request, result=result)
        job.generated_media_id = generated_asset.id
        job.bind_status = "pending" if job.target_entity_type and job.target_entity_id else "unbound"
        job.updated_at = utcnow()
        commit_session(
            db,
            on_error=lambda: delete_media_file(generated_asset) if generated_asset else None,
        )
    return True


def _bind_persisted_generated_image(
    job_id: str,
    *,
    session_factory: Callable[[], Session],
) -> bool:
    with session_factory() as db:
        job = db.scalar(
            select(AIImageGenerationJob)
            .where(AIImageGenerationJob.id == job_id)
            .with_for_update()
        )
        if (
            job is None
            or job.provider_execution_status != "confirmed"
            or not job.generated_media_id
        ):
            return False
        bind_status = _bind_generated_asset_to_target(db, job)
        # The production helper mutates the job itself.  Preserve the returned
        # status as the transaction contract as well, so a bind-only recovery
        # cannot report success with a stale pending/unbound marker.
        job.bind_status = bind_status
        now = utcnow()
        job.status = "succeeded"
        job.error = None
        job.error_code = None
        job.locked_at = None
        job.completed_at = now
        job.updated_at = now
        db.commit()
    return True


def process_image_generation_job(
    job_id: str,
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    client_factory: Callable[[], ImageGenerationClient] | None = None,
    resolver_factory: Callable[[Session], FamilyModelConfigurationResolver] | None = None,
    transport_factory: Callable[[FamilyModelConfigurationResolver], ProviderTransport] | None = None,
    claimed: bool = False,
) -> None:
    if not _claim_image_generation_job(
        job_id,
        session_factory=session_factory,
        claimed=claimed,
    ):
        return

    try:
        prepared = _prepare_image_job_request(
            job_id,
            session_factory=session_factory,
            resolver_factory=resolver_factory,
        )
    except MediaQuotaExceededError:
        _mark_image_job_failure(
            job_id,
            error_code="image_storage_quota_exceeded",
            provider_execution_status="confirmed_not_executed",
            session_factory=session_factory,
        )
        return
    except FamilyModelSettingsError as exc:
        # The job snapshot can become unusable after a profile is disabled or
        # retained history is removed. No provider boundary has been crossed,
        # so the user may safely create a fresh job after the Owner repairs the
        # family setting.
        _mark_image_job_failure(
            job_id,
            error_code=exc.code,
            provider_execution_status="confirmed_not_executed",
            session_factory=session_factory,
        )
        return
    except Exception:
        # Loading a reference asset is entirely local, so no provider attempt
        # has occurred.  It is safe for a user to correct the input and retry.
        _mark_image_job_failure(
            job_id,
            error_code="image_request_unavailable",
            provider_execution_status="confirmed_not_executed",
            session_factory=session_factory,
        )
        logger.warning("AI image job request unavailable job_id=%s", job_id)
        return
    if prepared is None:
        return
    mode, request, attribution, attempt_key, binding = prepared
    if mode == "bind_only":
        try:
            if not _bind_persisted_generated_image(job_id, session_factory=session_factory):
                return
        except Exception:
            _mark_image_job_failure(
                job_id,
                error_code="image_bind_failed",
                provider_execution_status="confirmed",
                session_factory=session_factory,
            )
            logger.warning("AI image bind-only recovery failed job_id=%s", job_id)
        return

    assert request is not None
    assert attribution is not None
    assert attempt_key is not None
    assert binding is not None

    if not _mark_image_job_provider_start(
        job_id,
        attempt_key=attempt_key,
        session_factory=session_factory,
    ):
        return

    dispatched_at = utcnow()
    try:
        client = (
            client_factory()
            if client_factory is not None
            else _image_client_for_binding(
                binding,
                session_factory=session_factory,
                resolver_factory=resolver_factory,
                transport_factory=transport_factory,
            )
        )
        if hasattr(client, "generate"):
            provider_result = client.generate(request)
        elif request.mode == ImageGenerationMode.REFERENCE:
            provider_result = client.generate_from_reference(request)
        else:
            provider_result = client.generate_from_text(request)
    except ImageGenerationProviderRejected as exc:
        _mark_image_job_failure(
            job_id,
            error_code=exc.code,
            provider_execution_status="confirmed_not_executed",
            provider_completed=True,
            session_factory=session_factory,
        )
        return
    except FamilyModelSettingsError as exc:
        _mark_image_job_failure(
            job_id,
            error_code=exc.code,
            provider_execution_status="confirmed_not_executed",
            session_factory=session_factory,
        )
        return
    except ImageGenerationProviderOutcomeUncertain as exc:
        _mark_image_job_failure(
            job_id,
            error_code=exc.code,
            provider_execution_status="uncertain",
            session_factory=session_factory,
        )
        return
    except ModelUsageError as exc:
        _mark_image_job_failure(
            job_id,
            error_code=exc.code,
            provider_execution_status="uncertain",
            session_factory=session_factory,
        )
        return
    except Exception:
        _mark_image_job_failure(
            job_id,
            error_code="image_provider_outcome_uncertain",
            provider_execution_status="uncertain",
            session_factory=session_factory,
        )
        logger.warning("AI image provider outcome uncertain job_id=%s", job_id)
        return

    if not isinstance(provider_result, ImageGenerationResult):
        _mark_image_job_failure(
            job_id,
            error_code="image_provider_outcome_uncertain",
            provider_execution_status="uncertain",
            session_factory=session_factory,
        )
        return
    result = provider_result
    usage_event_id = record_simple_usage(
        build_simple_usage_record_for_binding(
            binding=binding,
            attribution=attribution,
            meters=(
                simple_meter(
                    ModelUsageMeter.GENERATED_IMAGES,
                    1,
                    source=ModelUsageQuantitySource.SERVER_MEASURED,
                ),
            ),
            reported_model=result.reported_model or binding.requested_model,
            provider_request_id=result.provider_request_id,
            attempt_key=attempt_key,
            dispatched_at=dispatched_at,
            completed_at=utcnow(),
        ),
        session_factory=session_factory,
    )
    if not _mark_image_job_provider_completed(
        job_id,
        attempt_key=attempt_key,
        usage_event_id=usage_event_id,
        session_factory=session_factory,
    ):
        return

    try:
        if not _persist_generated_image_asset(
            job_id,
            request=request,
            result=result,
            session_factory=session_factory,
        ):
            return
    except MediaQuotaExceededError:
        _mark_image_job_failure(
            job_id,
            error_code="image_post_provider_storage_quota_exceeded",
            provider_execution_status="confirmed",
            session_factory=session_factory,
        )
        logger.warning("AI image post-provider persistence exceeded family media quota job_id=%s", job_id)
        return
    except Exception:
        _mark_image_job_failure(
            job_id,
            error_code="image_post_provider_persistence_failed",
            provider_execution_status="confirmed",
            session_factory=session_factory,
        )
        logger.warning("AI image post-provider persistence failed job_id=%s", job_id)
        return

    try:
        if not _bind_persisted_generated_image(job_id, session_factory=session_factory):
            return
    except Exception:
        _mark_image_job_failure(
            job_id,
            error_code="image_bind_failed",
            provider_execution_status="confirmed",
            session_factory=session_factory,
        )
        logger.warning("AI image binding failed job_id=%s", job_id)


def claim_pending_image_generation_jobs(db: Session, *, limit: int = 2) -> list[str]:
    now = utcnow()
    stale_lock_cutoff = now - JOB_LOCK_STALE_AFTER
    statement = (
        select(AIImageGenerationJob)
        .where(
            AIImageGenerationJob.status == "queued",
            or_(
                AIImageGenerationJob.locked_at.is_(None),
                AIImageGenerationJob.locked_at < stale_lock_cutoff,
            ),
        )
        .order_by(AIImageGenerationJob.created_at, AIImageGenerationJob.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    jobs = list(db.scalars(statement))
    job_ids: list[str] = []
    for job in jobs:
        # This is a worker claim, not a provider attempt.  Budget reserve and
        # dispatch remain inside ``process_image_generation_job`` and must
        # happen before ``attempt_count`` or a visible running state changes.
        job.locked_at = now
        job.updated_at = now
        job_ids.append(job.id)
    if job_ids:
        db.commit()
    return job_ids


class ImageGenerationWorker:
    def __init__(self, *, session_factory: Callable[[], Session] = SessionLocal) -> None:
        self._session_factory = session_factory
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._executor: ThreadPoolExecutor | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_event.clear()
        self._recover_startup_jobs()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="culina-image")
        self._thread = Thread(target=self._run, name="culina-image-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                with self._session_factory() as db:
                    recover_interrupted_image_generation_jobs(db)
                    job_ids = claim_pending_image_generation_jobs(db)
                if self._executor is None:
                    return
                for job_id in job_ids:
                    self._executor.submit(process_image_generation_job, job_id, session_factory=self._session_factory, claimed=True)
            except Exception:
                logger.exception("AI image worker scan failed")
            self._stop_event.wait(WORKER_SCAN_INTERVAL_SECONDS)

    def _recover_startup_jobs(self) -> None:
        try:
            with self._session_factory() as db:
                recovered_count = recover_interrupted_image_generation_jobs(db)
            if recovered_count:
                logger.info("Recovered interrupted AI image generation jobs count=%s", recovered_count)
        except Exception:
            logger.exception("AI image worker startup recovery failed")
