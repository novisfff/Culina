from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.deps import get_current_auth
from app.core.enums import (
    ActivityAction,
    Difficulty,
    FoodType,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryOperationChangeType,
    InventoryOperationEntityType,
    InventoryOperationType,
    InventoryStatus,
    InventoryTargetType,
    MealType,
    MediaSource,
    MembershipStatus,
    UserRole,
)
from app.core.utils import utcnow
from app.db.session import get_db
from app.main import app as fastapi_app
from app.models.domain import (
    ActivityLog,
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
    RecipeCookLog,
    RecipeIngredient,
    SearchDocument,
    ShoppingListItem,
    User,
)
from app.models.family_model_settings import FamilyModelSearchProfileStatus, FamilySearchProfile
from app.services.inventory_operation_history import (
    InventoryOperationDisplaySummary,
    record_operation_line,
    revert_inventory_operation,
    snapshot_food_inventory,
    start_operation,
)
from app.services.search.vector_cleanup import cleanup_stale_vector_points
from app.services.search.vector_store import VectorPointPage


@pytest.fixture()
def deletion_env() -> Iterator[tuple[TestClient, sessionmaker[Session], dict[str, str]]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Family.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionLocal() as db:
        fam_a = Family(id="fam-del-a", name="删除测试家庭A")
        fam_b = Family(id="fam-del-b", name="删除测试家庭B")
        user_a = User(id="user-del-a", username="del_a", display_name="厨师A")
        user_b = User(id="user-del-b", username="del_b", display_name="厨师B")
        mem_a = Membership(
            id="mem-del-a",
            family_id=fam_a.id,
            user_id=user_a.id,
            role=UserRole.MEMBER,
            status=MembershipStatus.ACTIVE,
        )
        mem_b = Membership(
            id="mem-del-b",
            family_id=fam_b.id,
            user_id=user_b.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        db.add_all([fam_a, fam_b, user_a, user_b, mem_a, mem_b])
        db.commit()

    active_actor = {"user_id": "user-del-a", "membership_id": "mem-del-a"}

    def override_get_db() -> Iterator[Session]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_auth() -> tuple[User, Membership]:
        with SessionLocal() as db:
            u = db.get(User, active_actor["user_id"])
            m = db.get(Membership, active_actor["membership_id"])
            assert u is not None and m is not None
            return u, m

    fastapi_app.dependency_overrides[get_db] = override_get_db
    fastapi_app.dependency_overrides[get_current_auth] = override_auth
    try:
        yield TestClient(fastapi_app), SessionLocal, active_actor
    finally:
        fastapi_app.dependency_overrides.clear()
        engine.dispose()


def test_food_deletion_check_and_hard_delete_clean_and_archived(
    deletion_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, _ = deletion_env

    with SessionLocal() as db:
        food = Food(
            id="food-clean",
            family_id="fam-del-a",
            name="测试番茄酱",
            type=FoodType.READY_MADE.value,
            category="调味",
        )
        media = MediaAsset(
            id="photo-food-clean",
            family_id="fam-del-a",
            name="cover.jpg",
            url="/uploads/cover.jpg",
            file_path="fam-del-a/cover.jpg",
            source=MediaSource.UPLOAD,
            entity_type="food",
            entity_id=food.id,
        )
        done_shop = ShoppingListItem(
            id="shop-done-food",
            family_id="fam-del-a",
            title="测试番茄酱",
            food_id=food.id,
            quantity=Decimal("1"),
            unit="瓶",
            done=True,
        )
        doc = SearchDocument(
            id="sdoc-food-clean",
            family_id="fam-del-a",
            entity_type="food",
            entity_id=food.id,
            title_text="测试番茄酱",
            content_hash="abc",
            document_builder_version="v1",
        )
        other_food = Food(
            id="food-other-fam",
            family_id="fam-del-b",
            name="隔壁家庭食物",
            type=FoodType.READY_MADE.value,
        )
        db.add_all([food, media, done_shop, doc, other_food])
        db.commit()

    # Cross-family isolation returns 404
    assert client.get("/api/foods/food-other-fam/deletion-check").status_code == 404
    assert client.delete("/api/foods/food-other-fam?expected_row_version=1").status_code == 404

    # Clean food check recommends hard_delete even with completed shopping item
    check = client.get("/api/foods/food-clean/deletion-check")
    assert check.status_code == 200
    body = check.json()
    assert body["can_hard_delete"] is True
    assert body["can_archive"] is True
    assert body["recommended_action"] == "hard_delete"
    assert body["history_references"]["completed_shopping_count"] == 1

    # Stale row_version -> 409
    stale = client.delete("/api/foods/food-clean?expected_row_version=99")
    assert stale.status_code == 409

    # Valid delete -> 204, unbinds media, detaches completed shopping, deletes search doc, logs activity
    deleted = client.delete("/api/foods/food-clean?expected_row_version=1")
    assert deleted.status_code == 204

    with SessionLocal() as db:
        assert db.get(Food, "food-clean") is None
        detached_media = db.get(MediaAsset, "photo-food-clean")
        assert detached_media is not None
        assert detached_media.entity_type is None
        assert detached_media.entity_id is None
        assert detached_media.detached_at is not None
        kept_shop = db.get(ShoppingListItem, "shop-done-food")
        assert kept_shop is not None
        assert kept_shop.food_id is None
        assert db.get(SearchDocument, "sdoc-food-clean") is None
        act = db.scalar(
            select(ActivityLog).where(
                ActivityLog.family_id == "fam-del-a",
                ActivityLog.entity_type == "Food",
                ActivityLog.entity_id == "food-clean",
                ActivityLog.action == ActivityAction.DELETE,
            )
        )
        assert act is not None


def test_food_deletion_guards_history_active_stock_and_synced_recipe(
    deletion_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, _ = deletion_env

    with SessionLocal() as db:
        food_with_meal = Food(
            id="food-meal",
            family_id="fam-del-a",
            name="烤鸡翅",
            type=FoodType.READY_MADE.value,
        )
        meal = MealLog(
            id="meal-1",
            family_id="fam-del-a",
            date=date.today(),
            meal_type=MealType.DINNER,
        )
        entry = MealLogFood(
            id="mlf-1",
            meal_log_id=meal.id,
            food_id=food_with_meal.id,
            servings=Decimal("1"),
        )
        food_with_stock = Food(
            id="food-stock",
            family_id="fam-del-a",
            name="冷萃咖啡",
            type=FoodType.READY_MADE.value,
            default_unit="瓶",
        )
        batch = InventoryItem(
            id="inv-food-1",
            family_id="fam-del-a",
            target_type=InventoryTargetType.FOOD.value,
            food_id=food_with_stock.id,
            quantity=Decimal("2"),
            unit="瓶",
            status=InventoryStatus.FRESH,
            purchase_date=date.today(),
        )
        open_shop = ShoppingListItem(
            id="shop-open-food",
            family_id="fam-del-a",
            title="冷萃咖啡",
            food_id=food_with_stock.id,
            quantity=Decimal("1"),
            unit="瓶",
            done=False,
        )
        recipe = Recipe(
            id="recipe-sync",
            family_id="fam-del-a",
            title="番茄炒蛋",
            servings=2,
            prep_minutes=15,
            difficulty=Difficulty.EASY,
        )
        synced_food = Food(
            id="food-sync",
            family_id="fam-del-a",
            name="番茄炒蛋",
            type=FoodType.SELF_MADE.value,
            recipe_id=recipe.id,
        )
        db.add_all([food_with_meal, meal, entry, food_with_stock, batch, open_shop, recipe, synced_food])
        db.commit()

    # History -> archive recommended; DELETE returns 409 food_has_history
    r_hist = client.get("/api/foods/food-meal/deletion-check")
    assert r_hist.status_code == 200
    assert r_hist.json()["recommended_action"] == "archive"
    assert r_hist.json()["can_hard_delete"] is False
    assert r_hist.json()["can_archive"] is True
    assert r_hist.json()["history_references"]["meal_log_count"] == 1
    d_hist = client.delete("/api/foods/food-meal?expected_row_version=1")
    assert d_hist.status_code == 409
    assert d_hist.json()["detail"]["code"] == "food_has_history"

    # Active stock & open shopping -> blocked
    r_block = client.get("/api/foods/food-stock/deletion-check")
    assert r_block.status_code == 200
    assert r_block.json()["recommended_action"] == "blocked"
    assert r_block.json()["active_blockers"]["active_inventory_count"] == 1
    assert r_block.json()["active_blockers"]["open_shopping_count"] == 1
    d_block = client.delete("/api/foods/food-stock?expected_row_version=1")
    assert d_block.status_code == 409
    assert d_block.json()["detail"]["code"] == "food_has_active_inventory"

    # Synced self-made food -> check delegates to recipe, DELETE food returns synced_food_managed_by_recipe
    r_sync = client.get("/api/foods/food-sync/deletion-check")
    assert r_sync.status_code == 200
    assert r_sync.json()["managed_by_recipe_id"] == "recipe-sync"
    assert r_sync.json()["managed_recipe_row_version"] == 1
    assert r_sync.json()["recommended_action"] == "hard_delete"
    d_sync = client.delete("/api/foods/food-sync?expected_row_version=1")
    assert d_sync.status_code == 409
    assert d_sync.json()["detail"]["code"] == "synced_food_managed_by_recipe"

    # Deleting via recipe endpoint succeeds and removes both recipe and synced food
    d_rec = client.delete("/api/recipes/recipe-sync?expected_row_version=1")
    assert d_rec.status_code == 204
    with SessionLocal() as db:
        assert db.get(Recipe, "recipe-sync") is None
        assert db.get(Food, "food-sync") is None


def test_recipe_deletion_guard_blocks_active_inventory_and_open_shopping(
    deletion_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, _ = deletion_env

    with SessionLocal() as db:
        rec = Recipe(
            id="rec-stock",
            family_id="fam-del-a",
            title="秘制卤牛肉",
            servings=2,
            prep_minutes=60,
            difficulty=Difficulty.MEDIUM,
        )
        food = Food(
            id="food-rec-stock",
            family_id="fam-del-a",
            name="秘制卤牛肉",
            type=FoodType.SELF_MADE.value,
            recipe_id=rec.id,
        )
        batch = InventoryItem(
            id="inv-rec-food",
            family_id="fam-del-a",
            target_type=InventoryTargetType.FOOD.value,
            food_id=food.id,
            quantity=Decimal("2"),
            unit="份",
            status=InventoryStatus.FRESH,
            purchase_date=date.today(),
        )
        db.add_all([rec, food, batch])
        db.commit()

    check = client.get("/api/recipes/rec-stock/deletion-check")
    assert check.status_code == 200
    assert check.json()["recommended_action"] == "blocked"
    assert check.json()["active_blockers"]["active_inventory_count"] == 1

    res = client.delete("/api/recipes/rec-stock?expected_row_version=1")
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "recipe_has_active_inventory"

    # Remove batch, add open shopping item -> still blocked with recipe_has_open_shopping
    with SessionLocal() as db:
        db.delete(db.get(InventoryItem, "inv-rec-food"))
        db.add(
            ShoppingListItem(
                id="shop-rec-open",
                family_id="fam-del-a",
                title="秘制卤牛肉",
                food_id="food-rec-stock",
                quantity=Decimal("1"),
                unit="份",
                done=False,
            )
        )
        db.commit()

    res2 = client.delete("/api/recipes/rec-stock?expected_row_version=1")
    assert res2.status_code == 409
    assert res2.json()["detail"]["code"] == "recipe_has_open_shopping"


def test_ingredient_deletion_check_and_hard_delete_guards(
    deletion_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, _ = deletion_env

    with SessionLocal() as db:
        ing_clean = Ingredient(
            id="ing-clean",
            family_id="fam-del-a",
            name="迷迭香",
            quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        )
        absent_state = IngredientInventoryState(
            id="state-absent",
            family_id="fam-del-a",
            ingredient_id=ing_clean.id,
            availability_level=InventoryAvailabilityLevel.ABSENT,
        )
        ing_media = MediaAsset(
            id="photo-ing-clean",
            family_id="fam-del-a",
            name="herb.jpg",
            url="/uploads/herb.jpg",
            file_path="fam-del-a/herb.jpg",
            source=MediaSource.UPLOAD,
            entity_type="ingredient",
            entity_id=ing_clean.id,
        )
        ing_in_recipe = Ingredient(id="ing-used", family_id="fam-del-a", name="有机鸡蛋")
        rec = Recipe(
            id="rec-egg",
            family_id="fam-del-a",
            title="炒蛋",
            servings=2,
            prep_minutes=10,
            difficulty=Difficulty.EASY,
        )
        rec_ing = RecipeIngredient(
            id="ri-1",
            recipe_id=rec.id,
            ingredient_id=ing_in_recipe.id,
            ingredient_name="有机鸡蛋",
            quantity=Decimal("2"),
            unit="个",
        )
        ing_present = Ingredient(
            id="ing-present",
            family_id="fam-del-a",
            name="盐",
            quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
        )
        present_state = IngredientInventoryState(
            id="state-present",
            family_id="fam-del-a",
            ingredient_id=ing_present.id,
            availability_level=InventoryAvailabilityLevel.SUFFICIENT,
        )
        db.add_all([ing_clean, absent_state, ing_media, ing_in_recipe, rec, rec_ing, ing_present, present_state])
        db.commit()

    # Clean ingredient with only absent state -> hard_delete
    c_clean = client.get("/api/ingredients/ing-clean/deletion-check")
    assert c_clean.status_code == 200
    assert c_clean.json()["recommended_action"] == "hard_delete"
    assert c_clean.json()["can_hard_delete"] is True

    d_clean = client.delete("/api/ingredients/ing-clean?expected_row_version=1")
    assert d_clean.status_code == 204
    with SessionLocal() as db:
        assert db.get(Ingredient, "ing-clean") is None
        assert db.get(IngredientInventoryState, "state-absent") is None
        media = db.get(MediaAsset, "photo-ing-clean")
        assert media is not None and media.detached_at is not None

    # Referenced by recipe -> recommends archive; DELETE returns 409 ingredient_in_use
    c_used = client.get("/api/ingredients/ing-used/deletion-check")
    assert c_used.status_code == 200
    assert c_used.json()["recommended_action"] == "archive"
    assert c_used.json()["history_references"]["recipe_count"] == 1
    d_used = client.delete("/api/ingredients/ing-used?expected_row_version=1")
    assert d_used.status_code == 409
    assert d_used.json()["detail"]["code"] == "ingredient_in_use"

    # Present non-tracked state -> blocked
    c_present = client.get("/api/ingredients/ing-present/deletion-check")
    assert c_present.status_code == 200
    assert c_present.json()["recommended_action"] == "blocked"
    assert c_present.json()["active_blockers"]["present_state"] is True
    d_present = client.delete("/api/ingredients/ing-present?expected_row_version=1")
    assert d_present.status_code == 409
    assert d_present.json()["detail"]["code"] == "ingredient_has_active_inventory"


def test_vector_cleanup_default_scopes_include_meal_plan(
    deletion_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, SessionLocal, _ = deletion_env
    captured_scopes: list[list[str]] = []

    class _StubVectorStore:
        def scroll_points(
            self,
            *,
            family_id: str,
            search_profile_id: str,
            scopes: list[str],
            limit: int,
            offset: object | None = None,
        ) -> VectorPointPage:
            captured_scopes.append(list(scopes))
            return VectorPointPage(points=[], next_page_offset=None)

        def delete_point(self, *, point_id: str) -> None:
            pass

    fake_profile = FamilySearchProfile(
        id="fsp-1",
        family_id="fam-del-a",
        provider_profile_id="prov-1",
        provider_profile_version_id="ver-1",
        adapter_kind="openai_compatible",
        embedding_model="text-embedding-3-small",
        dimensions=1536,
        distance="Cosine",
        document_builder_version="v1",
        index_identity_checksum="chk-1",
        qdrant_collection="culina_test_col",
        status=FamilyModelSearchProfileStatus.ACTIVE,
    )
    monkeypatch.setattr(
        "app.services.search.vector_cleanup._profiles_for_cleanup",
        lambda *_args, **_kwargs: [fake_profile],
    )

    with SessionLocal() as db:
        stats = cleanup_stale_vector_points(
            db,
            family_id="fam-del-a",
            vector_store=_StubVectorStore(),  # type: ignore[arg-type]
        )
        assert stats == {"scanned": 0, "deleted": 0, "failed": 0}
    assert captured_scopes == [["ingredient", "food", "recipe", "meal_plan"]]


def test_archived_entities_and_additional_409_guards_and_food_dispose_reason(
    deletion_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, _ = deletion_env
    now = utcnow()

    with SessionLocal() as db:
        # Archived clean food -> can hard delete
        food_arch_clean = Food(
            id="food-arch-clean",
            family_id="fam-del-a",
            name="已归档零食",
            type=FoodType.READY_MADE.value,
            archived_at=now,
        )
        # Food with planned item & food with cooked plan history & food with depleted inventory batch
        food_planned = Food(id="food-planned", family_id="fam-del-a", name="计划菜", type=FoodType.READY_MADE.value)
        plan_active = FoodPlanItem(
            id="plan-active-1",
            family_id="fam-del-a",
            food_id=food_planned.id,
            plan_date=date.today(),
            meal_type=MealType.LUNCH,
            status="planned",
        )
        food_cooked_plan = Food(id="food-cooked-plan", family_id="fam-del-a", name="历史计划菜", type=FoodType.READY_MADE.value)
        plan_cooked = FoodPlanItem(
            id="plan-cooked-1",
            family_id="fam-del-a",
            food_id=food_cooked_plan.id,
            plan_date=date.today(),
            meal_type=MealType.DINNER,
            status="cooked",
            completed_at=now,
        )
        food_depleted = Food(id="food-depleted", family_id="fam-del-a", name="吃光的零食", type=FoodType.READY_MADE.value)
        batch_depleted_food = InventoryItem(
            id="inv-food-depleted",
            family_id="fam-del-a",
            target_type=InventoryTargetType.FOOD.value,
            food_id=food_depleted.id,
            quantity=Decimal("1"),
            consumed_quantity=Decimal("1"),
            unit="袋",
            purchase_date=date.today(),
            storage_location="常温",
            status=InventoryStatus.FRESH,
        )
        # Food with active stock for dispose reason contract test
        food_stock = Food(
            id="food-stock-dispose",
            family_id="fam-del-a",
            name="酸奶",
            type=FoodType.READY_MADE.value,
            default_unit="杯",
        )
        batch_food_stock = InventoryItem(
            id="inv-food-stock-1",
            family_id="fam-del-a",
            target_type=InventoryTargetType.FOOD.value,
            food_id=food_stock.id,
            quantity=Decimal("2"),
            consumed_quantity=Decimal("0"),
            unit="杯",
            purchase_date=date.today(),
            storage_location="冷藏",
            status=InventoryStatus.FRESH,
        )

        # Ingredient with linked_food, open shopping, depleted batch, and archived clean ingredient
        ing_linked = Ingredient(id="ing-linked", family_id="fam-del-a", name="生牛奶")
        food_linking_ing = Food(
            id="food-links-ing",
            family_id="fam-del-a",
            name="鲜奶饮品",
            type=FoodType.READY_MADE.value,
            linked_ingredient_id=ing_linked.id,
        )
        ing_open_shop = Ingredient(id="ing-open-shop", family_id="fam-del-a", name="生菜")
        shop_open_ing = ShoppingListItem(
            id="shop-open-ing",
            family_id="fam-del-a",
            ingredient_id=ing_open_shop.id,
            title="生菜",
            quantity=Decimal("1"),
            unit="颗",
            done=False,
        )
        ing_depleted = Ingredient(id="ing-depleted", family_id="fam-del-a", name="番茄")
        batch_depleted_ing = InventoryItem(
            id="inv-ing-depleted",
            family_id="fam-del-a",
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ing_depleted.id,
            quantity=Decimal("2"),
            consumed_quantity=Decimal("2"),
            unit="个",
            purchase_date=date.today(),
            storage_location="冷藏",
            status=InventoryStatus.FRESH,
        )
        ing_arch_clean = Ingredient(
            id="ing-arch-clean",
            family_id="fam-del-a",
            name="已归档香料",
            archived_at=now,
        )
        db.add_all([
            food_arch_clean,
            food_planned,
            plan_active,
            food_cooked_plan,
            plan_cooked,
            food_depleted,
            batch_depleted_food,
            food_stock,
            batch_food_stock,
            ing_linked,
            food_linking_ing,
            ing_open_shop,
            shop_open_ing,
            ing_depleted,
            batch_depleted_ing,
            ing_arch_clean,
        ])
        db.commit()

    # Archived clean food & ingredient can be checked and hard-deleted
    assert client.get("/api/foods/food-arch-clean/deletion-check").json()["can_hard_delete"] is True
    assert client.delete("/api/foods/food-arch-clean?expected_row_version=1").status_code == 204
    assert client.get("/api/ingredients/ing-arch-clean/deletion-check").json()["can_hard_delete"] is True
    assert client.delete("/api/ingredients/ing-arch-clean?expected_row_version=1").status_code == 204

    # Food 409 guards: planned item, cooked plan history, depleted inventory batch
    r_planned = client.delete("/api/foods/food-planned?expected_row_version=1")
    assert r_planned.status_code == 409
    assert r_planned.json()["detail"]["code"] == "food_has_planned_items"

    r_cooked = client.delete("/api/foods/food-cooked-plan?expected_row_version=1")
    assert r_cooked.status_code == 409
    assert r_cooked.json()["detail"]["code"] == "food_has_history"

    r_food_dep = client.delete("/api/foods/food-depleted?expected_row_version=1")
    assert r_food_dep.status_code == 409
    assert r_food_dep.json()["detail"]["code"] == "food_has_history"

    # Ingredient 409 guards: linked food, open shopping, depleted inventory batch
    r_ing_linked = client.delete("/api/ingredients/ing-linked?expected_row_version=1")
    assert r_ing_linked.status_code == 409
    assert r_ing_linked.json()["detail"]["code"] == "ingredient_in_use"

    r_ing_shop = client.delete("/api/ingredients/ing-open-shop?expected_row_version=1")
    assert r_ing_shop.status_code == 409
    assert r_ing_shop.json()["detail"]["code"] == "ingredient_has_open_shopping"

    r_ing_dep = client.delete("/api/ingredients/ing-depleted?expected_row_version=1")
    assert r_ing_dep.status_code == 409
    assert r_ing_dep.json()["detail"]["code"] == "ingredient_in_use"

    # Food stock dispose contract: empty reason -> 400; non-empty reason -> 200
    r_empty_reason = client.post(
        "/api/foods/food-stock-dispose/stock/dispose",
        json={"expected_row_version": 1, "quantity": 1, "unit": "杯", "note": "仅传note无效"},
    )
    assert r_empty_reason.status_code == 400

    r_valid_reason = client.post(
        "/api/foods/food-stock-dispose/stock/dispose",
        json={"expected_row_version": 1, "quantity": 1, "unit": "杯", "reason": "开封久了"},
    )
    assert r_valid_reason.status_code == 200


def test_revert_create_food_operation_detaches_media_and_deletes_search_document(
    deletion_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    _, SessionLocal, _ = deletion_env
    now = utcnow()

    with SessionLocal() as db:
        food = Food(
            id="food-revert-created",
            family_id="fam-del-a",
            name="临时新建成品",
            type=FoodType.READY_MADE.value,
        )
        media = MediaAsset(
            id="media-revert-food",
            family_id="fam-del-a",
            name="tmp.jpg",
            url="/uploads/tmp.jpg",
            file_path="fam-del-a/tmp.jpg",
            source=MediaSource.UPLOAD,
            entity_type="food",
            entity_id=food.id,
        )
        doc = SearchDocument(
            id="doc-revert-food",
            family_id="fam-del-a",
            entity_type="food",
            entity_id=food.id,
            title_text="临时新建成品",
            content_hash="hash-rev-food",
            document_builder_version="v1",
        )
        db.add_all([food, media, doc])
        db.flush()

        operation = start_operation(
            db,
            family_id="fam-del-a",
            actor_id="user-del-a",
            operation_type=InventoryOperationType.SHOPPING_INTAKE,
            client_request_id="req-create-food-revert-1",
            request_hash="h-create-food",
            summary=InventoryOperationDisplaySummary(title="买菜入库", description="新建成品", completed_count=1),
        )
        record_operation_line(
            db,
            operation=operation,
            sequence=1,
            entity_type=InventoryOperationEntityType.FOOD,
            entity_id=food.id,
            change_type=InventoryOperationChangeType.CREATE,
            before_snapshot=None,
            after_snapshot=snapshot_food_inventory(food),
            before_row_version=None,
            after_row_version=food.row_version,
        )
        db.commit()

        revert_inventory_operation(
            db,
            family_id="fam-del-a",
            user_id="user-del-a",
            user_role=UserRole.MEMBER,
            operation_id=operation.id,
            now=now + timedelta(minutes=5),
        )
        db.commit()

    with SessionLocal() as db:
        assert db.get(Food, "food-revert-created") is None
        detached = db.get(MediaAsset, "media-revert-food")
        assert detached is not None
        assert detached.entity_type is None
        assert detached.entity_id is None
        assert detached.detached_at is not None
        assert db.get(SearchDocument, "doc-revert-food") is None
