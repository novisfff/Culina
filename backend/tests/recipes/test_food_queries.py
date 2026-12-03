from datetime import date
from decimal import Decimal

from sqlalchemy import select

from ._support import *

from app.core.enums import FoodType, InventoryStatus, InventoryTargetType, MealType
from app.models.domain import Food, InventoryItem, MealLog, MealLogFood, SearchIndexJob
from app.services.food_inventory import load_food_stock_summary
from app.services.meal_log_foods import (
    can_delete_record_created_food,
    create_minimal_meal_food,
    is_food_recommendation_eligible,
)
from app.services.search.documents import build_food_search_document, build_ingredient_search_document
from app.services.search.indexing import upsert_search_document


class RecipeFoodQueriesTestCase(RecipeApiTestCase):
        def _create_minimal_food_with_one_meal(
            self,
            *,
            name: str = "酸汤牛肉",
            food_type: FoodType = FoodType.SELF_MADE,
            meal_date: date = date(2026, 7, 14),
            meal_id: str | None = None,
        ) -> str:
            with self.SessionLocal() as db:
                food = create_minimal_meal_food(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    name=name,
                    food_type=food_type,
                )
                food_id = food.id
                resolved_meal_id = meal_id or f"meal-{food_id}"
                meal_log = MealLog(
                    id=resolved_meal_id,
                    family_id=self.family.id,
                    date=meal_date,
                    meal_type=MealType.DINNER,
                    participant_user_ids=[],
                    notes="",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(meal_log)
                db.flush()
                db.add(
                    MealLogFood(
                        id=f"meal-food-{resolved_meal_id}",
                        meal_log_id=meal_log.id,
                        food_id=food_id,
                        servings=1,
                        note="",
                    )
                )
                db.commit()
                return food_id

        def _add_distinct_meal(self, food_id: str, *, meal_id: str, meal_date: date) -> None:
            with self.SessionLocal() as db:
                meal_log = MealLog(
                    id=meal_id,
                    family_id=self.family.id,
                    date=meal_date,
                    meal_type=MealType.DINNER,
                    participant_user_ids=[],
                    notes="",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add(meal_log)
                db.flush()
                db.add(
                    MealLogFood(
                        id=f"meal-food-{meal_id}",
                        meal_log_id=meal_log.id,
                        food_id=food_id,
                        servings=1,
                        note="",
                    )
                )
                db.commit()

        def _recommendation_ids(self, *, now: str = "2026-07-15T18:00:00", limit: int = 12) -> list[str]:
            response = self.client.get(f"/api/foods/recommendations?now={now}&limit={limit}")
            self.assertEqual(response.status_code, 200, response.text)
            return [item["food"]["id"] for item in response.json()["items"]]

        def test_minimal_self_made_food_has_no_recipe_or_completion_debt(self) -> None:
            with self.SessionLocal() as db:
                food = create_minimal_meal_food(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    name="  酸汤牛肉  ",
                    food_type=FoodType.SELF_MADE,
                )
                db.commit()
                self.assertEqual(food.name, "酸汤牛肉")
                self.assertEqual(food.type, "selfMade")
                self.assertEqual(food.category, "家常菜")
                self.assertIsNone(food.recipe_id)
                self.assertFalse(food.favorite)
                self.assertIsNone(
                    load_food_stock_summary(db, family_id=self.family.id, food=food, today=date(2026, 7, 15)).total_quantity
                )
                self.assertTrue(can_delete_record_created_food(db, food))
                job = db.scalar(
                    select(SearchIndexJob).where(
                        SearchIndexJob.family_id == self.family.id,
                        SearchIndexJob.entity_type == "food",
                        SearchIndexJob.entity_id == food.id,
                    )
                )
                self.assertIsNotNone(job)

            create_response = self.client.post(
                "/api/foods",
                json={
                    "name": "家常菜直接创建",
                    "type": "selfMade",
                    "category": "家常菜",
                    "flavor_tags": [],
                    "scene_tags": [],
                    "suitable_meal_types": ["dinner"],
                    "source_name": "",
                    "purchase_source": "",
                    "scene": "",
                    "notes": "",
                    "routine_note": "",
                    "stock_unit": "",
                    "storage_location": "",
                    "favorite": False,
                    "media_ids": [],
                },
            )
            self.assertEqual(create_response.status_code, 400, create_response.text)

        def test_one_use_minimal_food_is_excluded_until_a_qualification_signal(self) -> None:
            food_id = self._create_minimal_food_with_one_meal()
            self.assertNotIn(food_id, self._recommendation_ids())

            self._add_distinct_meal(food_id, meal_id="meal-second-use", meal_date=date(2026, 7, 15))
            self.assertIn(food_id, self._recommendation_ids(now="2026-07-16T18:00:00"))

        def test_one_use_minimal_food_qualifies_via_favorite_stock_source_or_recipe(self) -> None:
            cases = [
                ("favorite", FoodType.SELF_MADE, {"favorite": True}),
                ("stock", FoodType.READY_MADE, {"_add_batch": True}),
                ("source_name", FoodType.SELF_MADE, {"source_name": "楼下馆子"}),
                ("purchase_source", FoodType.SELF_MADE, {"purchase_source": "超市"}),
                ("recipe_id", FoodType.SELF_MADE, {"recipe_id": "recipe-eligibility-signal"}),
            ]
            for label, ftype, updates in cases:
                with self.subTest(signal=label):
                    food_id = self._create_minimal_food_with_one_meal(
                        name=f"最小菜-{label}",
                        food_type=ftype,
                        meal_id=f"meal-minimal-{label}",
                    )
                    self.assertNotIn(food_id, self._recommendation_ids())
                    with self.SessionLocal() as db:
                        food = db.get(Food, food_id)
                        self.assertIsNotNone(food)
                        assert food is not None
                        if updates.get("_add_batch"):
                            food.default_unit = "份"
                            db.add(
                                InventoryItem(
                                    id=f"inv-minimal-{food_id}",
                                    family_id=self.family.id,
                                    target_type=InventoryTargetType.FOOD.value,
                                    ingredient_id=None,
                                    food_id=food_id,
                                    quantity=Decimal("1"),
                                    consumed_quantity=Decimal("0"),
                                    disposed_quantity=Decimal("0"),
                                    unit="份",
                                    entered_quantity=Decimal("1"),
                                    entered_unit="份",
                                    status=InventoryStatus.FRESH,
                                    purchase_date=date(2026, 7, 14),
                                    storage_location="冷藏",
                                    created_by=self.user.id,
                                    updated_by=self.user.id,
                                )
                            )
                        else:
                            for key, value in updates.items():
                                setattr(food, key, value)
                        db.commit()
                    self.assertIn(food_id, self._recommendation_ids())

        def test_same_meal_duplicate_history_counts_once_for_recommendation(self) -> None:
            from sqlalchemy.exc import IntegrityError

            food_id = self._create_minimal_food_with_one_meal(meal_id="meal-minimal-dup")
            with self.SessionLocal() as db:
                meal_log = db.get(MealLog, "meal-minimal-dup")
                self.assertIsNotNone(meal_log)
                assert meal_log is not None
                food = db.get(Food, food_id)
                self.assertIsNotNone(food)
                assert food is not None
                self.assertFalse(is_food_recommendation_eligible(food, 1, target_date=date(2026, 7, 15)))
                # PR-M2-05A enforces (meal_log_id, food_id) uniqueness at the DB level.
                db.add(
                    MealLogFood(
                        id="meal-food-minimal-dup-2",
                        meal_log_id=meal_log.id,
                        food_id=food_id,
                        servings=1,
                        note="同餐重复",
                    )
                )
                with self.assertRaises(IntegrityError):
                    db.commit()
                db.rollback()
            self.assertNotIn(food_id, self._recommendation_ids())

        def test_food_and_ingredient_lists_support_search_and_pagination(self) -> None:
            with self.SessionLocal() as db:
                other_family = Family(id="family-other", name="其他家庭", motto="", location="")
                db.add_all(
                    [
                        other_family,
                        Ingredient(
                            id="ingredient-potato",
                            family_id=self.family.id,
                            name="土豆",
                            category="蔬菜",
                            default_unit="个",
                            unit_conversions=[],
                            default_storage="阴凉",
                            default_expiry_mode=IngredientExpiryMode.NONE,
                            notes="",
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                        Ingredient(
                            id="ingredient-potato-starch",
                            family_id=self.family.id,
                            name="土豆淀粉",
                            category="调料",
                            default_unit="袋",
                            unit_conversions=[],
                            default_storage="阴凉",
                            default_expiry_mode=IngredientExpiryMode.NONE,
                            notes="勾芡备用",
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                        Ingredient(
                            id="ingredient-other-family",
                            family_id=other_family.id,
                            name="家庭外番茄",
                            category="蔬菜",
                            default_unit="个",
                            unit_conversions=[],
                            default_storage="冷藏",
                            default_expiry_mode=IngredientExpiryMode.NONE,
                            notes="",
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                        Food(
                            id="food-tomato-rice",
                            family_id=self.family.id,
                            name="番茄烩饭",
                            type=FoodType.READY_MADE.value,
                            category="主食",
                            flavor_tags=[],
                            suitable_meal_types=["lunch"],
                            source_name="",
                            purchase_source="",
                            scene="午餐",
                            notes="",
                            routine_note="",
                            favorite=False,
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                        Food(
                            id="food-tomato-soup",
                            family_id=self.family.id,
                            name="番茄汤",
                            type=FoodType.READY_MADE.value,
                            category="汤",
                            flavor_tags=[],
                            suitable_meal_types=["dinner"],
                            source_name="",
                            purchase_source="",
                            scene="晚餐",
                            notes="",
                            routine_note="",
                            favorite=False,
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                        Food(
                            id="food-potato-beef",
                            family_id=self.family.id,
                            name="土豆牛肉",
                            type=FoodType.READY_MADE.value,
                            category="家常菜",
                            flavor_tags=[],
                            suitable_meal_types=["dinner"],
                            source_name="",
                            purchase_source="",
                            scene="晚餐",
                            notes="",
                            routine_note="",
                            favorite=False,
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                        Food(
                            id="food-other-family",
                            family_id=other_family.id,
                            name="家庭外番茄饭",
                            type=FoodType.READY_MADE.value,
                            category="主食",
                            flavor_tags=[],
                            suitable_meal_types=["lunch"],
                            source_name="",
                            purchase_source="",
                            scene="午餐",
                            notes="",
                            routine_note="",
                            favorite=False,
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                    ]
                )
                db.flush()
                for ingredient in db.scalars(select(Ingredient)):
                    upsert_search_document(db, build_ingredient_search_document(ingredient))
                for food in db.scalars(select(Food)):
                    upsert_search_document(db, build_food_search_document(food))
                db.commit()

            first_ingredient_page = self.client.get("/api/ingredients?limit=1&offset=0")
            second_ingredient_page = self.client.get("/api/ingredients?limit=1&offset=1")
            self.assertEqual(first_ingredient_page.status_code, 200, first_ingredient_page.text)
            self.assertEqual(second_ingredient_page.status_code, 200, second_ingredient_page.text)
            ingredient_page_ids = {
                first_ingredient_page.json()[0]["id"],
                second_ingredient_page.json()[0]["id"],
            }
            self.assertEqual(len(ingredient_page_ids), 2)
            self.assertNotIn("ingredient-other-family", ingredient_page_ids)

            ingredient_search = self.client.get("/api/ingredients?q=%E5%9C%9F%E8%B1%86&limit=6&offset=0")
            self.assertEqual(ingredient_search.status_code, 200, ingredient_search.text)
            self.assertEqual([item["id"] for item in ingredient_search.json()], ["ingredient-potato", "ingredient-potato-starch"])
            second_ingredient_search_page = self.client.get("/api/ingredients?q=%E5%9C%9F%E8%B1%86&limit=1&offset=1")
            self.assertEqual(second_ingredient_search_page.status_code, 200, second_ingredient_search_page.text)
            self.assertEqual([item["id"] for item in second_ingredient_search_page.json()], ["ingredient-potato-starch"])

            first_food_page = self.client.get("/api/foods?limit=1&offset=0")
            second_food_page = self.client.get("/api/foods?limit=1&offset=1")
            self.assertEqual(first_food_page.status_code, 200, first_food_page.text)
            self.assertEqual(second_food_page.status_code, 200, second_food_page.text)
            food_page_ids = {
                first_food_page.json()[0]["id"],
                second_food_page.json()[0]["id"],
            }
            self.assertEqual(len(food_page_ids), 2)
            self.assertNotIn("food-other-family", food_page_ids)

            food_search = self.client.get("/api/foods?q=%E7%95%AA%E8%8C%84&limit=6&offset=0")
            self.assertEqual(food_search.status_code, 200, food_search.text)
            self.assertEqual([item["id"] for item in food_search.json()], ["food-tomato-rice", "food-tomato-soup"])
            second_food_search_page = self.client.get("/api/foods?q=%E7%95%AA%E8%8C%84&limit=1&offset=1")
            self.assertEqual(second_food_search_page.status_code, 200, second_food_search_page.text)
            self.assertEqual([item["id"] for item in second_food_search_page.json()], ["food-tomato-soup"])

        def test_food_recommendations_infer_next_meal_and_return_actions(self) -> None:
            dinner_recipe = self.create_recipe(auto_create_food=True, title="可做晚餐")
            with self.SessionLocal() as db:
                dinner_food = db.scalar(select(Food).where(Food.recipe_id == dinner_recipe["id"]))
                self.assertIsNotNone(dinner_food)
                dinner_food.suitable_meal_types = ["dinner"]
                db.add_all(
                    [
                        InventoryItem(
                            id="inventory-rec-tomato",
                            family_id=self.family.id,
                            ingredient_id=self.tomato.id,
                            quantity=Decimal("3"),
                            consumed_quantity=Decimal("0"),
                            unit="个",
                            status=InventoryStatus.FRESH,
                            purchase_date=date(2026, 5, 25),
                            storage_location="冷藏",
                            notes="",
                            low_stock_threshold=Decimal("0"),
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                        InventoryItem(
                            id="inventory-rec-egg",
                            family_id=self.family.id,
                            ingredient_id=self.egg.id,
                            quantity=Decimal("4"),
                            consumed_quantity=Decimal("0"),
                            unit="个",
                            status=InventoryStatus.FRESH,
                            purchase_date=date(2026, 5, 25),
                            storage_location="冷藏",
                            notes="",
                            low_stock_threshold=Decimal("0"),
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                        Food(
                            id="food-lunch-only",
                            family_id=self.family.id,
                            name="午餐便当",
                            type=FoodType.TAKEOUT.value,
                            category="外卖",
                            flavor_tags=[],
                            suitable_meal_types=["lunch"],
                            source_name="便当店",
                            purchase_source="便当店",
                            scene="工作日",
                            notes="",
                            routine_note="午餐备用",
                            favorite=False,
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                    ]
                )
                db.commit()

            response = self.client.get("/api/foods/recommendations?now=2026-05-25T15:30:00&limit=6")
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertEqual(payload["target_meal_type"], "dinner")
            self.assertEqual(payload["target_date"], "2026-05-25")
            self.assertEqual(payload["items"][0]["food"]["name"], "可做晚餐")
            self.assertEqual(payload["items"][0]["primary_action"], "cook_recipe")
            self.assertIn("适合晚餐", payload["items"][0]["reasons"])
            self.assertEqual(payload["items"][0]["recipe_availability"]["availability"], "ready")

        def test_food_recommendations_weight_expiry_recent_history_and_repurchase(self) -> None:
            with self.SessionLocal() as db:
                expiring = Food(
                    id="food-expiring-yogurt",
                    family_id=self.family.id,
                    name="今日到期酸奶",
                    type=FoodType.READY_MADE.value,
                    category="成品",
                    flavor_tags=[],
                    suitable_meal_types=["dinner"],
                    source_name="超市",
                    purchase_source="超市",
                    scene="晚餐",
                    notes="",
                    routine_note="饭后吃",
                    default_unit="盒",
                    favorite=False,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                recent = Food(
                    id="food-recent-noodle",
                    family_id=self.family.id,
                    name="昨天刚吃面",
                    type=FoodType.INSTANT.value,
                    category="速食",
                    flavor_tags=[],
                    suitable_meal_types=["dinner"],
                    source_name="便利店",
                    purchase_source="便利店",
                    scene="晚餐",
                    notes="",
                    routine_note="快手",
                    default_unit="包",
                    rating=5,
                    repurchase=True,
                    favorite=True,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                rejected = Food(
                    id="food-rejected-takeout",
                    family_id=self.family.id,
                    name="不想复购外卖",
                    type=FoodType.TAKEOUT.value,
                    category="外卖",
                    flavor_tags=[],
                    suitable_meal_types=["dinner"],
                    source_name="外卖店",
                    purchase_source="外卖店",
                    scene="晚餐",
                    notes="",
                    routine_note="太咸",
                    rating=2,
                    repurchase=False,
                    favorite=True,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                meal_log = MealLog(
                    id="meal-recent-noodle",
                    family_id=self.family.id,
                    date=date(2026, 5, 24),
                    meal_type=MealType.DINNER,
                    participant_user_ids=[],
                    notes="",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([expiring, recent, rejected, meal_log])
                db.flush()
                db.add_all(
                    [
                        InventoryItem(
                            id="inv-expiring-yogurt",
                            family_id=self.family.id,
                            target_type=InventoryTargetType.FOOD.value,
                            ingredient_id=None,
                            food_id=expiring.id,
                            quantity=Decimal("2"),
                            consumed_quantity=Decimal("0"),
                            disposed_quantity=Decimal("0"),
                            unit="盒",
                            entered_quantity=Decimal("2"),
                            entered_unit="盒",
                            status=InventoryStatus.FRESH,
                            purchase_date=date(2026, 5, 20),
                            expiry_date=date(2026, 5, 25),
                            storage_location="冷藏",
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                        InventoryItem(
                            id="inv-recent-noodle",
                            family_id=self.family.id,
                            target_type=InventoryTargetType.FOOD.value,
                            ingredient_id=None,
                            food_id=recent.id,
                            quantity=Decimal("2"),
                            consumed_quantity=Decimal("0"),
                            disposed_quantity=Decimal("0"),
                            unit="包",
                            entered_quantity=Decimal("2"),
                            entered_unit="包",
                            status=InventoryStatus.FRESH,
                            purchase_date=date(2026, 5, 20),
                            expiry_date=date(2026, 6, 30),
                            storage_location="常温",
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ),
                    ]
                )
                db.add(MealLogFood(id="meal-food-recent-noodle", meal_log_id=meal_log.id, food_id=recent.id, servings=1, note=""))
                db.commit()

            response = self.client.get("/api/foods/recommendations?now=2026-05-25T18:00:00&limit=6")
            self.assertEqual(response.status_code, 200, response.text)
            items = response.json()["items"]
            names = [item["food"]["name"] for item in items]
            self.assertEqual(names[0], "今日到期酸奶")
            self.assertIn("今天到期", items[0]["reasons"])
            scores_by_name = {item["food"]["name"]: item["score"] for item in items}
            self.assertLess(scores_by_name["不想复购外卖"], scores_by_name["昨天刚吃面"])

        def test_recommendations_exclude_expired_stock_before_ranking_and_limit(self) -> None:
            with self.SessionLocal() as db:
                for food_type in (FoodType.READY_MADE, FoodType.INSTANT, FoodType.PACKAGED):
                    for state, expiry in (
                        ("expired", date(2026, 7, 14)),
                        ("today", date(2026, 7, 15)),
                        ("future", date(2026, 7, 18)),
                        ("unknown", None),
                    ):
                        fid = f"expiry-{food_type.value}-{state}"
                        db.add(Food(
                            id=fid,
                            family_id=self.family.id,
                            name=f"{food_type.value}-{state}",
                            type=food_type.value,
                            category="测试食品",
                            suitable_meal_types=["breakfast"],
                            source_name="超市",
                            purchase_source="超市",
                            default_unit="份",
                            favorite=True,
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ))
                        db.flush()
                        db.add(InventoryItem(
                            id=f"inv-{fid}",
                            family_id=self.family.id,
                            target_type=InventoryTargetType.FOOD.value,
                            ingredient_id=None,
                            food_id=fid,
                            quantity=Decimal("2"),
                            consumed_quantity=Decimal("0"),
                            disposed_quantity=Decimal("0"),
                            unit="份",
                            entered_quantity=Decimal("2"),
                            entered_unit="份",
                            status=InventoryStatus.FRESH,
                            purchase_date=date(2026, 7, 10),
                            expiry_date=expiry,
                            storage_location="冷藏",
                            created_by=self.user.id,
                            updated_by=self.user.id,
                        ))
                db.commit()

            # UTC is still yesterday; the household date is July 15.
            for now in ("2026-07-14T23:00:00Z", "2026-07-15T07:00:00+08:00", "2026-07-15T07:00:00"):
                with self.subTest(now=now):
                    response = self.client.get("/api/foods/recommendations", params={"now": now, "limit": 30})
                    self.assertEqual(response.status_code, 200, response.text)
                    payload = response.json()
                    self.assertEqual(payload["target_date"], "2026-07-15")
                    self.assertEqual(payload["target_meal_type"], "breakfast")
                    items = {item["food"]["id"]: item for item in payload["items"]}
                    self.assertEqual(len(items), 9)
                    for food_type in (FoodType.READY_MADE, FoodType.INSTANT, FoodType.PACKAGED):
                        self.assertNotIn(f"expiry-{food_type.value}-expired", items)
                        self.assertIn("今天到期", items[f"expiry-{food_type.value}-today"]["reasons"])
                        self.assertIn(f"expiry-{food_type.value}-future", items)
                        self.assertIn(f"expiry-{food_type.value}-unknown", items)

            response = self.client.get("/api/foods/recommendations", params={"now": "2026-07-15T07:00:00+08:00", "limit": 3})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(len(response.json()["items"]), 3)
            self.assertTrue(all(item["food"]["id"].endswith("-today") for item in response.json()["items"]))

        def test_recommendation_meal_type_matches_for_equivalent_utc_and_local_instants(self) -> None:
            for utc, local, meal_type in (
                ("2026-07-15T04:00:00Z", "2026-07-15T12:00:00+08:00", "lunch"),
                ("2026-07-15T10:00:00Z", "2026-07-15T18:00:00+08:00", "dinner"),
            ):
                with self.subTest(utc=utc):
                    payloads = [self.client.get('/api/foods/recommendations', params={"now": now}).json() for now in (utc, local)]
                    self.assertEqual(payloads[0], payloads[1])
                    self.assertEqual(payloads[0]["target_meal_type"], meal_type)
                    self.assertEqual(payloads[0]["target_date"], "2026-07-15")

        def test_recommendations_use_next_meal_date_for_expiry_cutoff(self) -> None:
            with self.SessionLocal() as db:
                for suffix, expiry in (("tonight", date(2026, 7, 15)), ("tomorrow", date(2026, 7, 16))):
                    fid = f"expiry-{suffix}"
                    db.add(Food(
                        id=fid, family_id=self.family.id, name=suffix,
                        type=FoodType.PACKAGED.value, category="测试食品",
                        suitable_meal_types=["breakfast"], default_unit="份", favorite=True,
                        created_by=self.user.id, updated_by=self.user.id,
                    ))
                    db.flush()
                    db.add(InventoryItem(
                        id=f"inv-{fid}",
                        family_id=self.family.id,
                        target_type=InventoryTargetType.FOOD.value,
                        ingredient_id=None,
                        food_id=fid,
                        quantity=Decimal("1"),
                        consumed_quantity=Decimal("0"),
                        disposed_quantity=Decimal("0"),
                        unit="份",
                        entered_quantity=Decimal("1"),
                        entered_unit="份",
                        status=InventoryStatus.FRESH,
                        purchase_date=date(2026, 7, 10),
                        expiry_date=expiry,
                        storage_location="冷藏",
                        created_by=self.user.id,
                        updated_by=self.user.id,
                    ))
                db.add(MealLog(
                    id="expiry-evening-snack", family_id=self.family.id,
                    date=date(2026, 7, 15), meal_type=MealType.SNACK,
                    participant_user_ids=[], notes="", mood="",
                    created_by=self.user.id, updated_by=self.user.id,
                ))
                db.commit()
            response = self.client.get("/api/foods/recommendations", params={"now": "2026-07-15T14:00:00Z"})
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertEqual(payload["target_date"], "2026-07-16")
            self.assertEqual(payload["target_meal_type"], "breakfast")
            self.assertEqual([item["food"]["id"] for item in payload["items"]], ["expiry-tomorrow"])
