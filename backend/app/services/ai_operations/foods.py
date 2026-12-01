from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.ai.errors import AIConflictError
from app.models.domain import Food
from app.repos.media import build_media_map, get_media_assets_for_entities
from app.schemas.foods import CreateFoodRequest, UpdateFoodRequest
from app.services.ai_auto_execution.policy_types import ConcurrencyStrategy, DraftExecutionReceipt
from app.services.ai_operations.image_jobs import build_food_image_request, enqueue_ai_entity_image_generation
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.food_writes import (
    FoodNotFoundError,
    create_food as create_food_record,
    set_food_favorite as set_food_favorite_record,
    update_food as update_food_record,
)
from app.services.serializers import serialize_food


UpdatedAtValidator = Callable[[datetime | None, str, str], None]
_FAVORITE_FIELDS = {
    "draftType",
    "schemaVersion",
    "action",
    "targetId",
    "baseUpdatedAt",
    "before",
    "payload",
}


def execute_food_profile_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    assert_updated_at_matches: UpdatedAtValidator,
    concurrency_strategy: ConcurrencyStrategy = "entity_version",
    revert_capture: dict[str, Any] | None = None,
) -> Food:
    if payload.get("action") not in {"update", "set_favorite"}:
        effective_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload
        return _create_food_from_profile(db, family_id=family_id, user_id=user_id, payload=effective_payload)

    target_id = str(payload.get("targetId"))
    action = str(payload.get("action") or "")
    relaxed_concurrency = action == "set_favorite" and concurrency_strategy == "idempotent_set"

    def _check_base_updated_at(food: Food) -> None:
        if not relaxed_concurrency:
            assert_updated_at_matches(
                actual=food.updated_at,
                expected=str(payload.get("baseUpdatedAt")),
                label=f"食物 {food.name}",
            )

    if action == "set_favorite":
        try:
            food, before_favorite = set_food_favorite_record(
                db,
                family_id=family_id,
                user_id=user_id,
                food_id=target_id,
                favorite=bool((payload.get("payload") or {}).get("favorite")),
                before_update_check=_check_base_updated_at,
            )
        except FoodNotFoundError as exc:
            raise AIConflictError("食物不存在或已被删除") from exc
        if revert_capture is not None and before_favorite is not bool(food.favorite):
            revert_capture.update(
                {
                    "schema_version": 1,
                    "food_id": food.id,
                    "before_favorite": before_favorite,
                    "after_favorite": bool(food.favorite),
                    "after_row_version": int(food.row_version),
                }
            )
        return food

    update_payload = payload.get("payload") or {}
    food_in = UpdateFoodRequest.model_validate(update_payload)
    try:
        return update_food_record(
            db,
            family_id=family_id,
            user_id=user_id,
            food_id=target_id,
            payload=food_in,
            before_update_check=_check_base_updated_at,
            preserve_ready_storage_when_blank=True,
            activity_summary=lambda food: f"AI 更新食物资料 {food.name}",
        )
    except FoodNotFoundError as exc:
        raise AIConflictError("食物不存在或已被删除") from exc


def execute_food_profile_draft_receipt(context: DraftExecuteContext) -> DraftExecutionReceipt:
    revert_context: dict[str, Any] = {}
    food = execute_food_profile_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=context.payload,
        assert_updated_at_matches=context.assert_updated_at_matches,
        concurrency_strategy=context.concurrency_strategy,
        revert_capture=revert_context,
    )
    media_map = build_media_map(
        get_media_assets_for_entities(
            context.db,
            family_id=context.family_id,
            entity_type="food",
            entity_ids=[food.id],
        )
    )
    favorite_payload = context.payload.get("payload")
    eligible = (
        set(context.payload) == _FAVORITE_FIELDS
        and context.payload.get("draftType") == "food_profile"
        and context.payload.get("schemaVersion") == "food_profile_operation.v1"
        and context.payload.get("action") == "set_favorite"
        and isinstance(context.payload.get("before"), dict)
        and isinstance(favorite_payload, dict)
        and set(favorite_payload) == {"favorite"}
        and type(favorite_payload.get("favorite")) is bool
        and bool(revert_context)
    )
    return DraftExecutionReceipt(
        business_entity=serialize_food(food, media_map),
        entity_ids=(food.id,),
        cache_scopes=("food", "ai_conversation"),
        revert_adapter_key="food.favorite.v1" if eligible else None,
        revert_context=revert_context if eligible else None,
    )


def _create_food_from_profile(db: Session, *, family_id: str, user_id: str, payload: dict[str, Any]) -> Food:
    food_in = CreateFoodRequest.model_validate(payload)
    food = create_food_record(
        db,
        family_id=family_id,
        user_id=user_id,
        payload=food_in,
        activity_summary=f"AI 创建食物资料 {food_in.name}",
    )
    if not food_in.pending_image_job_id:
        enqueue_ai_entity_image_generation(
            db,
            family_id=family_id,
            user_id=user_id,
            request=build_food_image_request(food_in.model_dump(mode="json")),
            media_ids=food_in.media_ids,
            target_entity_type="food",
            target_entity_id=food.id,
        )
    return food
