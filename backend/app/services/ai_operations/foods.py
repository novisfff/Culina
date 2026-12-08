from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.services.ai_contracts.errors import AIConflictError
from app.models.domain import Food
from app.repos.media import get_food_media_map
from app.schemas.foods import CreateFoodRequest, UpdateFoodRequest
from app.services.ai_auto_execution.policy_types import ConcurrencyStrategy, DraftExecutionReceipt
from app.services.ai_contracts.occ import (
    assert_row_version_matches,
    extract_supplied_row_version,
    parse_expected_row_version,
)
from app.services.ai_operations.image_jobs import build_food_image_request, enqueue_ai_entity_image_generation
from app.services.ai_operations.registry_types import DraftExecuteContext
from app.services.food_writes import (
    FoodNotFoundError,
    create_food as create_food_record,
    set_food_favorite as set_food_favorite_record,
    update_food as update_food_record,
)
from app.services.inventory_versions import InventoryConflictError
from app.services.serializers import serialize_food


_FAVORITE_FIELDS = {
    "draftType",
    "schemaVersion",
    "action",
    "targetId",
    "expectedRowVersion",
    "before",
    "payload",
}


def execute_food_profile_draft(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    payload: dict[str, Any],
    concurrency_strategy: ConcurrencyStrategy = "entity_version",
    revert_capture: dict[str, Any] | None = None,
) -> Food:
    if (
        not isinstance(payload, dict)
        or payload.get("schemaVersion") != "food_profile_operation.v1"
        or payload.get("action") not in {"create", "update", "set_favorite"}
        or not isinstance(payload.get("payload"), dict)
    ):
        raise ValueError("食物资料草稿仅支持 food_profile_operation.v1，请提供有效的 action 与 payload")
    action = str(payload["action"])
    if action == "create":
        return _create_food_from_profile(db, family_id=family_id, user_id=user_id, payload=payload["payload"])

    target_id = str(payload.get("targetId") or "")
    relaxed_concurrency = action == "set_favorite" and concurrency_strategy == "idempotent_set"
    expected_row_version = (
        None
        if relaxed_concurrency
        else parse_expected_row_version(
            extract_supplied_row_version(payload, "expectedRowVersion", "expected_row_version")
        )
    )

    def _check_row_version(food: Food) -> None:
        if expected_row_version is not None:
            assert_row_version_matches(
                actual=food.row_version,
                expected=expected_row_version,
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
                before_update_check=_check_row_version,
            )
        except FoodNotFoundError as exc:
            raise AIConflictError("食物不存在或已被删除") from exc
        except InventoryConflictError as exc:
            if exc.code in {"food_archived", "ingredient_archived"} and str(exc):
                raise AIConflictError(str(exc)) from exc
            raise AIConflictError("食物已被其他修改更新，请刷新后重试") from exc
        except StaleDataError as exc:
            raise AIConflictError("食物已被其他修改更新，请刷新后重试") from exc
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
            before_update_check=_check_row_version,
            preserve_ready_storage_when_blank=False,
            activity_summary=lambda food: f"AI 更新食物资料 {food.name}",
        )
    except FoodNotFoundError as exc:
        raise AIConflictError("食物不存在或已被删除") from exc
    except InventoryConflictError as exc:
        if exc.code in {"food_archived", "ingredient_archived"} and str(exc):
            raise AIConflictError(str(exc)) from exc
        raise AIConflictError("食物已被其他修改更新，请刷新后重试") from exc
    except StaleDataError as exc:
        raise AIConflictError("食物已被其他修改更新，请刷新后重试") from exc


def execute_food_profile_draft_receipt(context: DraftExecuteContext) -> DraftExecutionReceipt:
    revert_context: dict[str, Any] = {}
    food = execute_food_profile_draft(
        context.db,
        family_id=context.family_id,
        user_id=context.user_id,
        payload=context.payload,
        concurrency_strategy=context.concurrency_strategy,
        revert_capture=revert_context,
    )
    media_map = get_food_media_map(
        context.db,
        family_id=context.family_id,
        food_ids=[food.id],
        foods=[food],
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
    from app.services.food_inventory import load_food_stock_summary

    stock_summary = load_food_stock_summary(
        context.db,
        family_id=context.family_id,
        food=food,
        current_read=True,
    )
    return DraftExecutionReceipt(
        business_entity=serialize_food(food, media_map, stock_summary=stock_summary),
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
