from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import subprocess
import sys

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.pool import StaticPool

from app.ai.images.jobs import attach_image_generation_job_to_entity
from app.ai.tools.base import ToolContext
from app.ai.tools.executor import ToolExecutor
from app.ai.tools.registry import build_workspace_tool_registry
from app.core.deps import get_current_auth
from app.core.enums import (
    Difficulty,
    FoodType,
    ImageGenerationMode,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryStatus,
    MealType,
    MediaSource,
    MembershipStatus,
    UserRole,
)
from app.db.session import get_db
from app.main import app as fastapi_app
from app.models.domain import (
    AIImageGenerationJob,
    Base,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    MealLog,
    MealLogFood,
    MediaAsset,
    Membership,
    Recipe,
    ShoppingListItem,
    User,
)
from app.schemas.recipes import (
    CreateRecipeRequest,
    RecipeIngredientIn,
    RecipeOut,
    RecipeStepIn,
    UpdateRecipeRequest,
)
from app.services.clock import today_for_family
from app.services.recipe_versions import (
    RECIPE_STALE_CODE,
    RecipeConflictError,
    bump_recipe_collection,
    recipe_conflict_detail,
    require_expected_recipe_version,
)
from app.services.recipe_writes import create_recipe, update_recipe
from app.services.serializers import serialize_recipe


BACKEND_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_PATH = BACKEND_ROOT / "alembic" / "versions" / "i2d3e4f5a6b7_add_recipe_row_version.py"


def _load_migration_module():
    spec = spec_from_file_location("add_recipe_row_version_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def session_factory() -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    with factory() as session:
        family = Family(id="family-06a", name="OCC 测试家庭")
        user = User(id="user-06a", username="occ-owner", display_name="主厨", is_active=True)
        member = User(id="user-06a-member", username="occ-member", display_name="家人", is_active=True)
        membership = Membership(
            id="member-06a-owner",
            family_id=family.id,
            user_id=user.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        session.add_all([family, user, member, membership])
        session.commit()
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture()
def db(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as session:
        yield session


def _seed_ingredient(
    db: Session,
    *,
    ingredient_id: str = "ing-06a-egg",
    name: str = "鸡蛋",
    mode: IngredientQuantityTrackingMode = IngredientQuantityTrackingMode.TRACK_QUANTITY,
    default_unit: str = "个",
    default_low_stock_threshold: Decimal | None = None,
) -> Ingredient:
    ingredient = Ingredient(
        id=ingredient_id,
        family_id="family-06a",
        name=name,
        category="蛋奶",
        default_unit=default_unit,
        unit_conversions=[],
        quantity_tracking_mode=mode,
        default_storage="冷藏",
        default_expiry_mode=IngredientExpiryMode.NONE,
        default_low_stock_threshold=default_low_stock_threshold,
        notes="",
        created_by="user-06a",
        updated_by="user-06a",
    )
    db.add(ingredient)
    db.flush()
    return ingredient


def _create_media_asset(
    db: Session,
    *,
    asset_id: str,
    source: MediaSource = MediaSource.UPLOAD,
    entity_type: str | None = None,
    entity_id: str | None = None,
) -> MediaAsset:
    asset = MediaAsset(
        id=asset_id,
        family_id="family-06a",
        name=f"{asset_id}.png",
        url=f"/api/media/{asset_id}",
        file_path=f"test/{asset_id}.png",
        source=source,
        alt="测试图片",
        entity_type=entity_type,
        entity_id=entity_id,
        created_by="user-06a",
    )
    db.add(asset)
    db.flush()
    return asset


def _create_succeeded_image_job(
    db: Session,
    *,
    job_id: str,
    generated_media_id: str,
    target_entity_type: str | None = None,
    target_entity_id: str | None = None,
) -> AIImageGenerationJob:
    job = AIImageGenerationJob(
        id=job_id,
        family_id="family-06a",
        user_id="user-06a-member",
        status="succeeded",
        bind_status="pending" if target_entity_id else "unbound",
        target_entity_type=target_entity_type,
        target_entity_id=target_entity_id,
        generated_media_id=generated_media_id,
        request_payload={"entity_type": "recipe", "mode": "text", "title": "番茄炒蛋"},
    )
    db.add(job)
    db.flush()
    return job


def _base_recipe_payload(
    *,
    title: str = "番茄炒蛋",
    ingredient_id: str = "ing-06a-egg",
    ingredient_name: str = "鸡蛋",
    quantity: float = 2,
    step_text: str = "打散鸡蛋下锅炒熟",
    media_ids: list[str] | None = None,
    pending_image_job_id: str | None = None,
) -> dict:
    return {
        "title": title,
        "servings": 2,
        "prep_minutes": 10,
        "difficulty": Difficulty.EASY,
        "ingredient_items": [
            RecipeIngredientIn(
                ingredient_id=ingredient_id,
                ingredient_name=ingredient_name,
                quantity=quantity,
                unit="个",
                note="",
            )
        ],
        "steps": [RecipeStepIn(text=step_text)],
        "tips": "火候不要太大",
        "scene_tags": ["快手"],
        "media_ids": list(media_ids or []),
        "pending_image_job_id": pending_image_job_id,
    }


def test_migration_i2d3e4f5a6b7_upgrade_and_downgrade_are_idempotent() -> None:
    migration = _load_migration_module()
    assert migration.revision == "i2d3e4f5a6b7"
    assert migration.down_revision == "h1c2d3e4f5a6"

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE recipes (
                    id VARCHAR(64) PRIMARY KEY,
                    family_id VARCHAR(64) NOT NULL,
                    title VARCHAR(120) NOT NULL
                )
                """
            )
        )
        conn.execute(
            sa.text("INSERT INTO recipes (id, family_id, title) VALUES ('r-1', 'f-1', '旧菜谱')")
        )

        context = MigrationContext.configure(conn)
        with Operations.context(context):
            migration.upgrade()
            # Idempotent re-run must succeed cleanly.
            migration.upgrade()

        columns = {col["name"] for col in sa.inspect(conn).get_columns("recipes")}
        assert "row_version" in columns
        row_version = conn.execute(
            sa.text("SELECT row_version FROM recipes WHERE id = 'r-1'")
        ).scalar_one()
        assert row_version == 1

        with Operations.context(context):
            migration.downgrade()
            # Idempotent downgrade re-run must succeed cleanly.
            migration.downgrade()

        columns_after_downgrade = {col["name"] for col in sa.inspect(conn).get_columns("recipes")}
        assert "row_version" not in columns_after_downgrade

        with Operations.context(context):
            migration.upgrade()

        columns_reupgraded = {col["name"] for col in sa.inspect(conn).get_columns("recipes")}
        assert "row_version" in columns_reupgraded
    engine.dispose()


def test_standalone_module_imports_have_no_circular_dependencies() -> None:
    for module_name in (
        "app.services.recipe_versions",
        "app.services.recipe_writes",
        "app.ai.images.jobs",
    ):
        proc = subprocess.run(
            [sys.executable, "-c", f"import {module_name}"],
            cwd=str(BACKEND_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Failed importing {module_name}: {proc.stderr}"


def test_bump_recipe_collection_and_version_conflict_semantics(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as db:
        egg = _seed_ingredient(db)
        created = create_recipe(
            db,
            family_id="family-06a",
            user_id="user-06a",
            payload=CreateRecipeRequest(**_base_recipe_payload(ingredient_id=egg.id)),
        )
        db.commit()
        recipe_id = created.recipe.id
        assert created.recipe.row_version == 1

    with session_factory() as db1, session_factory() as db2:
        r1 = db1.scalar(select(Recipe).where(Recipe.id == recipe_id))
        r2 = db2.scalar(select(Recipe).where(Recipe.id == recipe_id))
        assert r1 is not None and r2 is not None

        require_expected_recipe_version(r1, 1)
        with pytest.raises(RecipeConflictError) as exc_info:
            require_expected_recipe_version(r1, 99)
        detail = recipe_conflict_detail(exc_info.value)
        assert detail["code"] == RECIPE_STALE_CODE
        assert detail["expected_row_version"] == 99
        assert detail["current_row_version"] == 1
        assert detail["recipe_id"] == recipe_id

        # Direct bump advances exactly once (+1), never +2.
        bump_recipe_collection(r1, user_id="user-06a-member")
        db1.commit()
        db1.refresh(r1)
        assert r1.row_version == 2
        assert r1.updated_by == "user-06a-member"

        # Stale concurrent session must fail with SQLAlchemy StaleDataError.
        r2.title = "并发覆盖"
        with pytest.raises(StaleDataError):
            db2.commit()
        db2.rollback()


def test_recipe_writes_advance_row_version_exactly_once_across_all_mutation_modes(
    db: Session,
) -> None:
    egg = _seed_ingredient(db)
    upload_1 = _create_media_asset(db, asset_id="photo-upload-1", source=MediaSource.UPLOAD)
    upload_2 = _create_media_asset(db, asset_id="photo-upload-2", source=MediaSource.UPLOAD)
    ai_create_img = _create_media_asset(db, asset_id="photo-ai-create", source=MediaSource.AI)
    ai_create_job = _create_succeeded_image_job(
        db,
        job_id="job-create-recipe",
        generated_media_id=ai_create_img.id,
    )

    # 1. Create with succeeded AI image job -> binds image, stays at row_version == 1 (bump_parent=False).
    created = create_recipe(
        db,
        family_id="family-06a",
        user_id="user-06a",
        payload=CreateRecipeRequest(
            **_base_recipe_payload(
                ingredient_id=egg.id,
                pending_image_job_id=ai_create_job.id,
            )
        ),
    )
    db.commit()
    recipe = created.recipe
    assert recipe.row_version == 1
    assert ai_create_job.bind_status == "bound"
    assert ai_create_img.entity_type == "recipe"
    assert ai_create_img.entity_id == recipe.id

    # 2. Scalar edit -> row_version == 2.
    updated_scalar = update_recipe(
        db,
        family_id="family-06a",
        user_id="user-06a",
        recipe_id=recipe.id,
        payload=UpdateRecipeRequest(
            **_base_recipe_payload(
                title="嫩滑番茄炒蛋",
                ingredient_id=egg.id,
            )
        ),
    )
    db.commit()
    assert updated_scalar.recipe.row_version == 2

    # 3. Child-only edit (identical scalar fields, changed step + ingredient quantity) -> row_version == 3.
    updated_child = update_recipe(
        db,
        family_id="family-06a",
        user_id="user-06a",
        recipe_id=recipe.id,
        payload=UpdateRecipeRequest(
            **_base_recipe_payload(
                title="嫩滑番茄炒蛋",
                ingredient_id=egg.id,
                quantity=3,
                step_text="先炒蛋盛出再炒番茄",
            )
        ),
    )
    db.commit()
    assert updated_child.recipe.row_version == 3

    # 4. Media-only edit (identical scalar & children, attached upload_1) -> row_version == 4.
    updated_media = update_recipe(
        db,
        family_id="family-06a",
        user_id="user-06a",
        recipe_id=recipe.id,
        payload=UpdateRecipeRequest(
            **_base_recipe_payload(
                title="嫩滑番茄炒蛋",
                ingredient_id=egg.id,
                quantity=3,
                step_text="先炒蛋盛出再炒番茄",
                media_ids=[upload_1.id],
            )
        ),
    )
    db.commit()
    assert updated_media.recipe.row_version == 4

    # 5. Update with succeeded pending_image_job_id replacing upload_1 -> binds AI image, single bump to 5.
    ai_update_img = _create_media_asset(db, asset_id="photo-ai-update", source=MediaSource.AI)
    ai_update_job = _create_succeeded_image_job(
        db,
        job_id="job-update-recipe",
        generated_media_id=ai_update_img.id,
    )
    updated_with_job = update_recipe(
        db,
        family_id="family-06a",
        user_id="user-06a",
        recipe_id=recipe.id,
        payload=UpdateRecipeRequest(
            **_base_recipe_payload(
                title="嫩滑番茄炒蛋",
                ingredient_id=egg.id,
                quantity=3,
                step_text="先炒蛋盛出再炒番茄",
                media_ids=[],
                pending_image_job_id=ai_update_job.id,
            )
        ),
    )
    db.commit()
    assert updated_with_job.recipe.row_version == 5
    assert ai_update_job.bind_status == "bound"

    # 6. Create with BOTH uploaded media_ids and succeeded AI image job -> skips AI overwrite under autoflush=False.
    ai_skip_img = _create_media_asset(db, asset_id="photo-ai-skip", source=MediaSource.AI)
    ai_skip_job = _create_succeeded_image_job(
        db,
        job_id="job-create-skip",
        generated_media_id=ai_skip_img.id,
    )
    created_with_upload = create_recipe(
        db,
        family_id="family-06a",
        user_id="user-06a",
        payload=CreateRecipeRequest(
            **_base_recipe_payload(
                title="带实拍图菜谱",
                ingredient_id=egg.id,
                media_ids=[upload_2.id],
                pending_image_job_id=ai_skip_job.id,
            )
        ),
    )
    db.commit()
    assert created_with_upload.recipe.row_version == 1
    assert ai_skip_job.bind_status == "skipped"
    assert ai_skip_img.entity_id is None


def test_standalone_recipe_image_bind_bumps_once_and_skips_without_bump(db: Session) -> None:
    egg = _seed_ingredient(db)
    created = create_recipe(
        db,
        family_id="family-06a",
        user_id="user-06a",
        payload=CreateRecipeRequest(**_base_recipe_payload(ingredient_id=egg.id)),
    )
    db.commit()
    recipe = created.recipe
    assert recipe.row_version == 1

    # Standalone late bind (bump_parent=True default) bumps Recipe.row_version by exactly +1.
    ai_img = _create_media_asset(db, asset_id="photo-ai-bg", source=MediaSource.AI)
    ai_job = _create_succeeded_image_job(
        db,
        job_id="job-bg-bind",
        generated_media_id=ai_img.id,
    )
    attach_image_generation_job_to_entity(
        db,
        family_id="family-06a",
        job_id=ai_job.id,
        entity_type="recipe",
        entity_id=recipe.id,
        bump_parent=True,
    )
    db.commit()
    db.refresh(recipe)
    assert ai_job.bind_status == "bound"
    assert recipe.row_version == 2
    assert recipe.updated_by == "user-06a-member"

    # Once a user uploads a real photo, subsequent late bind skips AND must not bump row_version.
    user_photo = _create_media_asset(
        db,
        asset_id="photo-user-real",
        source=MediaSource.UPLOAD,
        entity_type="recipe",
        entity_id=recipe.id,
    )
    ai_img_2 = _create_media_asset(db, asset_id="photo-ai-bg-2", source=MediaSource.AI)
    ai_job_2 = _create_succeeded_image_job(
        db,
        job_id="job-bg-skip",
        generated_media_id=ai_img_2.id,
    )
    db.commit()
    assert user_photo.entity_id == recipe.id

    attach_image_generation_job_to_entity(
        db,
        family_id="family-06a",
        job_id=ai_job_2.id,
        entity_type="recipe",
        entity_id=recipe.id,
        bump_parent=True,
    )
    db.commit()
    db.refresh(recipe)
    assert ai_job_2.bind_status == "skipped"
    assert recipe.row_version == 2


def test_rest_recipe_endpoints_and_serializer_expose_row_version(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as db:
        egg = _seed_ingredient(db)
        user = db.scalar(select(User).where(User.id == "user-06a"))
        membership = db.scalar(select(Membership).where(Membership.id == "member-06a-owner"))
        assert user is not None and membership is not None
        db.commit()

    def _override_db():
        with session_factory() as session:
            yield session

    fastapi_app.dependency_overrides[get_db] = _override_db
    fastapi_app.dependency_overrides[get_current_auth] = lambda: (user, membership)
    try:
        client = TestClient(fastapi_app)
        create_resp = client.post(
            "/api/recipes",
            json={
                "title": "香煎鸡蛋",
                "servings": 1,
                "prep_minutes": 5,
                "difficulty": "easy",
                "ingredient_items": [
                    {
                        "ingredient_id": egg.id,
                        "ingredient_name": "鸡蛋",
                        "quantity": 2,
                        "unit": "个",
                        "note": "",
                    }
                ],
                "steps": [{"text": "小火煎至两面金黄"}],
                "tips": "",
                "scene_tags": ["快手"],
                "media_ids": [],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created_data = create_resp.json()
        assert created_data["row_version"] == 1
        recipe_id = created_data["id"]

        list_resp = client.get("/api/recipes")
        assert list_resp.status_code == 200
        assert any(item["id"] == recipe_id and item["row_version"] == 1 for item in list_resp.json())

        patch_resp = client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "title": "太阳蛋",
                "servings": 1,
                "prep_minutes": 5,
                "difficulty": "easy",
                "ingredient_items": [
                    {
                        "ingredient_id": egg.id,
                        "ingredient_name": "鸡蛋",
                        "quantity": 2,
                        "unit": "个",
                        "note": "",
                    }
                ],
                "steps": [{"text": "单面小火慢煎"}],
                "tips": "",
                "scene_tags": ["快手"],
                "media_ids": [],
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        assert patch_resp.json()["row_version"] == 2
    finally:
        fastapi_app.dependency_overrides.clear()

    with session_factory() as db:
        reloaded = db.scalar(select(Recipe).where(Recipe.id == recipe_id))
        assert reloaded is not None
        serialized = serialize_recipe(reloaded, {})
        assert serialized["row_version"] == 2
        validated = RecipeOut.model_validate(serialized)
        assert validated.row_version == 2


def test_all_ai_read_tools_expose_integer_row_version_and_validate_schemas(db: Session) -> None:
    today = today_for_family("family-06a")
    egg = _seed_ingredient(
        db,
        ingredient_id="ing-06a-track",
        name="鸡蛋",
        mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        default_unit="个",
        default_low_stock_threshold=Decimal("6"),
    )
    salt = _seed_ingredient(
        db,
        ingredient_id="ing-06a-presence",
        name="食盐",
        mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        default_unit="袋",
    )
    depleted_milk = _seed_ingredient(
        db,
        ingredient_id="ing-06a-depleted",
        name="牛奶",
        mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        default_unit="盒",
        default_low_stock_threshold=Decimal("2"),
    )

    expiring_batch = InventoryItem(
        id="inv-06a-expiring",
        family_id="family-06a",
        ingredient_id=egg.id,
        quantity=Decimal("4"),
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit="个",
        status=InventoryStatus.FRESH,
        purchase_date=today - timedelta(days=2),
        expiry_date=today + timedelta(days=2),
        storage_location="冷藏",
        low_stock_threshold=Decimal("5"),
        notes="",
        created_by="user-06a",
        updated_by="user-06a",
    )
    expired_batch = InventoryItem(
        id="inv-06a-expired",
        family_id="family-06a",
        ingredient_id=egg.id,
        quantity=Decimal("2"),
        consumed_quantity=Decimal("0"),
        disposed_quantity=Decimal("0"),
        unit="个",
        status=InventoryStatus.EXPIRING,
        purchase_date=today - timedelta(days=10),
        expiry_date=today - timedelta(days=1),
        storage_location="冷藏",
        notes="",
        created_by="user-06a",
        updated_by="user-06a",
    )
    presence_state = IngredientInventoryState(
        id="state-06a-salt",
        family_id="family-06a",
        ingredient_id=salt.id,
        availability_level=InventoryAvailabilityLevel.LOW,
        inventory_status=InventoryStatus.FRESH,
        purchase_date=today - timedelta(days=5),
        expiry_date=today + timedelta(days=3),
        storage_location="常温",
        notes="",
        created_by="user-06a",
        updated_by="user-06a",
    )
    ready_food = Food(
        id="food-06a-ready",
        family_id="family-06a",
        name="冷冻饺子",
        type=FoodType.READY_MADE,
        category="速食",
        stock_quantity=Decimal("2"),
        stock_unit="袋",
        expiry_date=today + timedelta(days=3),
        storage_location="冷冻",
        created_by="user-06a",
        updated_by="user-06a",
    )
    db.add_all([expiring_batch, expired_batch, presence_state, ready_food])
    db.flush()

    created = create_recipe(
        db,
        family_id="family-06a",
        user_id="user-06a",
        payload=CreateRecipeRequest(**_base_recipe_payload(ingredient_id=egg.id)),
    )
    recipe = created.recipe
    synced_food = created.synced_food

    plan_item = FoodPlanItem(
        id="plan-06a-1",
        family_id="family-06a",
        user_id="user-06a",
        food_id=synced_food.id,
        plan_date=today,
        meal_type=MealType.DINNER,
        note="今晚吃",
        status="planned",
        created_by="user-06a",
        updated_by="user-06a",
    )
    shopping_item = ShoppingListItem(
        id="shop-06a-1",
        family_id="family-06a",
        ingredient_id=egg.id,
        title="鸡蛋",
        quantity=Decimal("10"),
        unit="个",
        quantity_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
        reason="补货",
        done=False,
        created_by="user-06a",
        updated_by="user-06a",
    )
    meal_log = MealLog(
        id="meal-06a-1",
        family_id="family-06a",
        date=today,
        meal_type=MealType.LUNCH,
        notes="好吃",
        created_by="user-06a",
        updated_by="user-06a",
    )
    db.add_all([plan_item, shopping_item, meal_log])
    db.flush()
    db.add(
        MealLogFood(
            id="meal-food-06a-1",
            meal_log_id=meal_log.id,
            food_id=synced_food.id,
            servings=Decimal("1"),
        )
    )
    db.commit()

    # Bump a couple versions to confirm tools read real DB row_version rather than hardcoded 1.
    bump_recipe_collection(recipe, user_id="user-06a")
    synced_food.notes = "已修改"
    plan_item.note = "微调备注"
    shopping_item.reason = "急需补货"
    db.commit()

    executor = ToolExecutor(
        build_workspace_tool_registry(),
        ToolContext(
            db=db,
            family_id="family-06a",
            user_id="user-06a",
            conversation_id="conv-06a",
            run_id="run-06a",
        ),
    )

    # 1. food.search & food.read_by_id
    food_search_out = executor.call("food.search", {"ids": [synced_food.id]})
    assert food_search_out["items"][0]["rowVersion"] == int(synced_food.row_version) == 2
    food_read_out = executor.call("food.read_by_id", {"id": synced_food.id})
    assert food_read_out["item"]["rowVersion"] == int(synced_food.row_version) == 2

    # 2. ingredient.search & ingredient.read_by_id
    ing_search_out = executor.call("ingredient.search", {"ids": [egg.id]})
    assert ing_search_out["items"][0]["rowVersion"] == int(egg.row_version)
    ing_read_out = executor.call("ingredient.read_by_id", {"id": egg.id})
    assert ing_read_out["item"]["rowVersion"] == int(egg.row_version)

    # 3. meal_plan.read_existing & meal_plan.read_by_id
    plan_list_out = executor.call("meal_plan.read_existing", {"ids": [plan_item.id]})
    assert plan_list_out["items"][0]["rowVersion"] == int(plan_item.row_version) == 2
    plan_read_out = executor.call("meal_plan.read_by_id", {"id": plan_item.id})
    assert plan_read_out["item"]["rowVersion"] == int(plan_item.row_version) == 2

    # 4. recipe.search, recipe.read_by_id, recipe.preview_cook (with & without planItemId)
    recipe_search_out = executor.call("recipe.search", {"ids": [recipe.id]})
    assert recipe_search_out["items"][0]["rowVersion"] == int(recipe.row_version) == 2
    recipe_read_out = executor.call("recipe.read_by_id", {"id": recipe.id})
    assert recipe_read_out["item"]["rowVersion"] == int(recipe.row_version) == 2
    assert recipe_read_out["item"]["row_version"] == int(recipe.row_version) == 2
    assert recipe_read_out["item"]["linkedFoods"][0]["rowVersion"] == int(synced_food.row_version) == 2

    cook_preview_with_plan = executor.call(
        "recipe.preview_cook",
        {"recipeId": recipe.id, "servings": 2, "planItemId": plan_item.id},
    )
    assert cook_preview_with_plan["recipe"]["rowVersion"] == int(recipe.row_version) == 2
    assert cook_preview_with_plan["planItem"]["rowVersion"] == int(plan_item.row_version) == 2

    cook_preview_no_plan = executor.call(
        "recipe.preview_cook",
        {"recipeId": recipe.id, "servings": 2},
    )
    assert cook_preview_no_plan["recipe"]["rowVersion"] == int(recipe.row_version) == 2
    assert cook_preview_no_plan["planItem"] is None

    # 5. shopping.read_pending & shopping.read_by_id
    shop_list_out = executor.call("shopping.read_pending", {"ids": [shopping_item.id]})
    assert shop_list_out["items"][0]["rowVersion"] == int(shopping_item.row_version) == 2
    shop_read_out = executor.call("shopping.read_by_id", {"id": shopping_item.id})
    assert shop_read_out["item"]["rowVersion"] == int(shopping_item.row_version) == 2

    # 6. inventory read tools (available / expiring / expired / low_stock / summary)
    for tool_name, args in (
        ("inventory.read_available_items", {"limit": 20}),
        ("inventory.read_expiring_items", {"days": 7, "limit": 20}),
        ("inventory.read_expired_items", {"limit": 20}),
        ("inventory.read_low_stock_items", {"limit": 20}),
        ("inventory.read_summary", {"days": 7}),
    ):
        inv_out = executor.call(tool_name, args)
        assert inv_out["items"], f"{tool_name} expected non-empty items"
        for item in inv_out["items"]:
            assert isinstance(item["rowVersion"], int) and item["rowVersion"] >= 1
        assert depleted_milk.id is not None

    # 7. resolution tools
    ing_res_out = executor.call(
        "ingredient.resolve_candidates",
        {"items": [{"clientKey": "k1", "name": "鸡蛋"}]},
    )
    assert ing_res_out["results"][0]["candidates"][0]["rowVersion"] == int(egg.row_version)
    purchasable_res_out = executor.call(
        "purchasable.resolve_candidates",
        {"items": [{"clientKey": "k2", "name": "冷冻饺子"}]},
    )
    assert purchasable_res_out["results"][0]["candidates"][0]["rowVersion"] == int(ready_food.row_version)

    # 8. meal_log parity check
    meal_recent_out = executor.call("meal_log.read_recent", {"ids": [meal_log.id]})
    assert meal_recent_out["items"][0]["rowVersion"] == int(meal_log.row_version)
    meal_read_out = executor.call("meal_log.read_by_id", {"id": meal_log.id})
    assert meal_read_out["item"]["rowVersion"] == int(meal_log.row_version)
