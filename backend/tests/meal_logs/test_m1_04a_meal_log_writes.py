from __future__ import annotations

import hashlib
import json
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, selectinload, sessionmaker
from sqlalchemy.pool import StaticPool

from app.services.ai_contracts.errors import AIConflictError
from app.core.deps import get_current_auth
from app.core.enums import (
    Difficulty,
    FoodType,
    IngredientQuantityTrackingMode,
    InventoryStatus,
    MealType,
    MembershipStatus,
    UserRole,
)
from app.db.session import get_db
from app.main import app
from app.models.domain import (
    AIImageGenerationJob,
    Base,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    InventoryItem,
    MealLog,
    MealLogFood,
    MediaAsset,
    Membership,
    Recipe,
    RecipeCookLog,
    RecipeIngredient,
    User,
)
from app.schemas.meal_recording import RecordMealRequest
from app.services.ai_operations.meal_logs import execute_meal_log_draft
from app.services.meal_log_references import MealLogReferenceError
from app.services.meal_log_writes import (
    MealEntryWrite,
    append_meal_log_entries,
    canonicalize_meal_rating,
    collect_food_ratings,
    create_meal_log_with_entries,
)
from app.services.meal_recording import canonical_record_request_hash
from app.services.recipe_recommendations import recipe_rating_bonus


class M104AMealLogWritesTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
            class_=Session,
        )

        with self.SessionLocal() as db:
            self.family = Family(id="fam-m104a", name="M104A家庭", motto="", location="")
            self.other_family = Family(id="fam-other", name="其他家庭", motto="", location="")
            self.user = User(
                id="user-owner",
                username="owner",
                display_name="Owner",
                avatar_seed="",
                is_active=True,
            )
            self.member = User(
                id="user-member",
                username="member",
                display_name="Member",
                avatar_seed="",
                is_active=True,
            )
            self.departed = User(
                id="user-departed",
                username="departed",
                display_name="Departed",
                avatar_seed="",
                is_active=False,
            )
            self.other_user = User(
                id="user-other",
                username="other",
                display_name="Other",
                avatar_seed="",
                is_active=True,
            )
            self.membership = Membership(
                id="mem-owner",
                family_id=self.family.id,
                user_id=self.user.id,
                role=UserRole.OWNER,
                status=MembershipStatus.ACTIVE,
            )
            self.member_membership = Membership(
                id="mem-member",
                family_id=self.family.id,
                user_id=self.member.id,
                role=UserRole.MEMBER,
                status=MembershipStatus.ACTIVE,
            )
            self.departed_membership = Membership(
                id="mem-departed",
                family_id=self.family.id,
                user_id=self.departed.id,
                role=UserRole.MEMBER,
                status=MembershipStatus.ACTIVE,
            )
            self.other_membership = Membership(
                id="mem-other",
                family_id=self.other_family.id,
                user_id=self.other_user.id,
                role=UserRole.OWNER,
                status=MembershipStatus.ACTIVE,
            )

            self.ingredient = Ingredient(
                id="ing-egg",
                family_id=self.family.id,
                name="鸡蛋",
                category="蛋奶",
                default_unit="个",
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            self.inventory_item = InventoryItem(
                id="inv-egg",
                family_id=self.family.id,
                ingredient_id=self.ingredient.id,
                quantity=Decimal("10"),
                consumed_quantity=Decimal("0"),
                unit="个",
                status=InventoryStatus.FRESH,
                purchase_date=date(2026, 6, 1),
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            self.recipe = Recipe(
                id="rec-omelette",
                family_id=self.family.id,
                title="番茄炒蛋",
                prep_minutes=15,
                difficulty=Difficulty.EASY,
                servings=2,
                tips="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            self.recipe_ing = RecipeIngredient(
                id="ri-egg",
                recipe_id=self.recipe.id,
                ingredient_id=self.ingredient.id,
                ingredient_name="鸡蛋",
                quantity=Decimal("2"),
                unit="个",
                sort_order=0,
            )
            self.recipe_food = Food(
                id="food-omelette",
                family_id=self.family.id,
                name="番茄炒蛋",
                type=FoodType.SELF_MADE.value,
                recipe_id=self.recipe.id,
                suitable_meal_types=["lunch", "dinner"],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            self.takeout_food = Food(
                id="food-noodle",
                family_id=self.family.id,
                name="牛肉面",
                type=FoodType.TAKEOUT.value,
                source_name="兰州拉面馆",
                suitable_meal_types=["lunch", "dinner"],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            self.snack_food = Food(
                id="food-salad",
                family_id=self.family.id,
                name="鸡胸沙拉",
                type=FoodType.TAKEOUT.value,
                suitable_meal_types=["lunch", "dinner"],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all(
                [
                    self.family,
                    self.other_family,
                    self.user,
                    self.member,
                    self.departed,
                    self.other_user,
                    self.membership,
                    self.member_membership,
                    self.departed_membership,
                    self.other_membership,
                    self.ingredient,
                    self.inventory_item,
                    self.recipe,
                    self.recipe_ing,
                    self.recipe_food,
                    self.takeout_food,
                    self.snack_food,
                ]
            )
            db.commit()

        def override_get_db():
            with self.SessionLocal() as db:
                yield db

        def override_get_auth():
            return (self.user, self.membership)

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_auth] = override_get_auth
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.engine.dispose()

    def test_write_kernel_enforces_unique_foods_and_rating_quantization(self) -> None:
        with self.SessionLocal() as db:
            with self.assertRaises(MealLogReferenceError) as dup_create:
                create_meal_log_with_entries(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    date=date(2026, 6, 1),
                    meal_type=MealType.LUNCH,
                    entries=[
                        MealEntryWrite(food_id=self.takeout_food.id, servings=Decimal("1")),
                        MealEntryWrite(food_id=self.takeout_food.id, servings=Decimal("2")),
                    ],
                    participant_user_ids=[self.user.id],
                )
            self.assertEqual(dup_create.exception.code, "duplicate_meal_log_food")
            db.rollback()

            meal_log, created_entries = create_meal_log_with_entries(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                date=date(2026, 6, 1),
                meal_type=MealType.LUNCH,
                entries=[
                    MealEntryWrite(
                        food_id=self.takeout_food.id,
                        servings=Decimal("1"),
                        rating=4.25,
                    )
                ],
                participant_user_ids=[self.user.id],
            )
            self.assertEqual(created_entries[0].rating, Decimal("4.3"))

            with self.assertRaises(MealLogReferenceError) as dup_append:
                append_meal_log_entries(
                    db,
                    meal_log=meal_log,
                    entries=[MealEntryWrite(food_id=self.takeout_food.id, servings=Decimal("1"))],
                )
            self.assertEqual(dup_append.exception.code, "duplicate_meal_log_food")
            db.rollback()

        self.assertEqual(canonicalize_meal_rating(4.25), Decimal("4.3"))
        self.assertEqual(canonicalize_meal_rating(5), Decimal("5.0"))
        self.assertIsNone(canonicalize_meal_rating(None))

    def test_patch_meal_log_quantizes_entry_rating_to_decimal(self) -> None:
        created = self.client.post(
            "/api/meal-logs",
            json={
                "date": "2026-06-02",
                "meal_type": "dinner",
                "food_entries": [{"food_id": self.takeout_food.id, "servings": 1, "rating": 4.25}],
                "participant_user_ids": [self.user.id],
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        entry_id = body["food_entries"][0]["id"]
        self.assertEqual(body["food_entries"][0]["rating"], 4.3)

        patched = self.client.patch(
            f"/api/meal-logs/{body['id']}",
            json={
                "expected_row_version": body["row_version"],
                "food_entry_ratings": [{"id": entry_id, "rating": 3.75}],
            },
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["food_entries"][0]["rating"], 3.8)
        with self.SessionLocal() as db:
            row = db.get(MealLogFood, entry_id)
            assert row is not None
            self.assertEqual(row.rating, Decimal("3.8"))

    def test_food_plan_complete_rejects_duplicate_food_in_target_meal_log(self) -> None:
        created_meal = self.client.post(
            "/api/meal-logs",
            json={
                "date": "2026-06-03",
                "meal_type": "dinner",
                "food_entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "participant_user_ids": [self.user.id],
            },
        )
        self.assertEqual(created_meal.status_code, 201, created_meal.text)
        meal_body = created_meal.json()

        with self.SessionLocal() as db:
            plan = FoodPlanItem(
                id="plan-dup",
                family_id=self.family.id,
                food_id=self.takeout_food.id,
                plan_date=date(2026, 6, 3),
                meal_type=MealType.DINNER,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(plan)
            db.commit()
            db.refresh(plan)
            plan_version = plan.row_version

        res = self.client.post(
            "/api/food-plan/plan-dup/complete",
            json={
                "expected_food_plan_item_row_version": plan_version,
                "target_meal_log_id": meal_body["id"],
                "expected_meal_log_row_version": meal_body["row_version"],
            },
        )
        self.assertEqual(res.status_code, 422, res.text)
        self.assertEqual(res.json()["detail"]["code"], "duplicate_meal_log_food")

        with self.SessionLocal() as db:
            refreshed_plan = db.get(FoodPlanItem, "plan-dup")
            assert refreshed_plan is not None
            self.assertEqual(refreshed_plan.status, "planned")
            self.assertIsNone(refreshed_plan.meal_log_id)

    def test_recipe_cook_writes_rating_to_meal_log_and_rejects_duplicate_food_on_append(self) -> None:
        # 1. Cook creating a new meal log with rating=5 writes MealLogFood.rating=5.0
        cook_res = self.client.post(
            f"/api/recipes/{self.recipe.id}/cook",
            json={
                "completion_request_id": "cook-rating-1",
                "date": "2026-06-04",
                "meal_type": "dinner",
                "servings": 2,
                "participant_user_ids": [self.user.id],
                "rating": 5,
            },
        )
        self.assertEqual(cook_res.status_code, 200, cook_res.text)
        cook_body = cook_res.json()
        meal_log_id = cook_body["meal_log_id"]
        self.assertIsNotNone(meal_log_id)

        with self.SessionLocal() as db:
            meal_log = db.scalar(
                select(MealLog)
                .where(MealLog.id == meal_log_id)
                .options(selectinload(MealLog.food_entries))
            )
            assert meal_log is not None
            self.assertEqual(len(meal_log.food_entries), 1)
            self.assertEqual(meal_log.food_entries[0].rating, Decimal("5.0"))
            inv = db.get(InventoryItem, self.inventory_item.id)
            assert inv is not None
            consumed_after_first = inv.consumed_quantity
            meal_row_version = meal_log.row_version

        # 2. Attempting to cook the same recipe again into the same meal_log rejects with 422 and leaves inventory untouched
        dup_cook = self.client.post(
            f"/api/recipes/{self.recipe.id}/cook",
            json={
                "completion_request_id": "cook-rating-dup-2",
                "date": "2026-06-04",
                "meal_type": "dinner",
                "servings": 2,
                "participant_user_ids": [self.user.id],
                "rating": 4,
                "target_meal_log_id": meal_log_id,
                "expected_meal_log_row_version": meal_row_version,
            },
        )
        self.assertEqual(dup_cook.status_code, 422, dup_cook.text)
        self.assertEqual(dup_cook.json()["detail"]["code"], "duplicate_meal_log_food")

        with self.SessionLocal() as db:
            inv = db.get(InventoryItem, self.inventory_item.id)
            assert inv is not None
            self.assertEqual(inv.consumed_quantity, consumed_after_first)
            cook_logs = list(db.scalars(select(RecipeCookLog).where(RecipeCookLog.recipe_id == self.recipe.id)))
            self.assertEqual(len(cook_logs), 1)

    def test_recipe_and_food_ratings_unify_and_deduplicate_by_meal_log_id(self) -> None:
        with self.SessionLocal() as db:
            # Meal 1: cook with rating 5 written to BOTH RecipeCookLog and MealLogFood
            meal1 = MealLog(
                id="meal-dedup-1",
                family_id=self.family.id,
                date=date(2026, 5, 1),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id],
                notes="",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            entry1 = MealLogFood(
                id="entry-dedup-1",
                meal_log_id=meal1.id,
                food_id=self.recipe_food.id,
                servings=Decimal("1"),
                note="",
                rating=Decimal("5.0"),
            )
            cook1 = RecipeCookLog(
                id="cook-dedup-1",
                family_id=self.family.id,
                recipe_id=self.recipe.id,
                meal_log_id=meal1.id,
                cook_date=date(2026, 5, 1),
                meal_type=MealType.DINNER,
                servings=Decimal("2"),
                rating=5,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            # Meal 2: direct meal log rated 2.0 (no cook_log) -> combined avg should be (5.0 + 2.0)/2 = 3.5 (NOT (5+5+2)/3 = 4.0)
            meal2 = MealLog(
                id="meal-dedup-2",
                family_id=self.family.id,
                date=date(2026, 5, 5),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id],
                notes="",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            entry2 = MealLogFood(
                id="entry-dedup-2",
                meal_log_id=meal2.id,
                food_id=self.recipe_food.id,
                servings=Decimal("1"),
                note="",
                rating=Decimal("2.0"),
            )
            # Meal 3: takeout food rated 4.5 (food.rating is None) -> should earn "评分较高" in recommendations
            meal3 = MealLog(
                id="meal-takeout-high",
                family_id=self.family.id,
                date=date(2026, 5, 2),
                meal_type=MealType.LUNCH,
                participant_user_ids=[self.user.id],
                notes="",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            entry3 = MealLogFood(
                id="entry-takeout-high",
                meal_log_id=meal3.id,
                food_id=self.takeout_food.id,
                servings=Decimal("1"),
                note="",
                rating=Decimal("4.5"),
            )
            db.add_all([meal1, entry1, cook1, meal2, entry2, meal3, entry3])
            db.commit()

            recipe = db.scalar(
                select(Recipe)
                .where(Recipe.id == self.recipe.id)
                .options(selectinload(Recipe.cook_logs))
            )
            assert recipe is not None
            foods = list(db.scalars(select(Food).where(Food.family_id == self.family.id)))
            meal_logs = list(
                db.scalars(
                    select(MealLog)
                    .where(MealLog.family_id == self.family.id)
                    .options(selectinload(MealLog.food_entries))
                )
            )
            # Average is (5.0 + 2.0) / 2 = 3.5 -> 3.5 * 8 = 28.0 (deduped!)
            self.assertAlmostEqual(
                recipe_rating_bonus(recipe, meal_logs=meal_logs, foods=foods),
                28.0,
                places=4,
            )

            # Updating MealLogFood.rating on meal1 to 3.0 overrides cook1's rating=5 for meal1 -> (3.0 + 2.0)/2 * 8 = 20.0
            entry1_db = db.get(MealLogFood, entry1.id)
            assert entry1_db is not None
            entry1_db.rating = Decimal("3.0")
            db.commit()
            meal_logs = list(
                db.scalars(
                    select(MealLog)
                    .where(MealLog.family_id == self.family.id)
                    .options(selectinload(MealLog.food_entries))
                )
            )
            self.assertAlmostEqual(
                recipe_rating_bonus(recipe, meal_logs=meal_logs, foods=foods),
                20.0,
                places=4,
            )

            # Legacy cook log without MealLogFood.rating still counts
            legacy_cook = RecipeCookLog(
                id="cook-legacy",
                family_id=self.family.id,
                recipe_id=self.recipe.id,
                meal_log_id=None,
                cook_date=date(2026, 4, 1),
                meal_type=MealType.DINNER,
                servings=Decimal("2"),
                rating=4,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(legacy_cook)
            db.commit()
            db.expire_all()
            recipe = db.scalar(
                select(Recipe)
                .where(Recipe.id == self.recipe.id)
                .options(selectinload(Recipe.cook_logs))
            )
            assert recipe is not None
            # Ratings: [3.0, 2.0, 4.0] -> avg 3.0 -> bonus 24.0
            self.assertAlmostEqual(
                recipe_rating_bonus(recipe, meal_logs=meal_logs, foods=foods),
                24.0,
                places=4,
            )

        # Verify /api/foods/recommendations picks up MealLogFood.rating=4.5 for takeout_food
        # and deduplicated rating 3.0 (not >= 4!) for recipe_food
        recs = self.client.get(
            "/api/foods/recommendations",
            params={"now": "2026-06-10T12:00:00", "meal_type": "lunch"},
        )
        self.assertEqual(recs.status_code, 200, recs.text)
        items_by_id = {item["food"]["id"]: item for item in recs.json()["items"]}
        self.assertIn("高评分", items_by_id[self.takeout_food.id]["reasons"])
        self.assertNotIn("高评分", items_by_id[self.recipe_food.id]["reasons"])

    def test_ai_meal_log_multi_dish_plan_item_and_departed_participant_update_details(self) -> None:
        with self.SessionLocal() as db:
            plan = FoodPlanItem(
                id="plan-second-dish",
                family_id=self.family.id,
                food_id=self.snack_food.id,
                plan_date=date(2026, 6, 5),
                meal_type=MealType.DINNER,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(plan)
            db.commit()
            db.refresh(plan)

            # Plan food is at index 1 (NOT index 0) -> must succeed!
            result, _ = execute_meal_log_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "create",
                    "payload": {
                        "date": "2026-06-05",
                        "mealType": MealType.DINNER.value,
                        "foods": [
                            {"foodId": self.takeout_food.id, "name": self.takeout_food.name, "servings": 1, "rating": 4.25},
                            {"foodId": self.snack_food.id, "name": self.snack_food.name, "servings": 1},
                        ],
                        "participantUserIds": [self.user.id],
                        "planItemId": plan.id,
                        "expectedPlanItemRowVersion": plan.row_version,
                    },
                },
            )
            db.commit()
            refreshed_plan = db.get(FoodPlanItem, plan.id)
            assert refreshed_plan is not None
            self.assertEqual(refreshed_plan.status, "cooked")
            self.assertEqual(refreshed_plan.meal_log_id, result["id"])
            ratings = {entry["food_id"]: entry["rating"] for entry in result["food_entries"]}
            self.assertEqual(ratings[self.takeout_food.id], 4.3)

            # Plan food NOT in any meal entry -> must still fail with AIConflictError
            other_plan = FoodPlanItem(
                id="plan-unmatched",
                family_id=self.family.id,
                food_id=self.recipe_food.id,
                plan_date=date(2026, 6, 5),
                meal_type=MealType.DINNER,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(other_plan)
            db.commit()
            db.refresh(other_plan)
            with self.assertRaises(AIConflictError):
                execute_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "create",
                        "payload": {
                            "date": "2026-06-05",
                            "mealType": MealType.DINNER.value,
                            "foods": [
                                {"foodId": self.takeout_food.id, "name": self.takeout_food.name, "servings": 1},
                                {"foodId": self.snack_food.id, "name": self.snack_food.name, "servings": 1},
                            ],
                            "participantUserIds": [self.user.id],
                            "planItemId": other_plan.id,
                            "expectedPlanItemRowVersion": other_plan.row_version,
                        },
                    },
                )
            db.rollback()

            # Historical meal with a departed member: update_details omitting/empty participantUserIds must succeed and keep departed member
            historical = MealLog(
                id="meal-historical",
                family_id=self.family.id,
                date=date(2026, 5, 20),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id, self.departed.id],
                notes="旧备注",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(historical)
            db.flush()
            db.add(
                MealLogFood(
                    id="entry-historical",
                    meal_log_id=historical.id,
                    food_id=self.takeout_food.id,
                    servings=Decimal("1"),
                    note="",
                )
            )
            db.commit()
            db.refresh(historical)

            updated, _ = execute_meal_log_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "update_details",
                    "targetId": historical.id,
                    "expectedRowVersion": historical.row_version,
                    "payload": {
                        "participantUserIds": [],
                        "notes": "补充后的备注",
                        "mood": "开心",
                        "mediaIds": [],
                    },
                },
            )
            db.commit()
            self.assertEqual(updated["notes"], "补充后的备注")
            self.assertEqual(updated["mood"], "开心")
            self.assertEqual(sorted(updated["participant_user_ids"]), sorted([self.user.id, self.departed.id]))

            # Explicit participantUserIds with departed member must still fail validation
            with self.assertRaises(ValueError):
                execute_meal_log_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_log",
                        "schemaVersion": "meal_log_operation.v1",
                        "action": "update_details",
                        "targetId": historical.id,
                        "expectedRowVersion": historical.row_version,
                        "payload": {
                            "participantUserIds": [self.user.id, self.departed.id],
                            "notes": "试图提交离场成员",
                            "mood": "",
                            "mediaIds": [],
                        },
                    },
                )
            db.rollback()

    def test_optional_participant_user_ids_and_hash_compatibility_on_record_and_plan_complete(self) -> None:
        # 1. canonical_record_request_hash backward compatibility when participant_user_ids is None
        req_none = RecordMealRequest.model_validate(
            {
                "client_request_id": "req-hash-1",
                "date": "2026-06-06",
                "meal_type": "lunch",
                "target": {"kind": "new"},
                "entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "notes": "hello",
                "mood": "good",
            }
        )
        legacy_payload = {
            "date": "2026-06-06",
            "meal_type": "lunch",
            "target": {"kind": "new"},
            "new_foods": [],
            "entries": [
                {
                    "food_id": self.takeout_food.id,
                    "client_food_id": None,
                    "servings": "1",
                    "note": "",
                    "rating": None,
                }
            ],
            "plan_item_completions": [],
            "notes": "hello",
            "mood": "good",
        }
        expected_legacy_hash = hashlib.sha256(
            json.dumps(legacy_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(canonical_record_request_hash(req_none), expected_legacy_hash)

        req_p1 = RecordMealRequest.model_validate(
            {
                "client_request_id": "req-hash-2",
                "date": "2026-06-06",
                "meal_type": "lunch",
                "target": {"kind": "new"},
                "entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "participant_user_ids": [self.member.id, self.user.id],
                "notes": "hello",
                "mood": "good",
            }
        )
        req_p2 = RecordMealRequest.model_validate(
            {
                "client_request_id": "req-hash-3",
                "date": "2026-06-06",
                "meal_type": "lunch",
                "target": {"kind": "new"},
                "entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "participant_user_ids": [self.user.id, self.member.id],
                "notes": "hello",
                "mood": "good",
            }
        )
        self.assertEqual(canonical_record_request_hash(req_p1), canonical_record_request_hash(req_p2))
        self.assertNotEqual(canonical_record_request_hash(req_none), canonical_record_request_hash(req_p1))

        # 2. POST /api/meal-logs/record with participant_user_ids on new target
        rec_res = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "rec-part-1",
                "date": "2026-06-06",
                "meal_type": "lunch",
                "target": {"kind": "new"},
                "entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "participant_user_ids": [self.member.id, self.user.id],
            },
        )
        self.assertEqual(rec_res.status_code, 200, rec_res.text)
        meal_body = rec_res.json()["meal_log"]
        self.assertEqual(
            sorted(meal_body["participant_user_ids"]),
            sorted([self.user.id, self.member.id]),
        )

        # Cross-family participant -> 404
        bad_rec = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "rec-part-bad",
                "date": "2026-06-06",
                "meal_type": "dinner",
                "target": {"kind": "new"},
                "entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "participant_user_ids": [self.other_user.id],
            },
        )
        self.assertEqual(bad_rec.status_code, 404, bad_rec.text)

        # Existing target + participant_user_ids -> 422
        existing_rec = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "rec-part-existing",
                "date": "2026-06-06",
                "meal_type": "lunch",
                "target": {
                    "kind": "existing",
                    "meal_log_id": meal_body["id"],
                    "expected_row_version": meal_body["row_version"],
                },
                "entries": [{"food_id": self.snack_food.id, "servings": 1}],
                "participant_user_ids": [self.user.id],
            },
        )
        self.assertEqual(existing_rec.status_code, 422, existing_rec.text)

        # 3. POST /api/food-plan/{id}/complete with participant_user_ids
        with self.SessionLocal() as db:
            plan_ok = FoodPlanItem(
                id="plan-part-ok",
                family_id=self.family.id,
                food_id=self.takeout_food.id,
                plan_date=date(2026, 6, 7),
                meal_type=MealType.LUNCH,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            plan_bad = FoodPlanItem(
                id="plan-part-bad",
                family_id=self.family.id,
                food_id=self.snack_food.id,
                plan_date=date(2026, 6, 7),
                meal_type=MealType.DINNER,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([plan_ok, plan_bad])
            db.commit()
            db.refresh(plan_ok)
            db.refresh(plan_bad)
            ok_version = plan_ok.row_version
            bad_version = plan_bad.row_version

        comp_ok = self.client.post(
            "/api/food-plan/plan-part-ok/complete",
            json={
                "expected_food_plan_item_row_version": ok_version,
                "participant_user_ids": [self.member.id, self.user.id],
            },
        )
        self.assertEqual(comp_ok.status_code, 200, comp_ok.text)
        self.assertEqual(
            sorted(comp_ok.json()["participant_user_ids"]),
            sorted([self.user.id, self.member.id]),
        )

        # Cross-family participant -> 404
        comp_bad = self.client.post(
            "/api/food-plan/plan-part-bad/complete",
            json={
                "expected_food_plan_item_row_version": bad_version,
                "participant_user_ids": [self.other_user.id],
            },
        )
        self.assertEqual(comp_bad.status_code, 404, comp_bad.text)

        # Target meal log + participant_user_ids -> 422
        comp_existing_err = self.client.post(
            "/api/food-plan/plan-part-bad/complete",
            json={
                "expected_food_plan_item_row_version": bad_version,
                "target_meal_log_id": meal_body["id"],
                "expected_meal_log_row_version": meal_body["row_version"],
                "participant_user_ids": [self.user.id],
            },
        )
        self.assertEqual(comp_existing_err.status_code, 422, comp_existing_err.text)

    def test_round1_audit_regressions(self) -> None:
        from app.services.ai_auto_execution.policies.meal_rating import MealRatingPolicy
        from app.services.ai_auto_execution.policy_types import AutoExecutionPolicyContext

        # 1. Mixing blank food_id with valid food_id on POST /api/meal-logs returns 404 (not 500)
        blank_res = self.client.post(
            "/api/meal-logs",
            json={
                "date": "2026-06-08",
                "meal_type": "lunch",
                "food_entries": [
                    {"food_id": self.takeout_food.id, "servings": 1},
                    {"food_id": "   ", "servings": 1},
                ],
                "participant_user_ids": [self.user.id],
            },
        )
        self.assertEqual(blank_res.status_code, 404, blank_res.text)
        self.assertEqual(blank_res.json()["detail"]["code"], "meal_log_food_not_found")

        # 2. POST /api/food-plan/{id}/complete append returns fresh food_entries including appended item
        base_meal = self.client.post(
            "/api/meal-logs",
            json={
                "date": "2026-06-09",
                "meal_type": "dinner",
                "food_entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "participant_user_ids": [self.user.id],
            },
        ).json()
        with self.SessionLocal() as db:
            append_plan = FoodPlanItem(
                id="plan-append-fresh",
                family_id=self.family.id,
                food_id=self.snack_food.id,
                plan_date=date(2026, 6, 9),
                meal_type=MealType.DINNER,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(append_plan)
            db.commit()
            db.refresh(append_plan)
            append_plan_version = append_plan.row_version

        appended_res = self.client.post(
            "/api/food-plan/plan-append-fresh/complete",
            json={
                "expected_food_plan_item_row_version": append_plan_version,
                "target_meal_log_id": base_meal["id"],
                "expected_meal_log_row_version": base_meal["row_version"],
            },
        )
        self.assertEqual(appended_res.status_code, 200, appended_res.text)
        returned_food_ids = {entry["food_id"] for entry in appended_res.json()["food_entries"]}
        self.assertEqual(returned_food_ids, {self.takeout_food.id, self.snack_food.id})

        # 3. Clearing cook-derived MealLogFood.rating (5 -> 2.0 -> None) does NOT resurrect cook_log.rating=5
        cook_res = self.client.post(
            f"/api/recipes/{self.recipe.id}/cook",
            json={
                "completion_request_id": "cook-clear-rating-1",
                "date": "2026-06-10",
                "meal_type": "dinner",
                "servings": 2,
                "participant_user_ids": [self.user.id],
                "rating": 5,
            },
        )
        self.assertEqual(cook_res.status_code, 200, cook_res.text)
        cook_meal_id = cook_res.json()["meal_log_id"]
        meal_detail = self.client.get("/api/meal-logs", params={"date_from": "2026-06-10", "date_to": "2026-06-10"}).json()[0]
        cook_entry_id = meal_detail["food_entries"][0]["id"]

        # Edit to 2.0, then clear to None
        edit_res = self.client.patch(
            f"/api/meal-logs/{cook_meal_id}",
            json={
                "expected_row_version": meal_detail["row_version"],
                "food_entry_ratings": [{"id": cook_entry_id, "rating": 2.0}],
            },
        )
        self.assertEqual(edit_res.status_code, 200, edit_res.text)
        clear_res = self.client.patch(
            f"/api/meal-logs/{cook_meal_id}",
            json={
                "expected_row_version": edit_res.json()["row_version"],
                "food_entry_ratings": [{"id": cook_entry_id, "rating": None}],
            },
        )
        self.assertEqual(clear_res.status_code, 200, clear_res.text)
        with self.SessionLocal() as db:
            recipe = db.scalar(
                select(Recipe).where(Recipe.id == self.recipe.id).options(selectinload(Recipe.cook_logs))
            )
            food = db.scalar(
                select(Food)
                .where(Food.id == self.recipe_food.id)
                .options(selectinload(Food.recipe).selectinload(Recipe.cook_logs))
            )
            meal_logs = list(
                db.scalars(
                    select(MealLog)
                    .where(MealLog.id == cook_meal_id)
                    .options(selectinload(MealLog.food_entries))
                )
            )
            assert recipe is not None and food is not None
            self.assertEqual(recipe_rating_bonus(recipe, meal_logs=meal_logs, foods=[food]), 0)
            self.assertEqual(collect_food_ratings(food, meal_logs), [])

        # 4. canonicalize_meal_rating rejects non-finite, bool, non-numeric, out-of-range values
        for bad_val in (float("nan"), float("inf"), float("-inf"), True, False, "abc", 0.4, 5.1, 10.0):
            with self.assertRaises(MealLogReferenceError) as raised:
                canonicalize_meal_rating(bad_val)  # type: ignore[arg-type]
            self.assertEqual(raised.exception.code, "meal_log_rating_invalid")

        # 5. Detached Food without loaded recipe does not raise DetachedInstanceError
        with self.SessionLocal() as db:
            detached_food = db.scalar(select(Food).where(Food.id == self.recipe_food.id))
            assert detached_food is not None
        self.assertEqual(collect_food_ratings(detached_food, []), [])

        # 6. Relationship-appended unflushed MealLogFood is caught by duplicate check
        with self.SessionLocal() as db:
            meal_rel, _ = create_meal_log_with_entries(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                date=date(2026, 6, 11),
                meal_type=MealType.LUNCH,
                entries=[MealEntryWrite(food_id=self.takeout_food.id, servings=Decimal("1"))],
                participant_user_ids=[self.user.id],
            )
            db.flush()
            db.refresh(meal_rel)
            # Append via ORM relationship without flush (meal_log_id still None on child)
            meal_rel.food_entries.append(
                MealLogFood(
                    id="unflushed-rel-entry",
                    food_id=self.snack_food.id,
                    servings=Decimal("1"),
                    note="",
                )
            )
            with self.assertRaises(MealLogReferenceError) as rel_dup:
                append_meal_log_entries(
                    db,
                    meal_log=meal_rel,
                    entries=[MealEntryWrite(food_id=self.snack_food.id, servings=Decimal("1"))],
                )
            self.assertEqual(rel_dup.exception.code, "duplicate_meal_log_food")
            db.rollback()

        # 7. MealRatingPolicy treats 4.25 vs existing 4.3 as all_targets_satisfied (no-op)
        from app.services.ai_auto_execution.policy_types import (
            EffectiveAuthorization,
            IntentEvidenceValidation,
        )

        with self.SessionLocal() as db:
            rated_meal, rated_entries = create_meal_log_with_entries(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                date=date(2026, 6, 12),
                meal_type=MealType.LUNCH,
                entries=[MealEntryWrite(food_id=self.takeout_food.id, servings=Decimal("1"), rating=4.3)],
                participant_user_ids=[self.user.id],
            )
            db.commit()
            policy = MealRatingPolicy()
            payload = {
                "draftType": "meal_log",
                "schemaVersion": "meal_log_operation.v1",
                "action": "rate_food",
                "targetId": rated_meal.id,
                "expectedRowVersion": rated_meal.row_version,
                "before": {"id": rated_meal.id},
                "payload": {"foodEntryRatings": [{"id": rated_entries[0].id, "rating": 4.25}]},
            }
            decision = policy.evaluate(
                AutoExecutionPolicyContext(
                    db=db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    draft_type="meal_log",
                    payload=payload,
                    evidence=IntentEvidenceValidation(
                        clarity="clear",
                        normalized_evidence={},
                        verified_fields=frozenset(
                            {
                                "action",
                                "targetId",
                                "payload.foodEntryRatings[0].id",
                                "payload.foodEntryRatings[0].rating",
                            }
                        ),
                        verified_values={
                            "action": "meal_log.rate_food",
                            "targetId": rated_meal.id,
                            "payload.foodEntryRatings[0].id": rated_entries[0].id,
                            "payload.foodEntryRatings[0].rating": 4.25,
                        },
                    ),
                    authorization=EffectiveAuthorization(
                        enabled=True,
                        source="system_default",
                        snapshot={},
                        reason_codes=(),
                    ),
                    auto_execution_attempted=True,
                    has_continuation=False,
                    registered_revert_adapters=frozenset({"meal_log.rating.v1"}),
                )
            )
            self.assertTrue(decision.allowed)
            self.assertTrue(decision.all_targets_satisfied)

        # 8. Hash consistency for None vs [], blank participant validation, and completed plan replay checks
        req_none = RecordMealRequest.model_validate(
            {
                "client_request_id": "req-empty-1",
                "date": "2026-06-13",
                "meal_type": "lunch",
                "target": {"kind": "new"},
                "entries": [{"food_id": self.takeout_food.id, "servings": 1}],
            }
        )
        req_empty = RecordMealRequest.model_validate(
            {
                "client_request_id": "req-empty-2",
                "date": "2026-06-13",
                "meal_type": "lunch",
                "target": {"kind": "new"},
                "entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "participant_user_ids": [],
            }
        )
        self.assertEqual(canonical_record_request_hash(req_none), canonical_record_request_hash(req_empty))

        blank_part_rec = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "req-blank-part",
                "date": "2026-06-13",
                "meal_type": "lunch",
                "target": {"kind": "new"},
                "entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "participant_user_ids": ["   "],
            },
        )
        self.assertEqual(blank_part_rec.status_code, 422, blank_part_rec.text)

        with self.SessionLocal() as db:
            replay_plan = FoodPlanItem(
                id="plan-replay-part",
                family_id=self.family.id,
                food_id=self.takeout_food.id,
                plan_date=date(2026, 6, 14),
                meal_type=MealType.LUNCH,
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(replay_plan)
            db.commit()
            db.refresh(replay_plan)
            replay_version = replay_plan.row_version

        first_comp = self.client.post(
            "/api/food-plan/plan-replay-part/complete",
            json={
                "expected_food_plan_item_row_version": replay_version,
                "target_meal_log_id": "   ",
                "participant_user_ids": [self.user.id, self.member.id],
            },
        )
        self.assertEqual(first_comp.status_code, 200, first_comp.text)
        # Same participant_user_ids -> idempotent replay 200
        same_replay = self.client.post(
            "/api/food-plan/plan-replay-part/complete",
            json={
                "expected_food_plan_item_row_version": replay_version,
                "participant_user_ids": [self.member.id, self.user.id],
            },
        )
        self.assertEqual(same_replay.status_code, 200, same_replay.text)
        # Different valid participant_user_ids -> 409 already completed
        diff_replay = self.client.post(
            "/api/food-plan/plan-replay-part/complete",
            json={
                "expected_food_plan_item_row_version": replay_version,
                "participant_user_ids": [self.user.id],
            },
        )
        self.assertEqual(diff_replay.status_code, 409, diff_replay.text)
        # Cross-family participant_user_ids on replay -> 404
        cross_replay = self.client.post(
            "/api/food-plan/plan-replay-part/complete",
            json={
                "expected_food_plan_item_row_version": replay_version,
                "participant_user_ids": [self.other_user.id],
            },
        )
        self.assertEqual(cross_replay.status_code, 404, cross_replay.text)

        # 9. Cook append writes quantized rating onto appended MealLogFood
        append_target = self.client.post(
            "/api/meal-logs",
            json={
                "date": "2026-06-15",
                "meal_type": "dinner",
                "food_entries": [{"food_id": self.takeout_food.id, "servings": 1}],
                "participant_user_ids": [self.user.id],
            },
        ).json()
        cook_append = self.client.post(
            f"/api/recipes/{self.recipe.id}/cook",
            json={
                "completion_request_id": "cook-append-rated-1",
                "date": "2026-06-15",
                "meal_type": "dinner",
                "servings": 2,
                "participant_user_ids": [self.user.id],
                "rating": 4,
                "target_meal_log_id": append_target["id"],
                "expected_meal_log_row_version": append_target["row_version"],
            },
        )
        self.assertEqual(cook_append.status_code, 200, cook_append.text)
        with self.SessionLocal() as db:
            meal = db.scalar(
                select(MealLog)
                .where(MealLog.id == append_target["id"])
                .options(selectinload(MealLog.food_entries))
            )
            assert meal is not None
            by_food = {entry.food_id: entry for entry in meal.food_entries}
            self.assertEqual(by_food[self.recipe_food.id].rating, Decimal("4.0"))

    def test_round2_audit_regressions(self) -> None:
        from types import SimpleNamespace

        from app.services.ai_revert.adapters.meal_rating import MealRatingRevertAdapter
        from app.services.ai_revert.types import AIRevertContext

        # 1. Pre-quantize range checks reject 0.45..0.49 and 5.01..5.04
        for boundary_val in (0.45, 0.49, 5.01, 5.04):
            with self.assertRaises(MealLogReferenceError) as raised:
                canonicalize_meal_rating(boundary_val)
            self.assertEqual(raised.exception.code, "meal_log_rating_invalid")

        # 2. append -> dirty note mutation -> second append of same food_id must still reject duplicate
        with self.SessionLocal() as db:
            meal_dup, _ = create_meal_log_with_entries(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                date=date(2026, 6, 16),
                meal_type=MealType.LUNCH,
                entries=[MealEntryWrite(food_id=self.takeout_food.id, servings=Decimal("1"))],
                participant_user_ids=[self.user.id],
            )
            db.flush()
            loaded_meal = db.scalar(
                select(MealLog)
                .where(MealLog.id == meal_dup.id)
                .options(selectinload(MealLog.food_entries))
            )
            assert loaded_meal is not None
            created1 = append_meal_log_entries(
                db,
                meal_log=loaded_meal,
                entries=[MealEntryWrite(food_id=self.snack_food.id, servings=Decimal("1"))],
            )
            created1[0].note = "edited-note"
            with self.assertRaises(MealLogReferenceError) as dup2:
                append_meal_log_entries(
                    db,
                    meal_log=loaded_meal,
                    entries=[MealEntryWrite(food_id=self.snack_food.id, servings=Decimal("1"))],
                )
            self.assertEqual(dup2.exception.code, "duplicate_meal_log_food")
            db.rollback()

        # 3. Duplicate entry_id [None, 4.0] collapses to final 4.0 without clearing RecipeCookLog.rating
        cook_res = self.client.post(
            f"/api/recipes/{self.recipe.id}/cook",
            json={
                "completion_request_id": "cook-dup-entry-rate-1",
                "date": "2026-06-17",
                "meal_type": "dinner",
                "servings": 2,
                "participant_user_ids": [self.user.id],
                "rating": 5,
            },
        )
        self.assertEqual(cook_res.status_code, 200, cook_res.text)
        cook_meal_id = cook_res.json()["meal_log_id"]
        cook_log_id = cook_res.json()["cook_log_id"]
        meal_detail = self.client.get(
            "/api/meal-logs",
            params={"date_from": "2026-06-17", "date_to": "2026-06-17"},
        ).json()[0]
        entry_id = meal_detail["food_entries"][0]["id"]

        patch_dup = self.client.patch(
            f"/api/meal-logs/{cook_meal_id}",
            json={
                "expected_row_version": meal_detail["row_version"],
                "food_entry_ratings": [
                    {"id": entry_id, "rating": None},
                    {"id": entry_id, "rating": 4.0},
                ],
            },
        )
        self.assertEqual(patch_dup.status_code, 200, patch_dup.text)
        self.assertEqual(patch_dup.json()["food_entries"][0]["rating"], 4.0)
        with self.SessionLocal() as db:
            cook_log = db.get(RecipeCookLog, cook_log_id)
            assert cook_log is not None
            self.assertEqual(cook_log.rating, 5)

        # 4. AI rate_food clearing cooked meal captures cleared_cook_logs and revert restores BOTH entry & cook_log
        with self.SessionLocal() as db:
            meal_row = db.get(MealLog, cook_meal_id)
            assert meal_row is not None
            revert_capture: dict[str, object] = {}
            execute_meal_log_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "rate_food",
                    "targetId": meal_row.id,
                    "expectedRowVersion": meal_row.row_version,
                    "before": {"id": meal_row.id},
                    "payload": {"foodEntryRatings": [{"id": entry_id, "rating": None}]},
                },
                concurrency_strategy="field_patch",
                revert_capture=revert_capture,
            )
            db.commit()

            cleared_entry = db.get(MealLogFood, entry_id)
            cleared_cook = db.get(RecipeCookLog, cook_log_id)
            assert cleared_entry is not None and cleared_cook is not None
            self.assertIsNone(cleared_entry.rating)
            self.assertIsNone(cleared_cook.rating)
            self.assertEqual(
                revert_capture.get("cleared_cook_logs"),
                [{"cook_log_id": cook_log_id, "before_rating": 5}],
            )

            adapter = MealRatingRevertAdapter()
            adapter.revert(
                AIRevertContext(
                    db=db,
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    operation=SimpleNamespace(revert_context_json=revert_capture),  # type: ignore[arg-type]
                    now=datetime.now(timezone.utc),
                )
            )
            db.commit()

            restored_entry = db.get(MealLogFood, entry_id)
            restored_cook = db.get(RecipeCookLog, cook_log_id)
            assert restored_entry is not None and restored_cook is not None
            self.assertEqual(restored_entry.rating, Decimal("4.0"))
            self.assertEqual(restored_cook.rating, 5)

    def test_patch_meal_log_with_bound_or_pending_succeeded_image_job_preserves_edits_and_bumps_once(
        self,
    ) -> None:
        from app.core.enums import MediaSource

        with self.SessionLocal() as db:
            food = Food(
                id="food-patch-img-preserve",
                family_id=self.family.id,
                name="青椒肉丝",
                type=FoodType.SELF_MADE,
                category="家常菜",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            meal_log = MealLog(
                id="meal-patch-img-preserve",
                family_id=self.family.id,
                date=date(2026, 12, 1),
                meal_type=MealType.LUNCH,
                participant_user_ids=[self.user.id],
                notes="旧备注",
                mood="一般",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            entry = MealLogFood(
                id="entry-patch-img-preserve",
                meal_log_id=meal_log.id,
                food_id=food.id,
                servings=Decimal("1"),
                note="",
                rating=None,
            )
            bound_photo = MediaAsset(
                id="photo-bound-replay",
                family_id=self.family.id,
                name="bound.svg",
                url="/media/bound.svg",
                file_path=f"{self.family.id}/bound.svg",
                source=MediaSource.AI,
                alt="bound",
                entity_type="meal_log",
                entity_id=meal_log.id,
                created_by=self.user.id,
            )
            bound_job = AIImageGenerationJob(
                id="job-bound-replay",
                family_id=self.family.id,
                user_id=self.user.id,
                status="succeeded",
                bind_status="bound",
                target_entity_type="meal_log",
                target_entity_id=meal_log.id,
                generated_media_id=bound_photo.id,
                request_payload={"mode": "text", "entity_type": "meal_log"},
            )
            pending_photo = MediaAsset(
                id="photo-pending-bind",
                family_id=self.family.id,
                name="pending.svg",
                url="/media/pending.svg",
                file_path=f"{self.family.id}/pending.svg",
                source=MediaSource.AI,
                alt="pending",
                entity_type=None,
                entity_id=None,
                created_by=self.user.id,
            )
            pending_job = AIImageGenerationJob(
                id="job-pending-succeeded",
                family_id=self.family.id,
                user_id=self.user.id,
                status="succeeded",
                bind_status="pending",
                target_entity_type="meal_log",
                target_entity_id=meal_log.id,
                generated_media_id=pending_photo.id,
                request_payload={"mode": "text", "entity_type": "meal_log", "bind_strategy": "append"},
            )
            db.add_all([food, meal_log, entry, bound_photo, bound_job, pending_photo, pending_job])
            db.commit()
            initial_version = int(meal_log.row_version)

        # 1. Replaying an already-bound job during PATCH must preserve notes/mood/ratings and bump row_version once.
        res_bound = self.client.patch(
            f"/api/meal-logs/{meal_log.id}",
            json={
                "expected_row_version": initial_version,
                "notes": "重放已绑图后的新备注",
                "mood": "4.5 分",
                "food_entry_ratings": [{"id": entry.id, "rating": 4.5}],
                "pending_image_job_id": bound_job.id,
            },
        )
        self.assertEqual(res_bound.status_code, 200, res_bound.text)
        body_bound = res_bound.json()
        self.assertEqual(body_bound["notes"], "重放已绑图后的新备注")
        self.assertEqual(body_bound["mood"], "4.5 分")
        self.assertEqual(body_bound["food_entries"][0]["rating"], 4.5)
        self.assertEqual(body_bound["row_version"], initial_version + 1)
        self.assertEqual([photo["id"] for photo in body_bound["photos"]], [bound_photo.id])

        # 2. Binding a newly succeeded pending job during PATCH must also preserve outer edits and bump row_version once.
        res_pending = self.client.patch(
            f"/api/meal-logs/{meal_log.id}",
            json={
                "expected_row_version": initial_version + 1,
                "notes": "首次绑图后的新备注",
                "mood": "5 分",
                "food_entry_ratings": [{"id": entry.id, "rating": 5.0}],
                "pending_image_job_id": pending_job.id,
            },
        )
        self.assertEqual(res_pending.status_code, 200, res_pending.text)
        body_pending = res_pending.json()
        self.assertEqual(body_pending["notes"], "首次绑图后的新备注")
        self.assertEqual(body_pending["mood"], "5 分")
        self.assertEqual(body_pending["food_entries"][0]["rating"], 5.0)
        self.assertEqual(body_pending["row_version"], initial_version + 2)
        self.assertEqual(
            sorted(photo["id"] for photo in body_pending["photos"]),
            sorted([bound_photo.id, pending_photo.id]),
        )

    def test_patch_meal_log_notes_only_without_ratings_preserves_legacy_cook_log_rating(
        self,
    ) -> None:
        with self.SessionLocal() as db:
            recipe = Recipe(
                id="recipe-notes-preserve-legacy",
                family_id=self.family.id,
                title="糖醋里脊",
                servings=2,
                prep_minutes=25,
                difficulty=Difficulty.MEDIUM,
                tips="",
                scene_tags=[],
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            food = Food(
                id="food-notes-preserve-legacy",
                family_id=self.family.id,
                name="糖醋里脊",
                type=FoodType.SELF_MADE,
                category="家常菜",
                recipe_id=recipe.id,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            meal_log = MealLog(
                id="meal-notes-preserve-legacy",
                family_id=self.family.id,
                date=date(2026, 12, 1),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id],
                notes="",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            entry = MealLogFood(
                id="entry-notes-preserve-legacy",
                meal_log_id=meal_log.id,
                food_id=food.id,
                servings=Decimal("1"),
                note="",
                rating=None,
            )
            cook_log = RecipeCookLog(
                id="cook-notes-preserve-legacy",
                family_id=self.family.id,
                recipe_id=recipe.id,
                meal_log_id=meal_log.id,
                cook_date=date(2026, 12, 1),
                meal_type=MealType.DINNER,
                servings=Decimal("2"),
                result_note="",
                adjustments="",
                rating=5,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([recipe, food, meal_log, entry, cook_log])
            db.commit()
            version = int(meal_log.row_version)

        res = self.client.patch(
            f"/api/meal-logs/{meal_log.id}",
            json={
                "expected_row_version": version,
                "notes": "只补一句备注",
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        with self.SessionLocal() as db:
            persisted_cook = db.get(RecipeCookLog, cook_log.id)
            assert persisted_cook is not None
            self.assertEqual(persisted_cook.rating, 5)

    def test_patch_meal_log_clearing_media_ids_and_attaching_succeeded_job_binds_and_bumps_once(
        self,
    ) -> None:
        from app.core.enums import MediaSource

        with self.SessionLocal() as db:
            food = Food(
                id="food-clear-media-bind",
                family_id=self.family.id,
                name="清炒时蔬",
                type=FoodType.SELF_MADE,
                category="家常菜",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            meal_log = MealLog(
                id="meal-clear-media-bind",
                family_id=self.family.id,
                date=date(2026, 12, 1),
                meal_type=MealType.DINNER,
                participant_user_ids=[self.user.id],
                notes="原备注",
                mood="",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            entry = MealLogFood(
                id="entry-clear-media-bind",
                meal_log_id=meal_log.id,
                food_id=food.id,
                servings=Decimal("1"),
                note="",
                rating=None,
            )
            old_upload = MediaAsset(
                id="photo-old-upload-clear",
                family_id=self.family.id,
                name="old.jpg",
                url="/media/old.jpg",
                file_path=f"{self.family.id}/old.jpg",
                source=MediaSource.UPLOAD,
                alt="old",
                entity_type="meal_log",
                entity_id=meal_log.id,
                created_by=self.user.id,
            )
            gen_photo = MediaAsset(
                id="photo-gen-after-clear",
                family_id=self.family.id,
                name="gen.svg",
                url="/media/gen.svg",
                file_path=f"{self.family.id}/gen.svg",
                source=MediaSource.AI,
                alt="gen",
                entity_type=None,
                entity_id=None,
                created_by=self.user.id,
            )
            job = AIImageGenerationJob(
                id="job-gen-after-clear",
                family_id=self.family.id,
                user_id=self.user.id,
                status="succeeded",
                bind_status="pending",
                target_entity_type="meal_log",
                target_entity_id=meal_log.id,
                generated_media_id=gen_photo.id,
                request_payload={"mode": "text", "entity_type": "meal_log"},
            )
            db.add_all([food, meal_log, entry, old_upload, gen_photo, job])
            db.commit()
            initial_version = int(meal_log.row_version)

        res = self.client.patch(
            f"/api/meal-logs/{meal_log.id}",
            json={
                "expected_row_version": initial_version,
                "notes": "删掉旧上传图并换用AI图",
                "media_ids": [],
                "pending_image_job_id": job.id,
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["notes"], "删掉旧上传图并换用AI图")
        self.assertEqual(body["row_version"], initial_version + 1)
        self.assertEqual([photo["id"] for photo in body["photos"]], [gen_photo.id])


if __name__ == "__main__":
    unittest.main()
