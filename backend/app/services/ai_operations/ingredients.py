from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.services.ai_contracts.errors import AIConflictError
from app.models.domain import AIImageGenerationJob, Ingredient
from app.schemas.ingredients import (
    CreateIngredientRequest,
    IngredientPayloadRequest,
    IngredientTrackingModeTransitionRequest,
)
from app.services.ai_contracts.occ import (
    assert_row_version_matches,
    extract_supplied_row_version,
    parse_expected_row_version,
)
from app.services.ai_operations.image_jobs import (
    build_ingredient_image_request,
    enqueue_ai_entity_image_generation,
)
from app.services.ingredient_units import UnitConversionError
from app.services.ingredient_writes import (
    IngredientMediaJobNotFoundError,
    IngredientNotFoundError,
    IngredientTrackingModeMismatchError,
    create_ingredient,
    transition_ingredient_tracking_mode_and_reindex,
    update_ingredient,
)
from app.services.inventory_operation_locking import (
    InventoryTargetNotFoundError,
    lock_inventory_targets,
)
from app.services.inventory_versions import STALE_INVENTORY_DETAIL, InventoryConflictError


def _create_ai_ingredient(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    ingredient_in: CreateIngredientRequest,
) -> Ingredient:
    try:
        ingredient = create_ingredient(
            db,
            family_id=family_id,
            user_id=user_id,
            payload=ingredient_in,
            activity_summary=lambda created: f"AI 创建食材 {created.name}",
        )
    except (UnitConversionError, IngredientMediaJobNotFoundError) as exc:
        raise ValueError(str(exc)) from exc
    if not ingredient_in.pending_image_job_id:
        enqueue_ai_entity_image_generation(
            db,
            family_id=family_id,
            user_id=user_id,
            request=build_ingredient_image_request(ingredient_in.model_dump(mode="json")),
            media_ids=ingredient_in.media_ids,
            target_entity_type="ingredient",
            target_entity_id=ingredient.id,
        )
    return ingredient


def _execute_single_ingredient_operation(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    operation: dict[str, Any],
) -> Ingredient:
    action = str(operation.get("action") or "")
    op_payload = operation.get("payload")
    if action not in {"create", "update", "transition_tracking_mode"} or not isinstance(op_payload, dict):
        raise ValueError("食材档案操作项格式不正确")
    if action == "create":
        ingredient_in = CreateIngredientRequest.model_validate(op_payload)
        return _create_ai_ingredient(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_in=ingredient_in,
        )

    expected_row_version = parse_expected_row_version(
        extract_supplied_row_version(operation, "expectedRowVersion", "expected_row_version")
    )
    target_id = str(operation.get("targetId") or "")

    if action == "transition_tracking_mode":
        request = IngredientTrackingModeTransitionRequest.model_validate(op_payload)
        if request.expected_ingredient_row_version != expected_row_version:
            raise ValueError("食材版本基线与切换请求不一致")
        try:
            return transition_ingredient_tracking_mode_and_reindex(
                db,
                family_id=family_id,
                user_id=user_id,
                ingredient_id=target_id,
                request=request,
            )
        except StaleDataError as exc:
            raise AIConflictError(STALE_INVENTORY_DETAIL) from exc

    ingredient_in = IngredientPayloadRequest.model_validate(op_payload)

    def _verify_ingredient_row_version(current_ingredient: Ingredient) -> None:
        assert_row_version_matches(
            actual=current_ingredient.row_version,
            expected=expected_row_version,
            label=f"食材 {current_ingredient.name}",
        )

    try:
        return update_ingredient(
            db,
            family_id=family_id,
            user_id=user_id,
            ingredient_id=target_id,
            payload=ingredient_in,
            before_update_check=_verify_ingredient_row_version,
            activity_summary=lambda updated: f"AI 更新食材 {updated.name}",
        )
    except IngredientNotFoundError as exc:
        raise AIConflictError("食材不存在或已被删除") from exc
    except (InventoryConflictError, StaleDataError) as exc:
        raise AIConflictError(str(exc) if isinstance(exc, InventoryConflictError) else STALE_INVENTORY_DETAIL) from exc
    except (
        UnitConversionError,
        IngredientTrackingModeMismatchError,
        IngredientMediaJobNotFoundError,
    ) as exc:
        raise ValueError(str(exc)) from exc


def execute_ingredient_profile_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
) -> Ingredient | list[Ingredient]:
    if (
        not isinstance(payload, dict)
        or payload.get("schemaVersion") != "ingredient_profile_operation.v1"
        or not isinstance(payload.get("operations"), list)
        or not payload["operations"]
    ):
        raise ValueError("食材档案草稿仅支持 ingredient_profile_operation.v1，请提供非空 operations 列表")
    operations = payload["operations"]
    if any(not isinstance(op, dict) for op in operations):
        raise ValueError("食材档案操作项格式不正确")
    if any(
        str(op.get("action") or "") == "transition_tracking_mode"
        for op in operations
    ) and len(operations) > 1:
        raise ValueError("切换数量记录方式仅支持单条食材操作")

    # Pre-lock in strict global order: AIImageGenerationJob (id ASC) -> Ingredient (id ASC)
    # before any operation touches MediaAsset or mutates rows, preventing AB-BA deadlocks
    # and MediaAsset -> Ingredient lock inversions in multi-operation batches.
    pending_image_job_ids = sorted(
        {
            str(op["payload"].get("pending_image_job_id") or "").strip()
            for op in operations
            if str(op.get("action") or "") in {"create", "update"}
            and isinstance(op.get("payload"), dict)
            and str(op["payload"].get("pending_image_job_id") or "").strip()
        }
    )
    if pending_image_job_ids:
        list(
            db.scalars(
                select(AIImageGenerationJob.id)
                .where(
                    AIImageGenerationJob.family_id == family_id,
                    AIImageGenerationJob.id.in_(pending_image_job_ids),
                )
                .order_by(AIImageGenerationJob.id.asc())
                .with_for_update()
            )
        )

    update_target_ids: list[str] = []
    for op in operations:
        if str(op.get("action") or "") == "update":
            target_id = str(op.get("targetId") or "").strip()
            if not target_id:
                raise ValueError("更新食材档案必须引用真实食材")
            update_target_ids.append(target_id)
    if update_target_ids:
        try:
            lock_inventory_targets(
                db,
                family_id=family_id,
                ingredient_ids=update_target_ids,
            )
        except InventoryTargetNotFoundError as exc:
            raise AIConflictError("食材不存在或已被删除") from exc

    results: list[Ingredient] = []
    is_multi_op = len(operations) > 1
    for operation in operations:
        op_id = str(operation.get("operationId") or "").strip()
        try:
            results.append(
                _execute_single_ingredient_operation(
                    db,
                    family_id=family_id,
                    user_id=user_id,
                    operation=operation,
                )
            )
        except AIConflictError as exc:
            if is_multi_op and op_id and not str(exc).startswith(f"操作 {op_id} 失败"):
                raise AIConflictError(
                    f"操作 {op_id} 失败：{exc}",
                    code=exc.code,
                    recovery_hint=exc.recovery_hint,
                ) from exc
            raise
    if len(results) == 1:
        return results[0]
    return results
