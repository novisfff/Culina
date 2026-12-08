from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.pool import StaticPool

from app.services.ai_contracts.errors import AIConflictError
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
    IngredientPayloadRequest,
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
from app.schemas.shopping import UpdateShoppingListItemRequest
from app.services.ai_auto_execution.policies.shopping_safe_write import (
    ShoppingPolicyViolation,
    _load_server_targets,
    shopping_critical_requirements,
)
from app.services.ai_operations.ingredients import execute_ingredient_profile_draft
from app.services.ai_operations.recipes import execute_recipe_draft
from app.services.ai_operations.shopping import execute_shopping_list_draft
from app.services.ingredient_inventory_state import transition_ingredient_tracking_mode
from app.services.ingredient_writes import update_ingredient
from app.services.inventory_intake import apply_inventory_intake
from app.services.recipe_ingredient_refs import RecipeIngredientReferenceError
from app.services.recipe_writes import create_recipe, update_recipe
from app.services.shopping_writes import set_shopping_item_done, update_shopping_item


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
    shopping_lock_sql: list[str] = []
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
                if table == "shopping_list_items":
                    shopping_lock_sql.append(sql)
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
    assert len(shopping_lock_sql) == 1
    where_clause = shopping_lock_sql[0].split("where ", 1)[1]
    assert "shopping_list_items.id in" in where_clause
    assert "shopping_list_items.ingredient_id" not in where_clause
    assert "shopping_list_items.done" not in where_clause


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
                expected_row_version=created.recipe.row_version,
            ),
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
            "draftType": "recipe",
            "schemaVersion": "recipe_operation.v1",
            "action": "update",
            "targetId": persisted.id,
            "expectedRowVersion": persisted.row_version,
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
    )
    db.commit()

    assert updated.title == "秘制红烧肉"
    db.refresh(job)
    assert job.target_entity_type == "recipe"
    assert job.target_entity_id == updated.id
    assert job.bind_status == "bound"

    from app.repos.media import get_food_media_map

    direct_food_images = list(
        db.scalars(
            select(MediaAsset).where(
                MediaAsset.family_id == "family-1",
                MediaAsset.entity_type == "food",
                MediaAsset.entity_id == created.synced_food.id,
            )
        )
    )
    assert direct_food_images == []
    resolved_food_images = get_food_media_map(
        db,
        family_id="family-1",
        food_ids=[created.synced_food.id],
        foods=[created.synced_food],
    ).get(("food", created.synced_food.id), [])
    assert [asset.id for asset in resolved_food_images] == ["media-recipe-1"]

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

    expected_row_version = ingredient.row_version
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
                "draftType": "ingredient_profile",
                "schemaVersion": "ingredient_profile_operation.v1",
                "operations": [
                    {
                        "operationId": "op-stale",
                        "action": "update",
                        "targetId": ingredient.id,
                        "expectedRowVersion": expected_row_version + 99,
                        "payload": base_payload,
                    }
                ],
            },
        )

    # Direct tracking mode change fails with ValueError.
    with pytest.raises(ValueError, match="跟踪模式切换"):
        execute_ingredient_profile_draft(
            db,
            family_id="family-1",
            user_id="user-1",
            payload={
                "draftType": "ingredient_profile",
                "schemaVersion": "ingredient_profile_operation.v1",
                "operations": [
                    {
                        "operationId": "op-mode-change",
                        "action": "update",
                        "targetId": ingredient.id,
                        "expectedRowVersion": expected_row_version,
                        "payload": {
                            **base_payload,
                            "quantity_tracking_mode": "not_track_quantity",
                            "pending_image_job_id": None,
                        },
                    }
                ],
            },
        )

    # Missing pending_image_job_id fails cleanly with ValueError.
    with pytest.raises(ValueError, match="not found"):
        execute_ingredient_profile_draft(
            db,
            family_id="family-1",
            user_id="user-1",
            payload={
                "draftType": "ingredient_profile",
                "schemaVersion": "ingredient_profile_operation.v1",
                "operations": [
                    {
                        "operationId": "op-missing-job",
                        "action": "update",
                        "targetId": ingredient.id,
                        "expectedRowVersion": expected_row_version,
                        "payload": {
                            **base_payload,
                            "pending_image_job_id": "img-job-missing",
                        },
                    }
                ],
            },
        )
    db.rollback()

    # Valid AI update binds pending_image_job_id and persists updated fields.
    updated = execute_ingredient_profile_draft(
        db,
        family_id="family-1",
        user_id="user-1",
        payload={
            "draftType": "ingredient_profile",
            "schemaVersion": "ingredient_profile_operation.v1",
            "operations": [
                {
                    "operationId": "op-valid-update",
                    "action": "update",
                    "targetId": ingredient.id,
                    "expectedRowVersion": expected_row_version,
                    "payload": base_payload,
                }
            ],
        },
    )
    db.commit()

    assert isinstance(updated, Ingredient)
    assert updated.name == "精品五花肉"
    assert updated.row_version == 2
    db.refresh(job)
    assert job.target_entity_type == "ingredient"
    assert job.target_entity_id == updated.id
    assert job.bind_status == "bound"


@pytest.mark.parametrize(
    "module_name",
    [
        "app.services.recipe_writes",
        "app.services.ingredient_writes",
        "app.api.recipes",
        "app.api.ingredients",
    ],
)
def test_standalone_module_imports_have_no_circular_dependency(module_name: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, "-c", f"import {module_name}"],
        cwd=backend_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Importing {module_name} failed:\n{proc.stderr}"


def test_update_ingredient_replaces_uploaded_cover_with_ai_job_and_bumps_version_once(
    db: Session,
) -> None:
    ingredient = db.get(Ingredient, "ingredient-pork")
    assert ingredient is not None
    upload = MediaAsset(
        id="media-upload-pork",
        family_id="family-1",
        name="pork.jpg",
        url="/media/family-1/pork.jpg",
        file_path="family-1/pork.jpg",
        source=MediaSource.UPLOAD,
        alt="uploaded pork",
        entity_type="ingredient",
        entity_id=ingredient.id,
        created_by="user-1",
    )
    db.add(upload)
    job = _create_succeeded_image_job(
        db,
        family_id="family-1",
        user_id="user-1",
        entity_type="ingredient",
        job_id="img-job-replace-upload",
        media_id="media-ai-replace-upload",
    )
    db.commit()

    db.refresh(ingredient)
    before_version = ingredient.row_version
    before_updated_at = ingredient.updated_at.replace(tzinfo=timezone.utc)

    # Media-only update replacing an UPLOAD cover with an already-succeeded AI image job
    # must flush detachment first so late-bind succeeds (not skipped) and bumps row_version by +1.
    update_ingredient(
        db,
        family_id="family-1",
        user_id="user-1",
        ingredient_id=ingredient.id,
        payload=IngredientPayloadRequest(
            name=ingredient.name,
            category=ingredient.category,
            default_unit=ingredient.default_unit,
            unit_conversions=[{"unit": "斤", "ratio_to_default": 500}],
            quantity_tracking_mode=ingredient.quantity_tracking_mode,
            default_storage=ingredient.default_storage,
            default_expiry_mode=ingredient.default_expiry_mode,
            default_expiry_days=ingredient.default_expiry_days,
            default_low_stock_threshold=float(ingredient.default_low_stock_threshold or 200),
            notes=ingredient.notes,
            media_ids=[],
            pending_image_job_id=job.id,
        ),
        expected_row_version=before_version,
    )
    db.commit()

    db.refresh(ingredient)
    db.refresh(job)
    db.refresh(upload)
    ai_asset = db.get(MediaAsset, "media-ai-replace-upload")
    assert ai_asset is not None
    assert job.bind_status == "bound"
    assert upload.entity_id is None
    assert ai_asset.entity_type == "ingredient"
    assert ai_asset.entity_id == ingredient.id
    assert ingredient.row_version == before_version + 1
    assert ingredient.updated_at.replace(tzinfo=timezone.utc) > before_updated_at


def test_recipe_child_only_update_advances_updated_at_and_blocks_stale_ai_draft(
    db: Session,
) -> None:
    created = create_recipe(
        db,
        family_id="family-1",
        user_id="user-1",
        payload=CreateRecipeRequest(
            title="蒜苔炒肉",
            servings=2,
            prep_minutes=15,
            difficulty=Difficulty.EASY,
            ingredient_items=[
                RecipeIngredientIn(
                    ingredient_id="ingredient-pork",
                    ingredient_name="五花肉",
                    quantity=200,
                    unit="克",
                )
            ],
            steps=[RecipeStepIn(text="爆香蒜苔")],
            tips="",
            scene_tags=["快手菜"],
        ),
    )
    db.commit()
    db.refresh(created.recipe)
    before_updated_at = created.recipe.updated_at.replace(tzinfo=timezone.utc)
    stale_row_version = created.recipe.row_version

    # Change ONLY step text while keeping every scalar field identical.
    updated_result = update_recipe(
        db,
        family_id="family-1",
        user_id="user-1",
        recipe_id=created.recipe.id,
        payload=UpdateRecipeRequest(
            title="蒜苔炒肉",
            servings=2,
            prep_minutes=15,
            difficulty=Difficulty.EASY,
            ingredient_items=[
                RecipeIngredientIn(
                    ingredient_id="ingredient-pork",
                    ingredient_name="五花肉",
                    quantity=200,
                    unit="克",
                )
            ],
            steps=[RecipeStepIn(text="先煸出猪油再下蒜苔")],
            tips="",
            scene_tags=["快手菜"],
            expected_row_version=created.recipe.row_version,
        ),
    )
    db.commit()

    db.refresh(updated_result.recipe)
    assert updated_result.recipe.updated_at.replace(tzinfo=timezone.utc) > before_updated_at
    assert len(updated_result.normalized_ingredients) == 1

    with pytest.raises(AIConflictError):
        execute_recipe_draft(
            db,
            family_id="family-1",
            user_id="user-1",
            payload={
                "draftType": "recipe",
                "schemaVersion": "recipe_operation.v1",
                "action": "update",
                "targetId": created.recipe.id,
                "expectedRowVersion": stale_row_version,
                "payload": {
                    "title": "旧草稿覆盖",
                    "servings": 2,
                    "prep_minutes": 15,
                    "difficulty": "easy",
                    "ingredient_items": [
                        {
                            "ingredient_id": "ingredient-pork",
                            "ingredient_name": "五花肉",
                            "quantity": 200,
                            "unit": "克",
                        }
                    ],
                    "steps": [{"text": "旧步骤"}],
                },
            },
        )


def test_reopening_done_shopping_item_after_tracking_transition_resyncs_and_gates_auto_policy(
    db: Session,
) -> None:
    ingredient = db.get(Ingredient, "ingredient-pork")
    assert ingredient is not None

    # Switch to presence mode, create two completed presence shopping items with "份",
    # then transition back to exact mode (with confirm_absent=False creating an initial batch).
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
    db.flush()
    state = db.scalar(
        select(IngredientInventoryState).where(
            IngredientInventoryState.family_id == "family-1",
            IngredientInventoryState.ingredient_id == ingredient.id,
        )
    )
    assert state is not None
    done_via_rest = ShoppingListItem(
        id="shop-done-rest",
        family_id="family-1",
        ingredient_id=ingredient.id,
        food_id=None,
        title=ingredient.name,
        quantity=Decimal("1"),
        unit="份",
        quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        display_label="需要补充",
        reason="上次买完",
        done=True,
        created_by="user-1",
        updated_by="user-1",
    )
    done_via_ai = ShoppingListItem(
        id="shop-done-ai",
        family_id="family-1",
        ingredient_id=ingredient.id,
        food_id=None,
        title=ingredient.name,
        quantity=Decimal("1"),
        unit="份",
        quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        display_label="需要补充",
        reason="上次买完",
        done=True,
        created_by="user-1",
        updated_by="user-1",
    )
    open_presence_item = ShoppingListItem(
        id="shop-open-presence",
        family_id="family-1",
        ingredient_id=ingredient.id,
        food_id=None,
        title=ingredient.name,
        quantity=Decimal("1"),
        unit="份",
        quantity_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        display_label="需要补充",
        reason="待买",
        done=False,
        created_by="user-1",
        updated_by="user-1",
    )
    db.add_all([done_via_rest, done_via_ai, open_presence_item])
    db.commit()

    # Transition presence -> exact with confirm_absent=False (creates an initial batch too).
    transition_ingredient_tracking_mode(
        db,
        family_id="family-1",
        user_id="user-1",
        ingredient_id=ingredient.id,
        request=IngredientTrackingModeTransitionRequest(
            expected_ingredient_row_version=ingredient.row_version,
            expected_state_row_version=state.row_version,
            target_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
            exact_resolution=ExactTransitionResolution(
                confirm_absent=False,
                quantity=Decimal("400"),
                unit="克",
                inventory_status=InventoryStatus.FRESH,
                purchase_date=date(2026, 12, 1),
                storage_location="冷藏",
            ),
        ),
    )
    db.commit()

    db.refresh(open_presence_item)
    assert open_presence_item.quantity_mode is IngredientQuantityTrackingMode.TRACK_QUANTITY
    assert open_presence_item.unit == "克"
    assert open_presence_item.display_label is None

    # Positive control: an aligned completed shopping item passes _load_server_targets +
    # shopping_critical_requirements cleanly.
    aligned_done_item = ShoppingListItem(
        id="shop-done-aligned",
        family_id="family-1",
        ingredient_id=ingredient.id,
        food_id=None,
        title=ingredient.name,
        quantity=Decimal("200"),
        unit="克",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        display_label=None,
        reason="上次买完",
        done=True,
        created_by="user-1",
        updated_by="user-1",
    )
    db.add(aligned_done_item)
    db.commit()

    def _restore_payload(target: ShoppingListItem) -> dict[str, object]:
        return {
            "draftType": "shopping_list",
            "schemaVersion": "shopping_list_operation.v1",
            "sourceDraftId": None,
            "operations": [
                {
                    "operationId": "op-restore-1",
                    "action": "set_done",
                    "targetId": target.id,
                    "expectedRowVersion": target.row_version,
                    "before": {"done": True},
                    "payload": {"done": False, "reason": ""},
                }
            ],
        }

    aligned_payload = _restore_payload(aligned_done_item)
    aligned_targets = _load_server_targets(db, family_id="family-1", payload=aligned_payload)
    assert ingredient.id in aligned_targets.ingredients
    reqs = shopping_critical_requirements(aligned_payload, aligned_targets)
    assert len(reqs) == 3

    # Auto-execution policy must refuse mode-drifted set_done:false (degrading to manual confirmation).
    drifted_payload = _restore_payload(done_via_ai)
    drifted_targets = _load_server_targets(db, family_id="family-1", payload=drifted_payload)
    assert ingredient.id in drifted_targets.ingredients
    with pytest.raises(ShoppingPolicyViolation):
        shopping_critical_requirements(drifted_payload, drifted_targets)

    # Policy auto-execution TOCTOU guard: concurrency_strategy="idempotent_set" must reject a
    # mode-drifted set_done:false restore with AIConflictError rather than mutating fields silently.
    with pytest.raises(AIConflictError):
        execute_shopping_list_draft(
            db,
            family_id="family-1",
            user_id="user-1",
            payload=drifted_payload,
            concurrency_strategy="idempotent_set",
            revert_capture={},
        )
    db.rollback()

    # Manual-confirmation restore succeeds, resyncs mode/unit, and drops the lossy done-only
    # revert capture (revert_capture remains empty) so reverting cannot corrupt historical values.
    manual_revert_capture: dict[str, object] = {}
    execute_shopping_list_draft(
        db,
        family_id="family-1",
        user_id="user-1",
        payload=drifted_payload,
        concurrency_strategy="entity_version",
        revert_capture=manual_revert_capture,
    )
    assert manual_revert_capture == {}
    db.commit()
    db.refresh(done_via_ai)
    assert done_via_ai.done is False
    assert done_via_ai.quantity_mode is IngredientQuantityTrackingMode.TRACK_QUANTITY
    assert done_via_ai.display_label is None
    assert done_via_ai.unit == "克"
    assert done_via_ai.quantity == Decimal("1.00")

    # Reopening via REST done-only PATCH also resyncs mode & unit.
    reopened_rest = update_shopping_item(
        db,
        family_id="family-1",
        user_id="user-1",
        item_id=done_via_rest.id,
        payload=UpdateShoppingListItemRequest(
            done=False,
            expected_row_version=done_via_rest.row_version,
        ),
        expected_row_version=done_via_rest.row_version,
    )
    db.commit()

    assert reopened_rest.done is False
    assert reopened_rest.quantity_mode is IngredientQuantityTrackingMode.TRACK_QUANTITY
    assert reopened_rest.display_label is None
    assert reopened_rest.unit == "克"
    assert reopened_rest.quantity == Decimal("1.00")

    # Stocking in the reopened item succeeds cleanly without 422 incompatible_unit.
    intake = apply_inventory_intake(
        db,
        family_id="family-1",
        user_id="user-1",
        business_date=date(2026, 12, 1),
        request=InventoryIntakeRequest(
            client_request_id="intake-reopened-item-1",
            intake_date=date(2026, 12, 1),
            items=[
                InventoryIntakeItemRequest(
                    line_id="line-reopened",
                    source_kind="shopping_item",
                    action="stock_and_fulfill",
                    shopping_item_id=reopened_rest.id,
                    expected_shopping_item_row_version=reopened_rest.row_version,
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
    assert intake.items[0].result == "completed"


def test_ai_ingredient_draft_maps_stale_data_error_to_ai_conflict(db: Session) -> None:
    ingredient = db.get(Ingredient, "ingredient-pork")
    assert ingredient is not None
    expected_row_version = ingredient.row_version

    with patch(
        "app.services.ai_operations.ingredients.update_ingredient",
        side_effect=StaleDataError("stale row"),
    ):
        with pytest.raises(AIConflictError):
            execute_ingredient_profile_draft(
                db,
                family_id="family-1",
                user_id="user-1",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-stale-update",
                            "action": "update",
                            "targetId": ingredient.id,
                            "expectedRowVersion": expected_row_version,
                            "payload": {
                                "name": "五花肉",
                                "category": "肉禽",
                                "default_unit": "克",
                                "unit_conversions": [],
                                "quantity_tracking_mode": "track_quantity",
                                "default_storage": "冷藏",
                                "default_expiry_mode": "days",
                                "default_expiry_days": 3,
                                "default_low_stock_threshold": 200,
                                "notes": "",
                                "media_ids": [],
                            },
                        }
                    ],
                },
            )

    with patch(
        "app.services.ai_operations.ingredients.transition_ingredient_tracking_mode_and_reindex",
        side_effect=StaleDataError("stale row"),
    ):
        with pytest.raises(AIConflictError):
            execute_ingredient_profile_draft(
                db,
                family_id="family-1",
                user_id="user-1",
                payload={
                    "draftType": "ingredient_profile",
                    "schemaVersion": "ingredient_profile_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-stale-transition",
                            "action": "transition_tracking_mode",
                            "targetId": ingredient.id,
                            "expectedRowVersion": ingredient.row_version,
                            "payload": {
                                "expected_ingredient_row_version": ingredient.row_version,
                                "target_mode": "not_track_quantity",
                                "observed_batches": [],
                                "presence_resolution": {
                                    "availability_level": "absent",
                                    "inventory_status": "fresh",
                                },
                            },
                        }
                    ],
                },
            )


def test_tracking_transition_falls_back_to_locking_read_when_mysql_probe_unavailable(
    db: Session,
) -> None:
    ingredient = db.get(Ingredient, "ingredient-pork")
    assert ingredient is not None
    open_item = ShoppingListItem(
        id="shop-fallback-1",
        family_id="family-1",
        ingredient_id=ingredient.id,
        food_id=None,
        title=ingredient.name,
        quantity=Decimal("200"),
        unit="克",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        display_label=None,
        reason="",
        done=False,
        created_by="user-1",
        updated_by="user-1",
    )
    db.add(open_item)
    db.commit()

    with patch(
        "app.services.ingredient_inventory_state.probe_committed_mysql_ids",
        return_value=(False, []),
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
    db.commit()
    db.refresh(open_item)
    assert open_item.quantity_mode is IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY
    assert open_item.display_label == "需要补充"
