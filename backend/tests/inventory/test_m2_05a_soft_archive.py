from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.tools.catalog.food import food_read_by_id, food_search
from app.ai.tools.catalog.ingredient import ingredient_read_by_id, ingredient_search
from app.ai.tools.catalog.recipe import recipe_read_by_id, recipe_search
from app.ai.tools.catalog.resolution import food_batch_resolve, ingredient_batch_resolve
from app.ai.tools.base import ToolContext
from app.core.deps import get_current_auth
from app.core.enums import (
    ActivityAction,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryStatus,
    InventoryTargetType,
    MealType,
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
    Membership,
    Recipe,
    RecipeCookLog,
    SearchDocument,
    SearchIndexJob,
    ShoppingListItem,
    User,
)
from app.services.search.jobs import (
    _search_document_deletion_is_fenced,
    _search_entity_exists_for_deletion,
    _upsert_entity_search_document,
)


@pytest.fixture()
def archive_env() -> Iterator[tuple[TestClient, sessionmaker[Session], dict[str, str]]]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base_metadata = Family.metadata
    Base_metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    with SessionLocal() as db:
        family = Family(id="fam-arch", name="归档测试家庭")
        user = User(id="user-arch", username="arch_owner", display_name="测试厨师")
        membership = Membership(
            id="mem-arch",
            family_id=family.id,
            user_id=user.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
        )
        db.add_all([family, user, membership])
        db.commit()

    def override_get_db() -> Iterator[Session]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def override_auth() -> tuple[User, Membership]:
        with SessionLocal() as db:
            u = db.get(User, "user-arch")
            m = db.get(Membership, "mem-arch")
            assert u is not None and m is not None
            return u, m

    fastapi_app.dependency_overrides[get_db] = override_get_db
    fastapi_app.dependency_overrides[get_current_auth] = override_auth
    try:
        yield TestClient(fastapi_app), SessionLocal, {"family_id": "fam-arch", "user_id": "user-arch"}
    finally:
        fastapi_app.dependency_overrides.clear()
        engine.dispose()


def _make_tool_context(db: Session, ids: dict[str, str]) -> ToolContext:
    return ToolContext(
        db=db,
        family_id=ids["family_id"],
        user_id=ids["user_id"],
        conversation_id="conv-arch",
        run_id="run-arch",
    )


def test_ingredient_soft_archive_guards_filtering_writes_and_restore(
    archive_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, ids = archive_env

    # 1. Create ingredient via API
    create_resp = client.post(
        "/api/ingredients",
        json={
            "name": "有机青菜",
            "category": "蔬菜",
            "default_unit": "把",
            "default_storage": "冷藏",
            "default_expiry_mode": "none",
            "notes": "",
            "media_ids": [],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    ing = create_resp.json()
    ing_id = ing["id"]
    rv = ing["row_version"]
    assert ing["archived_at"] is None

    # 2. Seed active inventory batch -> archive blocked with 409
    with SessionLocal() as db:
        batch = InventoryItem(
            id="inv-arch-1",
            family_id=ids["family_id"],
            target_type=InventoryTargetType.INGREDIENT.value,
            ingredient_id=ing_id,
            quantity=Decimal("2.00"),
            consumed_quantity=Decimal("0.00"),
            disposed_quantity=Decimal("0.00"),
            unit="把",
            status=InventoryStatus.FRESH,
            purchase_date=date.today(),
            storage_location="冷藏",
            notes="",
            low_stock_threshold=Decimal("0.00"),
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(batch)
        db.commit()

    blocked_stock = client.post(f"/api/ingredients/{ing_id}/archive", json={"expected_row_version": rv})
    assert blocked_stock.status_code == 409

    # Deplete batch so active stock is zero, then add open shopping item -> still blocked 409
    with SessionLocal() as db:
        row = db.get(InventoryItem, "inv-arch-1")
        assert row is not None
        row.consumed_quantity = Decimal("2.00")
        shop = ShoppingListItem(
            id="shop-arch-ing",
            family_id=ids["family_id"],
            ingredient_id=ing_id,
            title="有机青菜",
            quantity=Decimal("1.00"),
            unit="把",
            done=False,
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(shop)
        db.commit()

    blocked_shop = client.post(f"/api/ingredients/{ing_id}/archive", json={"expected_row_version": rv})
    assert blocked_shop.status_code == 409

    # Mark shopping item done, test stale row_version 409, then succeed
    with SessionLocal() as db:
        shop_row = db.get(ShoppingListItem, "shop-arch-ing")
        assert shop_row is not None
        shop_row.done = True
        db.commit()

    stale_resp = client.post(f"/api/ingredients/{ing_id}/archive", json={"expected_row_version": rv + 5})
    assert stale_resp.status_code == 409

    archive_resp = client.post(f"/api/ingredients/{ing_id}/archive", json={"expected_row_version": rv})
    assert archive_resp.status_code == 200, archive_resp.text
    archived = archive_resp.json()
    assert archived["archived_at"] is not None
    archived_rv = archived["row_version"]
    assert archived_rv > rv

    # 3. Verify ActivityAction.ARCHIVE recorded
    with SessionLocal() as db:
        act = db.scalar(
            select(ActivityLog)
            .where(ActivityLog.family_id == ids["family_id"], ActivityLog.entity_id == ing_id)
            .order_by(ActivityLog.created_at.desc())
        )
        assert act is not None
        assert act.action == ActivityAction.ARCHIVE

    # 4. Default lists, search, overview, and AI read tools hide archived ingredient; include_archived=true exposes it
    assert all(item["id"] != ing_id for item in client.get("/api/ingredients").json())
    assert any(item["id"] == ing_id for item in client.get("/api/ingredients?include_archived=true").json())
    assert any(
        item["id"] == ing_id
        for item in client.get("/api/ingredients?q=有机青菜&include_archived=true").json()
    )
    overview = client.get("/api/inventory/overview").json()
    assert all(item["source_id"] != ing_id for item in overview["items"])
    search_resp = client.get("/api/search", params={"q": "有机青菜", "scopes": ["ingredient"]}).json()
    assert all(item["entity_id"] != ing_id for item in search_resp["items"])

    with SessionLocal() as db:
        ctx = _make_tool_context(db, ids)
        assert all(item["id"] != ing_id for item in ingredient_search(ctx, {"query": "有机青菜"})["items"])
        assert ingredient_read_by_id(ctx, {"id": ing_id})["item"]["archived_at"] is not None
        resolved = ingredient_batch_resolve(ctx, {"names": ["有机青菜"]})
        assert resolved["results"][0]["status"] == "missing"

        # Archived entity must not be re-inserted into search_documents
        arch_job = SearchIndexJob(
            family_id=ids["family_id"],
            entity_type="ingredient",
            entity_id=ing_id,
            status="pending",
            vector_status="pending",
        )
        doc = _upsert_entity_search_document(db, job=arch_job)
        assert doc is None
        assert db.scalar(
            select(SearchDocument).where(
                SearchDocument.family_id == ids["family_id"],
                SearchDocument.entity_type == "ingredient",
                SearchDocument.entity_id == ing_id,
            )
        ) is None

    # 5. Write guards reject mutations targeting archived ingredient
    assert client.patch(
        f"/api/ingredients/{ing_id}",
        json={
            "name": "改名青菜",
            "category": "蔬菜",
            "default_unit": "把",
            "default_storage": "冷藏",
            "default_expiry_mode": "none",
            "notes": "",
            "media_ids": [],
            "expected_row_version": archived_rv,
        },
    ).status_code == 409
    assert client.post(
        "/api/inventory",
        json={
            "ingredient_id": ing_id,
            "quantity": 1,
            "unit": "把",
            "status": "fresh",
            "purchase_date": date.today().isoformat(),
            "storage_location": "冷藏",
            "notes": "",
        },
    ).status_code == 409
    assert client.post(
        "/api/shopping-list",
        json={
            "title": "有机青菜",
            "ingredient_id": ing_id,
            "quantity": 1,
            "unit": "把",
            "reason": "",
        },
    ).status_code == 409

    # 6. Restore ingredient -> clears archived_at, clears deletion fence, re-indexes & visible again
    restore_resp = client.post(f"/api/ingredients/{ing_id}/restore", json={"expected_row_version": archived_rv})
    assert restore_resp.status_code == 200, restore_resp.text
    restored = restore_resp.json()
    assert restored["archived_at"] is None
    assert restored["row_version"] > archived_rv
    assert any(item["id"] == ing_id for item in client.get("/api/ingredients").json())

    # Search upsert now succeeds after restore (deletion fence was cleared)
    with SessionLocal() as db:
        assert not _search_document_deletion_is_fenced(
            db,
            family_id=ids["family_id"],
            entity_type="ingredient",
            entity_id=ing_id,
        )
        restore_job = SearchIndexJob(
            family_id=ids["family_id"],
            entity_type="ingredient",
            entity_id=ing_id,
            status="pending",
            vector_status="pending",
        )
        assert _search_entity_exists_for_deletion(db, job=restore_job)
        doc = _upsert_entity_search_document(db, job=restore_job)
        assert doc is not None
        assert doc.entity_id == ing_id


def test_presence_ingredient_active_state_blocks_archive(
    archive_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, ids = archive_env
    with SessionLocal() as db:
        ing = Ingredient(
            id="ing-salt-pres",
            family_id=ids["family_id"],
            name="海盐",
            category="调料",
            default_unit="瓶",
            quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
            default_storage="常温",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        state = IngredientInventoryState(
            id="state-salt-pres",
            family_id=ids["family_id"],
            ingredient_id=ing.id,
            availability_level=InventoryAvailabilityLevel.SUFFICIENT,
            storage_location="常温",
            notes="",
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add_all([ing, state])
        db.commit()
        rv = ing.row_version

    # Active SUFFICIENT state blocks archive
    assert client.post(f"/api/ingredients/{ing.id}/archive", json={"expected_row_version": rv}).status_code == 409

    # ABSENT state allows archive
    with SessionLocal() as db:
        st = db.get(IngredientInventoryState, "state-salt-pres")
        assert st is not None
        st.availability_level = InventoryAvailabilityLevel.ABSENT
        db.commit()

    ok = client.post(f"/api/ingredients/{ing.id}/archive", json={"expected_row_version": rv})
    assert ok.status_code == 200
    assert ok.json()["archived_at"] is not None
    archived_ing_rv = ok.json()["row_version"]

    # Updating state for archived ingredient is rejected
    assert client.put(
        f"/api/inventory/states/{ing.id}",
        json={
            "expected_ingredient_row_version": archived_ing_rv,
            "availability_level": "sufficient",
            "inventory_status": "fresh",
            "storage_location": "常温",
            "notes": "",
        },
    ).status_code == 409


def test_food_and_recipe_soft_archive_sync_guards_and_history_preservation(
    archive_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    client, SessionLocal, ids = archive_env

    # 1. Create standalone takeout food + historical MealLog
    food_resp = client.post(
        "/api/foods",
        json={
            "name": "招牌烤鸭",
            "type": "takeout",
            "category": "烧腊",
            "suitable_meal_types": ["dinner"],
            "flavor_tags": [],
            "scene_tags": [],
            "media_ids": [],
        },
    )
    assert food_resp.status_code == 201, food_resp.text
    food_id = food_resp.json()["id"]
    food_rv = food_resp.json()["row_version"]

    # Add planned FoodPlanItem -> blocks archive with 409
    plan_resp = client.post(
        "/api/food-plan",
        json={
            "food_id": food_id,
            "plan_date": (date.today() + timedelta(days=1)).isoformat(),
            "meal_type": "dinner",
            "note": "",
        },
    )
    assert plan_resp.status_code == 201, plan_resp.text
    plan_id = plan_resp.json()["id"]
    plan_rv = plan_resp.json()["row_version"]

    assert client.post(f"/api/foods/{food_id}/archive", json={"expected_row_version": food_rv}).status_code == 409

    # Delete plan item & add historical meal log -> archive succeeds and meal log remains intact
    assert client.delete(
        f"/api/food-plan/{plan_id}",
        params={"expected_row_version": plan_rv},
    ).status_code == 204

    with SessionLocal() as db:
        meal = MealLog(
            id="meal-hist-food",
            family_id=ids["family_id"],
            date=date.today() - timedelta(days=1),
            meal_type=MealType.DINNER,
            participant_user_ids=[ids["user_id"]],
            notes="",
            mood="",
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(meal)
        db.flush()
        db.add(
            MealLogFood(
                id="mlf-hist-food",
                meal_log_id=meal.id,
                food_id=food_id,
                servings=Decimal("1.00"),
                note="",
            )
        )
        db.commit()

    arch_food = client.post(f"/api/foods/{food_id}/archive", json={"expected_row_version": food_rv})
    assert arch_food.status_code == 200, arch_food.text
    arch_food_rv = arch_food.json()["row_version"]
    assert arch_food.json()["archived_at"] is not None

    # Filtered from default foods, recommendations, search, AI tools; kept in include_archived=true & meal logs
    assert all(item["id"] != food_id for item in client.get("/api/foods").json())
    assert any(item["id"] == food_id for item in client.get("/api/foods?include_archived=true").json())
    recs = client.get("/api/foods/recommendations").json()
    assert all(item["food"]["id"] != food_id for item in recs["items"])
    meals = client.get("/api/meal-logs").json()
    assert any(
        any(entry["food_id"] == food_id for entry in m["food_entries"])
        for m in meals
    )
    with SessionLocal() as db:
        ctx = _make_tool_context(db, ids)
        assert all(item["id"] != food_id for item in food_search(ctx, {"query": "招牌烤鸭"})["items"])
        assert food_read_by_id(ctx, {"id": food_id})["item"]["archived_at"] is not None
        res = food_batch_resolve(ctx, {"names": ["招牌烤鸭"]})
        assert res["results"][0]["status"] == "missing"

    # Write guards reject archived food in food-plan, meal recording, and packaged-food shopping-list
    assert client.post(
        "/api/food-plan",
        json={"food_id": food_id, "plan_date": date.today().isoformat(), "meal_type": "dinner", "note": ""},
    ).status_code == 409
    assert client.post(
        "/api/meal-logs/record",
        json={
            "client_request_id": "req-archived-food-meal",
            "date": date.today().isoformat(),
            "meal_type": "dinner",
            "target": {"kind": "new"},
            "participant_user_ids": [ids["user_id"]],
            "entries": [{"food_id": food_id, "servings": 1}],
        },
    ).status_code == 409

    # Packaged food archived -> shopping-list rejects with 409
    pkg_food = client.post(
        "/api/foods",
        json={
            "name": "速冻饺子",
            "type": "packaged",
            "category": "速食",
            "default_unit": "袋",
            "suitable_meal_types": ["dinner"],
            "flavor_tags": [],
            "scene_tags": [],
            "media_ids": [],
        },
    ).json()
    assert client.post(
        f"/api/foods/{pkg_food['id']}/archive",
        json={"expected_row_version": pkg_food["row_version"]},
    ).status_code == 200
    assert client.post(
        "/api/shopping-list",
        json={"title": "速冻饺子", "food_id": pkg_food["id"], "quantity": 1, "unit": "袋", "reason": ""},
    ).status_code == 409

    # Restore food works
    restored_food = client.post(f"/api/foods/{food_id}/restore", json={"expected_row_version": arch_food_rv})
    assert restored_food.status_code == 200
    assert restored_food.json()["archived_at"] is None
    assert any(item["id"] == food_id for item in client.get("/api/foods").json())

    # 2. Recipe + synced selfMade Food atomic archive & restore
    egg_ing = client.post(
        "/api/ingredients",
        json={
            "name": "土鸡蛋",
            "category": "蛋奶",
            "default_unit": "个",
            "default_storage": "冷藏",
            "default_expiry_mode": "none",
            "notes": "",
            "media_ids": [],
        },
    )
    assert egg_ing.status_code == 201, egg_ing.text
    egg_ing_id = egg_ing.json()["id"]
    recipe_resp = client.post(
        "/api/recipes",
        json={
            "title": "番茄炒蛋",
            "servings": 2,
            "prep_minutes": 15,
            "difficulty": "easy",
            "tips": "",
            "scene_tags": ["家常菜"],
            "ingredient_items": [
                {"ingredient_id": egg_ing_id, "ingredient_name": "土鸡蛋", "quantity": 2, "unit": "个", "note": ""}
            ],
            "steps": [{"text": "翻炒出锅", "summary": "翻炒", "key_points": []}],
            "media_ids": [],
        },
    )
    assert recipe_resp.status_code == 201, recipe_resp.text
    recipe_id = recipe_resp.json()["id"]
    recipe_rv = recipe_resp.json()["row_version"]

    # Locate synced selfMade food
    foods_list = client.get("/api/foods").json()
    synced_food = next(f for f in foods_list if f.get("recipe_id") == recipe_id)
    synced_food_id = synced_food["id"]
    synced_food_rv = synced_food["row_version"]

    # Direct archive of synced selfMade Food MUST fail with 409
    direct_food_arch = client.post(
        f"/api/foods/{synced_food_id}/archive",
        json={"expected_row_version": synced_food_rv},
    )
    assert direct_food_arch.status_code == 409

    # Seed historical MealLog + RecipeCookLog so recipe_stats must preserve title even after archive
    with SessionLocal() as db:
        cook_meal = MealLog(
            id="meal-hist-rec",
            family_id=ids["family_id"],
            date=date.today() - timedelta(days=1),
            meal_type=MealType.DINNER,
            participant_user_ids=[ids["user_id"]],
            notes="",
            mood="",
            created_by=ids["user_id"],
            updated_by=ids["user_id"],
        )
        db.add(cook_meal)
        db.flush()
        db.add(
            MealLogFood(
                id="mlf-hist-rec",
                meal_log_id=cook_meal.id,
                food_id=synced_food_id,
                servings=Decimal("2.00"),
                note="",
            )
        )
        db.add(
            RecipeCookLog(
                id="cook-hist-rec",
                family_id=ids["family_id"],
                recipe_id=recipe_id,
                meal_log_id=cook_meal.id,
                cook_date=date.today() - timedelta(days=1),
                meal_type=MealType.DINNER,
                servings=Decimal("2.00"),
                result_note="",
                adjustments="",
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
        )
        db.commit()

    # Archive recipe -> atomically archives BOTH recipe AND synced selfMade food
    arch_rec = client.post(f"/api/recipes/{recipe_id}/archive", json={"expected_row_version": recipe_rv})
    assert arch_rec.status_code == 200, arch_rec.text
    arch_rec_data = arch_rec.json()
    assert arch_rec_data["archived_at"] is not None

    assert all(r["id"] != recipe_id for r in client.get("/api/recipes").json())
    assert any(r["id"] == recipe_id for r in client.get("/api/recipes?include_archived=true").json())
    assert all(f["id"] != synced_food_id for f in client.get("/api/foods").json())
    all_foods = client.get("/api/foods?include_archived=true").json()
    synced_after = next(f for f in all_foods if f["id"] == synced_food_id)
    assert synced_after["archived_at"] is not None

    # Recipe discovery & AI recipe tools hide archived recipe; recipe_stats preserves historical title
    disc = client.get("/api/recipes/discovery").json()
    for section in ("recommended", "ready", "quick", "missing"):
        assert recipe_id not in disc[section]["recipe_ids"]
    stats = client.get("/api/recipes/stats").json()
    assert any(item["recipe_id"] == recipe_id and item["recipe_title"] == "番茄炒蛋" for item in stats["frequent"])

    with SessionLocal() as db:
        ctx = _make_tool_context(db, ids)
        assert all(item["id"] != recipe_id for item in recipe_search(ctx, {"query": "番茄炒蛋"})["items"])
        assert recipe_read_by_id(ctx, {"id": recipe_id})["item"]["archived_at"] is not None

    # Write guard rejects cooking archived recipe
    cook_blocked = client.post(
        f"/api/recipes/{recipe_id}/cook",
        json={
            "servings": 2,
            "date": date.today().isoformat(),
            "meal_type": "dinner",
            "completion_request_id": "req-cook-archived",
            "expected_recipe_row_version": arch_rec_data["row_version"],
        },
    )
    assert cook_blocked.status_code == 409

    # Restore recipe -> atomically restores BOTH recipe AND synced selfMade food
    restored_rec = client.post(
        f"/api/recipes/{recipe_id}/restore",
        json={"expected_row_version": arch_rec_data["row_version"]},
    )
    assert restored_rec.status_code == 200, restored_rec.text
    assert restored_rec.json()["archived_at"] is None
    assert any(r["id"] == recipe_id for r in client.get("/api/recipes").json())
    assert any(f["id"] == synced_food_id and f["archived_at"] is None for f in client.get("/api/foods").json())


def test_r1_archive_write_revert_search_fence_and_precision_guards(
    archive_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    """Regression suite covering PR #191 Round 1 audit fixes."""
    client, SessionLocal, ids = archive_env

    # 1. Servings precision: 0.001 is rejected at API schema layer (422), never MySQL 3819
    food_ok = client.post(
        "/api/foods",
        json={
            "name": "测试牛肉面",
            "type": "takeout",
            "category": "面食",
            "suitable_meal_types": ["lunch"],
            "flavor_tags": [],
            "scene_tags": [],
            "media_ids": [],
        },
    ).json()
    bad_servings = client.post(
        "/api/meal-logs",
        json={
            "date": date.today().isoformat(),
            "meal_type": "lunch",
            "food_entries": [{"food_id": food_ok["id"], "servings": 0.001}],
        },
    )
    assert bad_servings.status_code == 422

    # 2. Historical meal created before archiving remains editable (rating/notes),
    # while creating a NEW meal or adding the archived food via composition returns 409.
    hist_meal = client.post(
        "/api/meal-logs",
        json={
            "date": date.today().isoformat(),
            "meal_type": "lunch",
            "food_entries": [{"food_id": food_ok["id"], "servings": 1}],
        },
    )
    assert hist_meal.status_code == 201, hist_meal.text
    hist_meal_data = hist_meal.json()
    assert "food_cover" in hist_meal_data["food_entries"][0]

    other_food = client.post(
        "/api/foods",
        json={
            "name": "酸辣粉",
            "type": "takeout",
            "category": "面食",
            "suitable_meal_types": ["lunch"],
            "flavor_tags": [],
            "scene_tags": [],
            "media_ids": [],
        },
    ).json()

    # Archive food_ok
    arch_resp = client.post(
        f"/api/foods/{food_ok['id']}/archive",
        json={"expected_row_version": food_ok["row_version"]},
    )
    assert arch_resp.status_code == 200

    # Updating notes/rating on existing historical meal with archived food succeeds
    patch_hist = client.patch(
        f"/api/meal-logs/{hist_meal_data['id']}",
        json={
            "expected_row_version": hist_meal_data["row_version"],
            "notes": "好吃的旧记录",
            "food_entry_ratings": [{"id": hist_meal_data["food_entries"][0]["id"], "rating": 4.5}],
        },
    )
    assert patch_hist.status_code == 200, patch_hist.text

    # Creating a new meal log with archived food returns 409 food_archived
    new_meal_blocked = client.post(
        "/api/meal-logs",
        json={
            "date": date.today().isoformat(),
            "meal_type": "dinner",
            "food_entries": [{"food_id": food_ok["id"], "servings": 1}],
        },
    )
    assert new_meal_blocked.status_code == 409

    # Adding archived food via PATCH /composition returns 409 food_archived
    other_meal = client.post(
        "/api/meal-logs",
        json={
            "date": date.today().isoformat(),
            "meal_type": "dinner",
            "food_entries": [{"food_id": other_food["id"], "servings": 1}],
        },
    ).json()
    comp_blocked = client.patch(
        f"/api/meal-logs/{other_meal['id']}/composition",
        json={
            "expected_row_version": other_meal["row_version"],
            "food_entries": [
                {"id": other_meal["food_entries"][0]["id"], "food_id": other_food["id"], "servings": 1},
                {"food_id": food_ok["id"], "servings": 1},
            ],
        },
    )
    assert comp_blocked.status_code == 409

    # 3. FoodPlanItem update cannot retarget to archived food
    plan_item = client.post(
        "/api/food-plan",
        json={
            "food_id": other_food["id"],
            "plan_date": (date.today() + timedelta(days=2)).isoformat(),
            "meal_type": "dinner",
            "note": "",
        },
    ).json()
    retarget_blocked = client.patch(
        f"/api/food-plan/{plan_item['id']}",
        json={
            "expected_row_version": plan_item["row_version"],
            "food_id": food_ok["id"],
        },
    )
    assert retarget_blocked.status_code == 409

    # 4. Archived ingredient cannot be attached to new recipe, tracking-mode changed,
    # or reopened by reverting complete_without_inventory shopping intake.
    ing_resp = client.post(
        "/api/ingredients",
        json={
            "name": "紫苏叶",
            "category": "蔬菜",
            "default_unit": "克",
            "default_storage": "冷藏",
            "default_expiry_mode": "none",
            "quantity_tracking_mode": "track_quantity",
            "notes": "",
            "media_ids": [],
        },
    ).json()
    shop_item = client.post(
        "/api/shopping-list",
        json={
            "title": "紫苏叶",
            "ingredient_id": ing_resp["id"],
            "quantity": 50,
            "unit": "克",
        },
    ).json()
    intake_resp = client.post(
        "/api/shopping-list/intakes",
        json={
            "client_request_id": "req-r1-complete-no-inv",
            "purchase_date": date.today().isoformat(),
            "items": [
                {
                    "shopping_item_id": shop_item["id"],
                    "expected_shopping_item_row_version": shop_item["row_version"],
                    "action": "complete_without_inventory",
                    "target_kind": "none",
                    "target_id": None,
                }
            ],
        },
    )
    assert intake_resp.status_code == 200, intake_resp.text
    intake_op_id = intake_resp.json()["operation_id"]

    # Archive ingredient (allowed because shopping item is now done & stock is 0)
    arch_ing = client.post(
        f"/api/ingredients/{ing_resp['id']}/archive",
        json={"expected_row_version": ing_resp["row_version"]},
    )
    assert arch_ing.status_code == 200
    arch_ing_rv = arch_ing.json()["row_version"]

    # Reverting the intake must NOT reopen the shopping item on archived ingredient (409)
    revert_intake = client.post(f"/api/inventory/operations/{intake_op_id}/revert")
    assert revert_intake.status_code == 409

    # Tracking mode transition on archived ingredient returns 409
    tm_blocked = client.patch(
        f"/api/ingredients/{ing_resp['id']}/tracking-mode",
        json={
            "expected_ingredient_row_version": arch_ing_rv,
            "target_mode": "not_track_quantity",
            "presence_resolution": {"availability_level": "absent", "inventory_status": "fresh"},
        },
    )
    assert tm_blocked.status_code == 409

    # Creating a recipe referencing archived ingredient returns 409
    rec_blocked = client.post(
        "/api/recipes",
        json={
            "title": "紫苏煎蛋",
            "servings": 2,
            "prep_minutes": 10,
            "difficulty": "easy",
            "ingredient_items": [
                {"ingredient_id": ing_resp["id"], "ingredient_name": "紫苏叶", "quantity": 10, "unit": "克"}
            ],
            "steps": [{"text": "煎熟"}],
            "media_ids": [],
        },
    )
    assert rec_blocked.status_code == 409, rec_blocked.text

    # 5. Creating a recipe with the same title as an archived orphan selfMade food
    # must NOT adopt the archived food; it creates a new active synced food.
    orphan_food_id = "food-archived-orphan-selfmade"
    with SessionLocal() as db:
        db.add(
            Food(
                id=orphan_food_id,
                family_id=ids["family_id"],
                name="家常葱油面",
                type="selfMade",
                category="家常菜",
                suitable_meal_types=["dinner"],
                flavor_tags=[],
                scene_tags=[],
                archived_at=utcnow(),
                created_by=ids["user_id"],
                updated_by=ids["user_id"],
            )
        )
        db.commit()
    noodle_ing = client.post(
        "/api/ingredients",
        json={
            "name": "面条",
            "category": "主食",
            "default_unit": "克",
            "default_storage": "常温",
            "default_expiry_mode": "none",
            "notes": "",
            "media_ids": [],
        },
    ).json()
    new_rec = client.post(
        "/api/recipes",
        json={
            "title": "家常葱油面",
            "servings": 2,
            "prep_minutes": 10,
            "difficulty": "easy",
            "ingredient_items": [
                {"ingredient_id": noodle_ing["id"], "ingredient_name": "面条", "quantity": 100, "unit": "克"}
            ],
            "steps": [{"text": "拌匀"}],
            "media_ids": [],
        },
    )
    assert new_rec.status_code == 201, new_rec.text
    active_foods_after = client.get("/api/foods").json()
    adopted_active = [f for f in active_foods_after if f["recipe_id"] == new_rec.json()["id"]]
    assert len(adopted_active) == 1
    assert adopted_active[0]["id"] != orphan_food_id

    # 6. REST cook-preview rejects archived recipe (409)
    arch_new_rec = client.post(
        f"/api/recipes/{new_rec.json()['id']}/archive",
        json={"expected_row_version": new_rec.json()["row_version"]},
    )
    assert arch_new_rec.status_code == 200
    preview_blocked = client.post(
        f"/api/recipes/{new_rec.json()['id']}/cook-preview",
        json={"servings": 2},
    )
    assert preview_blocked.status_code == 409

    # 7. Search deletion fence: queued deletion job cancelled to valid contract ("cancelled"/"skipped"),
    # never "superseded_by_restore"; running deletion job stays intact for in-flight completion repair.
    from app.models.domain import SearchIndexJob
    from app.schemas.search import SearchIndexJobResponse
    from app.services.search.jobs import SEARCH_DOCUMENT_DELETE_PENDING, clear_search_document_deletion_fence

    with SessionLocal() as db:
        now = utcnow()
        queued_job = SearchIndexJob(
            id="sjob-queued-del",
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            status="queued",
            entity_type="food",
            entity_id=food_ok["id"],
            target_name="测试牛肉面",
            vector_status=SEARCH_DOCUMENT_DELETE_PENDING,
            created_at=now,
            updated_at=now,
        )
        running_job = SearchIndexJob(
            id="sjob-running-del",
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            status="running",
            entity_type="ingredient",
            entity_id=ing_resp["id"],
            target_name="紫苏叶",
            vector_status=SEARCH_DOCUMENT_DELETE_PENDING,
            created_at=now,
            updated_at=now,
        )
        db.add_all([queued_job, running_job])
        db.commit()

        assert clear_search_document_deletion_fence(
            db, family_id=ids["family_id"], entity_type="food", entity_id=food_ok["id"]
        ) is False
        db.refresh(queued_job)
        assert queued_job.status == "cancelled"
        assert queued_job.vector_status == "skipped"
        # Must validate cleanly against public REST contract
        SearchIndexJobResponse.model_validate(
            {
                "job_id": queued_job.id,
                "status": queued_job.status,
                "entity_type": queued_job.entity_type,
                "entity_id": queued_job.entity_id,
                "target_name": queued_job.target_name,
                "vector_status": queued_job.vector_status,
                "created_at": queued_job.created_at,
                "completed_at": queued_job.completed_at,
            }
        )

        assert clear_search_document_deletion_fence(
            db, family_id=ids["family_id"], entity_type="ingredient", entity_id=ing_resp["id"]
        ) is True
        db.refresh(running_job)
        assert running_job.status == "running"
        assert running_job.vector_status == SEARCH_DOCUMENT_DELETE_PENDING

    # 8. FoodFavoriteRevertAdapter maps archived-food InventoryConflictError -> AIRevertTargetChanged (no 500)
    from types import SimpleNamespace
    from app.services.ai_revert.adapters.food_favorite import FoodFavoriteRevertAdapter
    from app.services.ai_revert.errors import AIRevertTargetChanged

    with SessionLocal() as db:
        adapter = FoodFavoriteRevertAdapter()
        fake_ctx = SimpleNamespace(
            db=db,
            family_id=ids["family_id"],
            actor_user_id=ids["user_id"],
            operation=SimpleNamespace(
                revert_context_json={
                    "schema_version": 1,
                    "food_id": food_ok["id"],
                    "before_favorite": False,
                    "after_favorite": True,
                    "after_row_version": 1,
                }
            ),
        )
        with pytest.raises(AIRevertTargetChanged):
            adapter.revert(fake_ctx)  # type: ignore[arg-type]


def test_r2_search_handoff_media_render_409_and_archive_boundary_fixes(
    archive_env: tuple[TestClient, sessionmaker[Session], dict[str, str]],
) -> None:
    """Regression suite covering PR #191 Round 2 audit fixes."""
    from app.services.ai_contracts.draft_validation import normalize_meal_log_draft
    from app.services.search.jobs import (
        SEARCH_DOCUMENT_DELETE_PENDING,
        _mark_unexpected_search_index_job_failure,
        _prepare_search_document_deletion,
    )

    client, SessionLocal, ids = archive_env

    # 1. Create active ingredient + linked packaged food, then archive the ingredient.
    ing = client.post(
        "/api/ingredients",
        json={
            "name": "老抽酱油",
            "category": "调味",
            "default_unit": "瓶",
            "default_storage": "常温",
            "default_expiry_mode": "none",
            "notes": "",
            "media_ids": [],
        },
    ).json()
    other_ing = client.post(
        "/api/ingredients",
        json={
            "name": "陈醋",
            "category": "调味",
            "default_unit": "瓶",
            "default_storage": "常温",
            "default_expiry_mode": "none",
            "notes": "",
            "media_ids": [],
        },
    ).json()
    linked_food = client.post(
        "/api/foods",
        json={
            "name": "红烧酱汁",
            "type": "readyMade",
            "category": "调味成品",
            "suitable_meal_types": ["dinner"],
            "flavor_tags": [],
            "scene_tags": [],
            "linked_ingredient_id": ing["id"],
            "media_ids": [],
        },
    ).json()
    assert client.post(
        f"/api/ingredients/{ing['id']}/archive",
        json={"expected_row_version": ing["row_version"]},
    ).status_code == 200
    assert client.post(
        f"/api/ingredients/{other_ing['id']}/archive",
        json={"expected_row_version": other_ing["row_version"]},
    ).status_code == 200

    # Routine edit keeping unchanged historical linked_ingredient_id MUST succeed (200)
    keep_link_resp = client.patch(
        f"/api/foods/{linked_food['id']}",
        json={
            "expected_row_version": linked_food["row_version"],
            "name": "红烧酱汁",
            "type": "readyMade",
            "category": "调味成品",
            "suitable_meal_types": ["dinner"],
            "flavor_tags": [],
            "scene_tags": [],
            "linked_ingredient_id": ing["id"],
            "notes": "口味不错",
            "media_ids": [],
        },
    )
    assert keep_link_resp.status_code == 200, keep_link_resp.text

    # Changing linked_ingredient_id to a DIFFERENT archived ingredient MUST be rejected (400)
    change_link_resp = client.patch(
        f"/api/foods/{linked_food['id']}",
        json={
            "expected_row_version": keep_link_resp.json()["row_version"],
            "name": "红烧酱汁",
            "type": "readyMade",
            "category": "调味成品",
            "suitable_meal_types": ["dinner"],
            "flavor_tags": [],
            "scene_tags": [],
            "linked_ingredient_id": other_ing["id"],
            "media_ids": [],
        },
    )
    assert change_link_resp.status_code == 400

    # 2. POST /api/media/ai-render targeting an archived entity returns 409 Conflict (NOT 500)
    render_resp = client.post(
        "/api/media/ai-render",
        json={
            "entity_type": "ingredient",
            "mode": "text",
            "title": "老抽酱油",
            "prompt": "一瓶老抽酱油特写",
            "target_entity_type": "ingredient",
            "target_entity_id": ing["id"],
        },
    )
    assert render_resp.status_code == 409, render_resp.text
    assert render_resp.json()["detail"]["code"] == "ingredient_archived"

    # 3. Restore ingredient -> both _prepare_search_document_deletion and
    # _mark_unexpected_search_index_job_failure cancel deletion jobs & enqueue repair
    restored_ing = client.post(
        f"/api/ingredients/{ing['id']}/restore",
        json={"expected_row_version": ing["row_version"] + 1},
    )
    assert restored_ing.status_code == 200, restored_ing.text

    with SessionLocal() as db:
        now = utcnow()
        prep_job = SearchIndexJob(
            id="sjob-r2-prep",
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            status="running",
            entity_type="ingredient",
            entity_id=ing["id"],
            target_name="老抽酱油",
            vector_status=SEARCH_DOCUMENT_DELETE_PENDING,
            created_at=now,
            updated_at=now,
        )
        fail_job = SearchIndexJob(
            id="sjob-r2-unexpected",
            family_id=ids["family_id"],
            user_id=ids["user_id"],
            status="running",
            entity_type="ingredient",
            entity_id=ing["id"],
            target_name="老抽酱油",
            vector_status=SEARCH_DOCUMENT_DELETE_PENDING,
            created_at=now,
            updated_at=now,
        )
        db.add_all([prep_job, fail_job])
        db.commit()

    assert _prepare_search_document_deletion("sjob-r2-prep", session_factory=SessionLocal) is None
    _mark_unexpected_search_index_job_failure("sjob-r2-unexpected", session_factory=SessionLocal)

    with SessionLocal() as db:
        j1 = db.get(SearchIndexJob, "sjob-r2-prep")
        j2 = db.get(SearchIndexJob, "sjob-r2-unexpected")
        assert j1 is not None and j1.status == "cancelled" and j1.vector_status == "skipped"
        assert j2 is not None and j2.status == "cancelled" and j2.vector_status == "skipped"
        queued_repairs = list(
            db.scalars(
                select(SearchIndexJob).where(
                    SearchIndexJob.family_id == ids["family_id"],
                    SearchIndexJob.entity_type == "ingredient",
                    SearchIndexJob.entity_id == ing["id"],
                    SearchIndexJob.status == "queued",
                    SearchIndexJob.vector_status != SEARCH_DOCUMENT_DELETE_PENDING,
                )
            )
        )
        assert len(queued_repairs) >= 1

    # 4. AI update_composition draft allows keeping existing historical archived food,
    # while rejecting adding a brand-new archived food entry.
    active_food = client.post(
        "/api/foods",
        json={
            "name": "蛋炒饭",
            "type": "takeout",
            "category": "主食",
            "suitable_meal_types": ["lunch"],
            "flavor_tags": [],
            "scene_tags": [],
            "media_ids": [],
        },
    ).json()
    archived_new_food = client.post(
        "/api/foods",
        json={
            "name": "历史烤翅",
            "type": "takeout",
            "category": "小吃",
            "suitable_meal_types": ["dinner"],
            "flavor_tags": [],
            "scene_tags": [],
            "media_ids": [],
        },
    ).json()
    meal = client.post(
        "/api/meal-logs",
        json={
            "date": date.today().isoformat(),
            "meal_type": "lunch",
            "food_entries": [{"food_id": active_food["id"], "servings": 1}],
        },
    ).json()
    assert client.post(
        f"/api/foods/{active_food['id']}/archive",
        json={"expected_row_version": active_food["row_version"]},
    ).status_code == 200
    assert client.post(
        f"/api/foods/{archived_new_food['id']}/archive",
        json={"expected_row_version": archived_new_food["row_version"]},
    ).status_code == 200

    with SessionLocal() as db:
        ok_draft = normalize_meal_log_draft(
            db,
            family_id=ids["family_id"],
            payload={
                "action": "update_composition",
                "targetId": meal["id"],
                "expectedRowVersion": meal["row_version"],
                "payload": {
                    "foods": [
                        {
                            "entryId": meal["food_entries"][0]["id"],
                            "foodId": active_food["id"],
                            "servings": 1.5,
                        }
                    ],
                },
            },
        )
        assert ok_draft["payload"]["foods"][0]["servings"] == 1.5

        with pytest.raises(ValueError, match="已归档"):
            normalize_meal_log_draft(
                db,
                family_id=ids["family_id"],
                payload={
                    "action": "update_composition",
                    "targetId": meal["id"],
                    "expectedRowVersion": meal["row_version"],
                    "payload": {
                        "foods": [
                            {
                                "entryId": meal["food_entries"][0]["id"],
                                "foodId": active_food["id"],
                                "servings": 1,
                            },
                            {
                                "foodId": archived_new_food["id"],
                                "servings": 1,
                            },
                        ],
                    },
                },
            )
