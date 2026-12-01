from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.errors import AIConflictError
from app.core.enums import (
    Difficulty,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryStatus,
    MealType,
    MediaSource,
)
from app.core.utils import utcnow
from app.models.domain import (
    AIImageGenerationJob,
    Base,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    MediaAsset,
    Recipe,
    SearchIndexJob,
    ShoppingListItem,
    User,
)
from app.schemas.ingredients import (
    ExactTransitionResolution,
    IngredientTrackingModeTransitionRequest,
    PresenceTransitionResolution,
    VersionedInventoryItemRef,
)
from app.schemas.inventory_intake import InventoryIntakeItemRequest, InventoryIntakeRequest
from app.schemas.recipes import (
    CreateRecipeRequest,
    RecipeIngredientIn,
    RecipeStepIn,
    UpdateRecipeRequest,
)
from app.services.ai_operations.common import assert_updated_at_matches
from app.services.ai_operations.ingredients import execute_ingredient_profile_draft
from app.services.ai_operations.recipes import execute_recipe_draft
from app.services.ingredient_inventory_state import transition_ingredient_tracking_mode
from app.services.inventory_intake import apply_inventory_intake
from app.services.recipe_ingredient_refs import RecipeIngredientReferenceError
from app.services.recipe_writes import create_recipe, update_recipe


@pytest.fixture()
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    with SessionLocal() as session:
        family = Family(id="family-1", name="测试家庭", motto="", location="")
        user = User(
            id="user-1",
            username="chef-1",
            display_name="大厨",
            avatar_seed="",
            is_active=True,
        )
        ingredient = Ingredient(
            id="ingredient-pork",
            family_id=family.id,
            name="五花肉",
            category="肉禽",
            default_unit="克",
            unit_conversions=[{"unit": "斤", "ratio_to_default": 500}],
            quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.DAYS,
            default_expiry_days=3,
            default_low_stock_threshold=Decimal("200"),
            notes="",
            created_by=user.id,
            updated_by=user.id,
        )
        session.add_all([family, user, ingredient])
        session.commit()
        yield session


def _create_succeeded_image_job(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    entity_type: str,
    job_id: str,
    media_id: str,
) -> AIImageGenerationJob:
    now = utcnow()
    asset = MediaAsset(
        id=media_id,
        family_id=family_id,
        name=f"{media_id}.png",
        url=f"/media/{family_id}/{media_id}.png",
        file_path=f"{family_id}/{media_id}.png",
        source=MediaSource.AI,
        alt="AI generated image",
        entity_type=None,
        entity_id=None,
        created_by=user_id,
    )
    job = AIImageGenerationJob(
        id=job_id,
        family_id=family_id,
        user_id=user_id,
        status="succeeded",
        request_payload={"entity_type": entity_type, "mode": "text", "title": "测试图"},
        generated_media_id=media_id,
        target_entity_type=None,
        target_entity_id=None,
        bind_status="unbound",
        created_at=now,
        updated_at=now,
    )
    db.add_all([asset, job])
    db.flush()
    return job


def test_tracking_mode_round_trip_syncs_open_shopping_items_and_allows_intake(db: Session) -> None:
    ingredient = db.get(Ingredient, "ingredient-pork")
    assert ingredient is not None
    batch = InventoryItem(
        id="inv-pork-1",
        family_id="family-1",
        ingredient_id=ingredient.id,
        quantity=Decimal("300"),
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit="克",
        status=InventoryStatus.FRESH,
        purchase_date=date(2026, 12, 1),
        storage_location="冷藏",
        notes="",
        created_by="user-1",
        updated_by="user-1",
    )
    open_item = ShoppingListItem(
        id="shop-open-1",
        family_id="family-1",
        ingredient_id=ingredient.id,
        food_id=None,
        title=ingredient.name,
        quantity=Decimal("500"),
        unit="克",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        display_label=None,
        reason="做红烧肉",
        done=False,
        created_by="user-1",
        updated_by="user-1",
    )
    done_item = ShoppingListItem(
        id="shop-done-1",
        family_id="family-1",
        ingredient_id=ingredient.id,
        food_id=None,
        title=ingredient.name,
        quantity=Decimal("250"),
        unit="克",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        display_label=None,
        reason="已买过",
        done=True,
        created_by="user-1",
        updated_by="user-1",
    )
    db.add_all([batch, open_item, done_item])
    db.commit()

    # 1. Exact -> Presence: open shopping item switches to NOT_TRACK_QUANTITY + display_label;
    # completed shopping item stays untouched.
    transition_ingredient_tracking_mode(
        db,
        family_id="family-1",
        user_id="user-1",
        ingredient_id=ingredient.id,
        request=IngredientTrackingModeTransitionRequest(
            expected_ingredient_row_version=ingredient.row_version,
            target_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            observed_batches=[
                VersionedInventoryItemRef(
                    inventory_item_id=batch.id,
                    expected_row_version=batch.row_version,
                )
            ],
            presence_resolution=PresenceTransitionResolution(
                availability_level=InventoryAvailabilityLevel.LOW,
                inventory_status=InventoryStatus.FRESH,
                storage_location="冷藏",
            ),
        ),
    )
    db.commit()

    db.refresh(open_item)
    db.refresh(done_item)
    assert open_item.quantity_mode is IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY
    assert open_item.quantity == Decimal("1")
    assert open_item.display_label == "需要补充"
    assert open_item.row_version == 2
    assert done_item.quantity_mode is IngredientQuantityTrackingMode.TRACK_QUANTITY
    assert done_item.quantity == Decimal("250")
    assert done_item.display_label is None
    assert done_item.row_version == 1

    # Simulate a presence shopping item carrying placeholder unit "份" plus another
    # open presence item carrying a valid conversion unit "斤".
    open_item.unit = "份"
    open_conversion_item = ShoppingListItem(
        id="shop-open-2",
        family_id="family-1",
        ingredient_id=ingredient.id,
        food_id=None,
        title=ingredient.name,
        quantity=Decimal("1"),
        unit="斤",
        quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        display_label="需要补充",
        reason="备货",
        done=False,
        created_by="user-1",
        updated_by="user-1",
    )
    db.add(open_conversion_item)
    db.commit()

    state = db.scalar(
        select(IngredientInventoryState).where(
            IngredientInventoryState.family_id == "family-1",
            IngredientInventoryState.ingredient_id == ingredient.id,
        )
    )
    assert state is not None

    # 2. Presence -> Exact: unsupported "份" resets to default_unit ("克"), supported "斤" is kept,
    # display_label cleared, quantity_mode switched back to TRACK_QUANTITY.
    transition_ingredient_tracking_mode(
        db,
        family_id="family-1",
        user_id="user-1",
        ingredient_id=ingredient.id,
        request=IngredientTrackingModeTransitionRequest(
            expected_ingredient_row_version=ingredient.row_version,
            expected_state_row_version=state.row_version,
            target_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            exact_resolution=ExactTransitionResolution(confirm_absent=True),
        ),
    )
    db.commit()

    db.refresh(open_item)
    db.refresh(open_conversion_item)
    db.refresh(done_item)
    assert open_item.quantity_mode is IngredientQuantityTrackingMode.TRACK_QUANTITY
    assert open_item.display_label is None
    assert open_item.unit == "克"
    assert open_item.quantity == Decimal("1.00")
    assert open_conversion_item.quantity_mode is IngredientQuantityTrackingMode.TRACK_QUANTITY
    assert open_conversion_item.display_label is None
    assert open_conversion_item.unit == "斤"
    assert open_conversion_item.quantity == Decimal("1.00")
    assert done_item.row_version == 1

    # 3. Checkout via generalized inventory intake must succeed without 422 incompatible_unit.
    intake_result = apply_inventory_intake(
        db,
        family_id="family-1",
        user_id="user-1",
        business_date=date(2026, 12, 1),
        request=InventoryIntakeRequest(
            client_request_id="intake-after-transition-1",
            intake_date=date(2026, 12, 1),
            items=[
                InventoryIntakeItemRequest(
                    line_id="line-1",
                    source_kind="shopping_item",
                    action="stock_and_fulfill",
                    shopping_item_id=open_item.id,
                    expected_shopping_item_row_version=open_item.row_version,
                    target_kind="exact_ingredient",
                    target_id=ingredient.id,
                    expected_ingredient_row_version=ingredient.row_version,
                    actual_quantity=Decimal("500"),
                    unit="克",
                    inventory_status=InventoryStatus.FRESH,
                    storage_location="冷藏",
                )
            ],
        ),
    )
    db.commit()
    assert intake_result.items[0].result == "completed"
    db.refresh(open_item)
    assert open_item.done is True


def test_tracking_transition_locks_children_in_global_order(db: Session) -> None:
    ingredient = db.get(Ingredient, "ingredient-pork")
    assert ingredient is not None
    db.add(
        ShoppingListItem(
            id="shop-order-1",
            family_id="family-1",
            ingredient_id=ingredient.id,
            food_id=None,
            title=ingredient.name,
            quantity=Decimal("300"),
            unit="克",
            quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            display_label=None,
            reason="",
            done=False,
            created_by="user-1",
            updated_by="user-1",
        )
    )
    db.commit()

    locked_tables: list[str] = []
    original_scalar = db.scalar
    original_scalars = db.scalars

    def _record_if_for_update(statement: object) -> None:
        for_update = getattr(statement, "_for_update_arg", None)
        if for_update is None:
            return
        sql = str(statement).lower()
        for table in (
            "ingredients",
            "ingredient_inventory_states",
            "inventory_items",
            "shopping_list_items",
        ):
            if f"from {table}" in sql:
                locked_tables.append(table)
                break

    def _spy_scalar(statement: object, *args: object, **kwargs: object) -> object:
        _record_if_for_update(statement)
        return original_scalar(statement, *args, **kwargs)

    def _spy_scalars(statement: object, *args: object, **kwargs: object) -> object:
        _record_if_for_update(statement)
        return original_scalars(statement, *args, **kwargs)

    with (
        patch.object(db, "scalar", side_effect=_spy_scalar),
        patch.object(db, "scalars", side_effect=_spy_scalars),
    ):
        transition_ingredient_tracking_mode(
            db,
            family_id="family-1",
            user_id="user-1",
            ingredient_id=ingredient.id,
            request=IngredientTrackingModeTransitionRequest(
                expected_ingredient_row_version=ingredient.row_version,
                target_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                observed_batches=[],
                presence_resolution=PresenceTransitionResolution(
                    availability_level=InventoryAvailabilityLevel.ABSENT,
                    inventory_status=InventoryStatus.FRESH,
                ),
            ),
        )
    assert locked_tables == [
        "ingredients",
        "ingredient_inventory_states",
        "inventory_items",
        "shopping_list_items",
    ]


def test_recipe_write_kernel_locks_validates_before_mutating_and_supports_ai_pending_image_job(
    db: Session,
) -> None:
    created = create_recipe(
        db,
        family_id="family-1",
        user_id="user-1",
        payload=CreateRecipeRequest(
            title="红烧肉",
            servings=2,
            prep_minutes=45,
            difficulty=Difficulty.MEDIUM,
            ingredient_items=[
                RecipeIngredientIn(
                    ingredient_id="ingredient-pork",
                    ingredient_name="五花肉",
                    quantity=500,
                    unit="克",
                )
            ],
            steps=[RecipeStepIn(text="焯水后小火慢炖")],
            tips="少放糖",
            scene_tags=["家常菜"],
        ),
        source="rest",
    )
    plan_item = FoodPlanItem(
        id="plan-1",
        family_id="family-1",
        user_id="user-1",
        food_id=created.synced_food.id,
        plan_date=date(2026, 12, 2),
        meal_type=MealType.DINNER,
        note="",
        status="planned",
        created_by="user-1",
        updated_by="user-1",
    )
    db.add(plan_item)
    db.commit()

    # Invalid ingredient reference during update must fail BEFORE clearing existing children.
    with pytest.raises(RecipeIngredientReferenceError):
        update_recipe(
            db,
            family_id="family-1",
            user_id="user-1",
            recipe_id=created.recipe.id,
            payload=UpdateRecipeRequest(
                title="误改名",
                servings=2,
                prep_minutes=45,
                difficulty=Difficulty.MEDIUM,
                ingredient_items=[
                    RecipeIngredientIn(
                        ingredient_id="ingredient-missing",
                        ingredient_name="不存在食材",
                        quantity=100,
                        unit="克",
                    )
                ],
                steps=[RecipeStepIn(text="新步骤")],
            ),
            source="rest",
        )
    db.rollback()
    persisted = db.get(Recipe, created.recipe.id)
    assert persisted is not None
    assert persisted.title == "红烧肉"
    assert len(persisted.ingredient_items) == 1
    assert len(persisted.steps) == 1

    # AI update supports pending_image_job_id (and binds generated image to both recipe and food),
    # and renaming enqueues meal_plan reindex.
    job = _create_succeeded_image_job(
        db,
        family_id="family-1",
        user_id="user-1",
        entity_type="recipe",
        job_id="img-job-recipe-1",
        media_id="media-recipe-1",
    )
    db.commit()

    updated = execute_recipe_draft(
        db,
        family_id="family-1",
        user_id="user-1",
        payload={
            "action": "update",
            "targetId": persisted.id,
            "baseUpdatedAt": persisted.updated_at.replace(tzinfo=timezone.utc).isoformat(),
            "payload": {
                "title": "秘制红烧肉",
                "servings": 3,
                "prep_minutes": 50,
                "difficulty": "medium",
                "ingredient_items": [
                    {
                        "ingredient_id": "ingredient-pork",
                        "ingredient_name": "五花肉",
                        "quantity": 600,
                        "unit": "克",
                    }
                ],
                "steps": [{"text": "炒糖色后炖煮"}],
                "tips": "收汁",
                "scene_tags": ["硬菜"],
                "media_ids": [],
                "pending_image_job_id": job.id,
            },
        },
        assert_updated_at_matches=assert_updated_at_matches,
    )
    db.commit()

    assert updated.title == "秘制红烧肉"
    db.refresh(job)
    assert job.target_entity_type == "recipe"
    assert job.target_entity_id == updated.id
    assert job.bind_status == "bound"

    food_images = list(
        db.scalars(
            select(MediaAsset).where(
                MediaAsset.family_id == "family-1",
                MediaAsset.entity_type == "food",
                MediaAsset.entity_id == created.synced_food.id,
            )
        )
    )
    assert len(food_images) == 1

    meal_plan_jobs = list(
        db.scalars(
            select(SearchIndexJob).where(
                SearchIndexJob.family_id == "family-1",
                SearchIndexJob.entity_type == "meal_plan",
                SearchIndexJob.entity_id == plan_item.id,
            )
        )
    )
    assert len(meal_plan_jobs) >= 1


def test_ai_ingredient_update_locks_supports_pending_image_job_and_rejects_invalid_cases(
    db: Session,
) -> None:
    ingredient = db.get(Ingredient, "ingredient-pork")
    assert ingredient is not None
    job = _create_succeeded_image_job(
        db,
        family_id="family-1",
        user_id="user-1",
        entity_type="ingredient",
        job_id="img-job-ing-1",
        media_id="media-ing-1",
    )
    db.commit()

    base_updated_at = ingredient.updated_at.replace(tzinfo=timezone.utc).isoformat()
    base_payload = {
        "name": "精品五花肉",
        "category": "肉禽",
        "default_unit": "克",
        "unit_conversions": [{"unit": "斤", "ratio_to_default": 500}],
        "quantity_tracking_mode": "track_quantity",
        "default_storage": "冷藏",
        "default_expiry_mode": "days",
        "default_expiry_days": 3,
        "default_low_stock_threshold": 200,
        "notes": "带皮",
        "media_ids": [],
        "pending_image_job_id": job.id,
    }

    # Stale timestamp fails with AIConflictError.
    with pytest.raises(AIConflictError):
        execute_ingredient_profile_draft(
            db,
            family_id="family-1",
            user_id="user-1",
            payload={
                "action": "update",
                "targetId": ingredient.id,
                "baseUpdatedAt": datetime(2020, 1, 1, tzinfo=timezone.utc).isoformat(),
                "payload": base_payload,
            },
            assert_updated_at_matches=assert_updated_at_matches,
        )

    # Direct tracking mode change fails with ValueError.
    with pytest.raises(ValueError, match="跟踪模式切换"):
        execute_ingredient_profile_draft(
            db,
            family_id="family-1",
            user_id="user-1",
            payload={
                "action": "update",
                "targetId": ingredient.id,
                "baseUpdatedAt": base_updated_at,
                "payload": {
                    **base_payload,
                    "quantity_tracking_mode": "not_track_quantity",
                    "pending_image_job_id": None,
                },
            },
            assert_updated_at_matches=assert_updated_at_matches,
        )

    # Missing pending_image_job_id fails cleanly with ValueError.
    with pytest.raises(ValueError, match="not found"):
        execute_ingredient_profile_draft(
            db,
            family_id="family-1",
            user_id="user-1",
            payload={
                "action": "update",
                "targetId": ingredient.id,
                "baseUpdatedAt": base_updated_at,
                "payload": {
                    **base_payload,
                    "pending_image_job_id": "img-job-missing",
                },
            },
            assert_updated_at_matches=assert_updated_at_matches,
        )
    db.rollback()

    # Valid AI update binds pending_image_job_id and persists updated fields.
    updated = execute_ingredient_profile_draft(
        db,
        family_id="family-1",
        user_id="user-1",
        payload={
            "action": "update",
            "targetId": ingredient.id,
            "baseUpdatedAt": base_updated_at,
            "payload": base_payload,
        },
        assert_updated_at_matches=assert_updated_at_matches,
    )
    db.commit()

    assert isinstance(updated, Ingredient)
    assert updated.name == "精品五花肉"
    db.refresh(job)
    assert job.target_entity_type == "ingredient"
    assert job.target_entity_id == updated.id
    assert job.bind_status == "bound"
