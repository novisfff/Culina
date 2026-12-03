from ._support import *

from app.core.deps import get_current_auth
from app.core.enums import ActivityHighlightKind, InventoryConfirmationSource, MembershipStatus, UserRole
from app.core.utils import utcnow
from app.main import app
from app.models.domain import ActivityLog, FoodPlanItem, InventoryItem, Membership, User
from tests._transaction_failure import fail_next_commit


class RecipeFoodWorkspaceTestCase(RecipeApiTestCase):
        def _create_food_for_plan(self, *, name: str = "计划详情食物") -> dict:
            response = self.client.post(
                "/api/foods",
                json={
                    "name": name,
                    "type": "instant",
                    "category": "速食",
                    "flavor_tags": [],
                    "suitable_meal_types": ["dinner"],
                    "source_name": "",
                    "purchase_source": "",
                    "scene": "",
                    "notes": "",
                    "routine_note": "",
                    "stock_quantity": None,
                    "stock_unit": "",
                    "favorite": False,
                    "media_ids": [],
                },
            )
            self.assertEqual(response.status_code, 201, response.text)
            return response.json()

        def _create_plan_item(self, *, food_id: str, plan_date: str = "2026-05-20") -> dict:
            response = self.client.post(
                "/api/food-plan",
                json={"food_id": food_id, "plan_date": plan_date, "meal_type": "dinner", "note": "详情"},
            )
            self.assertEqual(response.status_code, 201, response.text)
            return response.json()

        def _authenticate_as(self, user_id: str, membership_id: str) -> None:
            def override_auth():
                with self.SessionLocal() as db:
                    user = db.get(User, user_id)
                    membership = db.get(Membership, membership_id)
                    assert user is not None and membership is not None
                    return user, membership

            app.dependency_overrides[get_current_auth] = override_auth

        def _create_family_member(self, *, user_id: str = "user-plan-other") -> tuple[User, Membership]:
            with self.SessionLocal() as db:
                user = User(
                    id=user_id,
                    username=f"{user_id}-login",
                    display_name="其他成员",
                    avatar_seed="",
                    is_active=True,
                )
                membership = Membership(
                    id=f"membership-{user_id}",
                    family_id=self.family.id,
                    user_id=user.id,
                    role=UserRole.MEMBER,
                    status=MembershipStatus.ACTIVE,
                )
                db.add_all([user, membership])
                db.commit()
                db.refresh(user)
                db.refresh(membership)
                return user, membership

        def assert_highlight_kinds(
            self,
            expected: list[ActivityHighlightKind],
        ) -> None:
            with self.SessionLocal() as db:
                rows = list(
                    db.scalars(
                        select(ActivityLog)
                        .where(
                            ActivityLog.family_id == self.family.id,
                            ActivityLog.highlight_kind.is_not(None),
                        )
                        .order_by(ActivityLog.created_at, ActivityLog.id)
                    )
                )
            self.assertEqual([row.highlight_kind for row in rows], expected)

        def test_food_list_returns_inventory_confirmation_fields(self) -> None:
            create_response = self.client.post(
                "/api/foods",
                json={
                    "name": "已盘点牛奶",
                    "type": "instant",
                    "category": "乳制品",
                    "flavor_tags": [],
                    "scene_tags": [],
                    "suitable_meal_types": ["breakfast"],
                    "source_name": "超市",
                    "purchase_source": "附近超市",
                    "scene": "早餐",
                    "notes": "",
                    "routine_note": "",
                    "default_unit": "盒",
                    "default_storage": "冷藏",
                    "favorite": False,
                    "media_ids": [],
                },
            )
            self.assertEqual(create_response.status_code, 201, create_response.text)
            food_created = create_response.json()
            food_id = food_created["id"]
            restock_response = self.client.post(
                f"/api/foods/{food_id}/stock/restock",
                json={
                    "quantity": 2,
                    "unit": "盒",
                    "storage_location": "冷藏",
                    "expected_row_version": food_created["row_version"],
                },
            )
            self.assertEqual(restock_response.status_code, 200, restock_response.text)

            with self.SessionLocal() as db:
                food = db.get(Food, food_id)
                self.assertIsNotNone(food)
                assert food is not None
                confirmed_at = utcnow()
                batch = db.scalar(select(InventoryItem).where(InventoryItem.food_id == food_id))
                self.assertIsNotNone(batch)
                assert batch is not None
                batch.last_confirmed_at = confirmed_at
                batch.last_confirmed_by = self.user.id
                batch.last_confirmation_source = InventoryConfirmationSource.RECONCILIATION
                db.commit()

            list_response = self.client.get("/api/foods")
            self.assertEqual(list_response.status_code, 200, list_response.text)
            payload = next(item for item in list_response.json() if item["id"] == food_id)
            self.assertIsNotNone(payload["inventory_last_confirmed_at"])
            self.assertEqual(payload["inventory_last_confirmed_by"], self.user.id)
            self.assertEqual(payload["inventory_confirmation_source"], "reconciliation")

        def test_food_workspace_fields_update_and_quick_add(self) -> None:
            create_response = self.client.post(
                "/api/foods",
                json={
                    "name": "冷冻牛肉饭",
                    "type": "instant",
                    "category": "速食",
                    "flavor_tags": ["省心", "微辣"],
                    "suitable_meal_types": ["lunch", "dinner"],
                    "source_name": "便利店",
                    "purchase_source": "楼下便利店",
                    "scene": "加班晚餐",
                    "notes": "微波炉 4 分钟",
                    "routine_note": "家里没菜时备用",
                    "price": 18.9,
                    "rating": 4,
                    "repurchase": True,
                    "default_unit": "盒",
                    "default_storage": "冷冻",
                    "favorite": True,
                    "media_ids": [],
                },
            )
            self.assertEqual(create_response.status_code, 201, create_response.text)
            food = create_response.json()
            self.assertEqual(food["type"], "instant")
            self.assertEqual(food["suitable_meal_types"], ["lunch", "dinner"])
            self.assertEqual(food["purchase_source"], "楼下便利店")
            self.assertEqual(food["price"], 18.9)
            self.assertIsNone(food["stock_quantity"])
            self.assertEqual(food["default_unit"], "盒")
            self.assertEqual(food["default_storage"], "冷冻")
            self.assertEqual(food["storage_location"], "冷冻")

            invalid_restock_response = self.client.post(
                f"/api/foods/{food['id']}/stock/restock",
                json={
                    "quantity": 2.25,
                    "unit": "盒",
                    "expected_row_version": food["row_version"],
                },
            )
            self.assertEqual(invalid_restock_response.status_code, 400)
            self.assertEqual(invalid_restock_response.json()["detail"], "库存数量最多保留 1 位小数")

            update_response = self.client.patch(
                f"/api/foods/{food['id']}",
                json={
                    **food,
                    "expected_row_version": food["row_version"],
                    "name": "冷冻牛肉饭 Pro",
                    "rating": 5,
                    "repurchase": False,
                    "default_storage": "冷藏",
                    "media_ids": [],
                },
            )
            self.assertEqual(update_response.status_code, 200, update_response.text)
            self.assertEqual(update_response.json()["name"], "冷冻牛肉饭 Pro")
            self.assertEqual(update_response.json()["rating"], 5)
            self.assertFalse(update_response.json()["repurchase"])
            self.assertEqual(update_response.json()["default_storage"], "冷藏")
            self.assertEqual(update_response.json()["storage_location"], "冷藏")
            updated_food = update_response.json()

            create_self_made = self.client.post(
                "/api/foods",
                json={
                    **food,
                    "id": "ignored",
                    "name": "手动家常菜",
                    "type": "selfMade",
                    "recipe_id": None,
                    "media_ids": [],
                },
            )
            self.assertEqual(create_self_made.status_code, 400, create_self_made.text)
            self.assertEqual(create_self_made.json()["detail"], "家常菜由菜谱自动同步")

            update_to_self_made = self.client.patch(
                f"/api/foods/{food['id']}",
                json={
                    **updated_food,
                    "expected_row_version": updated_food["row_version"],
                    "type": "selfMade",
                    "recipe_id": "recipe-any",
                    "media_ids": [],
                },
            )
            self.assertEqual(update_to_self_made.status_code, 400, update_to_self_made.text)

            update_recipe_link = self.client.patch(
                f"/api/foods/{food['id']}",
                json={
                    **updated_food,
                    "expected_row_version": updated_food["row_version"],
                    "recipe_id": "recipe-any",
                    "media_ids": [],
                },
            )
            self.assertEqual(update_recipe_link.status_code, 400, update_recipe_link.text)

            first_add = self.client.post(
                "/api/meal-logs/record",
                json={
                    "client_request_id": "workspace-record-1",
                    "date": "2026-05-14",
                    "meal_type": "dinner",
                    "target": {"kind": "new"},
                    "new_foods": [],
                    "entries": [{"food_id": food["id"], "servings": 1}],
                },
            )
            self.assertEqual(first_add.status_code, 200, first_add.text)
            first_meal = first_add.json()["meal_log"]
            self.assertEqual(len(first_meal["food_entries"]), 1)

            # Append a different food into the same meal (record rejects duplicate food_id).
            other_food = self.client.post(
                "/api/foods",
                json={
                    "name": "加班小菜",
                    "type": "instant",
                    "category": "速食",
                    "flavor_tags": [],
                    "suitable_meal_types": ["dinner"],
                    "source_name": "",
                    "purchase_source": "",
                    "scene": "",
                    "notes": "",
                    "routine_note": "",
                    "stock_quantity": None,
                    "stock_unit": "",
                    "favorite": False,
                    "media_ids": [],
                },
            )
            self.assertEqual(other_food.status_code, 201, other_food.text)
            second_add = self.client.post(
                "/api/meal-logs/record",
                json={
                    "client_request_id": "workspace-record-2",
                    "date": "2026-05-14",
                    "meal_type": "dinner",
                    "target": {
                        "kind": "existing",
                        "meal_log_id": first_meal["id"],
                        "expected_row_version": first_meal["row_version"],
                    },
                    "new_foods": [],
                    "entries": [{"food_id": other_food.json()["id"], "servings": 0.5}],
                },
            )
            self.assertEqual(second_add.status_code, 200, second_add.text)
            second_meal = second_add.json()["meal_log"]
            self.assertEqual(second_meal["id"], first_meal["id"])
            self.assertEqual(len(second_meal["food_entries"]), 2)

        def test_get_food_plan_item_by_id_keeps_creator_reference(self) -> None:
            food = self._create_food_for_plan(name="本人计划食物")
            plan = self._create_plan_item(food_id=food["id"])

            response = self.client.get(f"/api/food-plan/{plan['id']}")
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertEqual(payload["id"], plan["id"])
            self.assertEqual(payload["food_id"], food["id"])
            self.assertEqual(payload["user_id"], self.user.id)
            self.assertTrue(payload["updated_at"])

        def test_get_food_plan_item_is_shared_with_family_member(self) -> None:
            food = self._create_food_for_plan(name="家庭共享计划")
            plan = self._create_plan_item(food_id=food["id"])

            other_user, other_membership = self._create_family_member()
            self._authenticate_as(other_user.id, other_membership.id)

            response = self.client.get(f"/api/food-plan/{plan['id']}")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["id"], plan["id"])

        def test_get_food_plan_item_missing_returns_404(self) -> None:
            response = self.client.get("/api/food-plan/food-plan-missing")
            self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(response.json()["detail"], "Food plan item not found")

        def test_food_plan_supports_non_recipe_food_and_quick_add_completion(self) -> None:
            food_response = self.client.post(
                "/api/foods",
                json={
                    "name": "周五常点披萨",
                    "type": "takeout",
                    "category": "外卖",
                    "flavor_tags": ["省心"],
                    "suitable_meal_types": ["dinner"],
                    "source_name": "楼下披萨",
                    "purchase_source": "外卖平台",
                    "scene": "周五晚餐",
                    "notes": "双拼",
                    "routine_note": "忙的时候点",
                    "price": 68,
                    "rating": 4,
                    "repurchase": True,
                    "expiry_date": None,
                    "stock_quantity": None,
                    "stock_unit": "",
                    "favorite": False,
                    "media_ids": [],
                },
            )
            self.assertEqual(food_response.status_code, 201, food_response.text)
            food = food_response.json()

            plan_response = self.client.post(
                "/api/food-plan",
                json={"food_id": food["id"], "plan_date": "2026-05-15", "meal_type": "dinner", "note": "周五省心"},
            )
            self.assertEqual(plan_response.status_code, 201, plan_response.text)
            plan = plan_response.json()
            self.assertEqual(plan["food_id"], food["id"])
            self.assertEqual(plan["food_name"], "周五常点披萨")
            self.assertIsNone(plan["recipe_id"])
            self.assert_highlight_kinds([ActivityHighlightKind.MEAL_PLAN])

            note_only = self.client.patch(
                f"/api/food-plan/{plan['id']}",
                json={"note": "带水果", "expected_row_version": plan["row_version"]},
            )
            self.assertEqual(note_only.status_code, 200, note_only.text)
            self.assert_highlight_kinds([ActivityHighlightKind.MEAL_PLAN])

            update_response = self.client.patch(
                f"/api/food-plan/{plan['id']}",
                json={"meal_type": "lunch", "expected_row_version": note_only.json()["row_version"]},
            )
            self.assertEqual(update_response.status_code, 200, update_response.text)
            self.assertEqual(update_response.json()["meal_type"], "lunch")
            self.assert_highlight_kinds([
                ActivityHighlightKind.MEAL_PLAN,
                ActivityHighlightKind.MEAL_PLAN,
            ])
            plan = update_response.json()

            complete = self.client.post(
                f"/api/food-plan/{plan['id']}/complete",
                json={
                    "expected_food_plan_item_row_version": plan["row_version"],
                },
            )
            self.assertEqual(complete.status_code, 200, complete.text)
            plan_items = self.client.get("/api/food-plan?date_from=2026-05-15&date_to=2026-05-15").json()
            self.assertEqual(plan_items[0]["status"], "cooked")
            self.assertEqual(plan_items[0]["meal_log_id"], complete.json()["id"])
            self.assertIsNotNone(plan_items[0]["completed_at"])
            # completeFoodPlanItem logs both plan-complete and meal highlights.
            self.assert_highlight_kinds([
                ActivityHighlightKind.MEAL_PLAN,
                ActivityHighlightKind.MEAL_PLAN,
                ActivityHighlightKind.MEAL_PLAN,
                ActivityHighlightKind.MEAL,
            ])

            replay = self.client.post(
                f"/api/food-plan/{plan['id']}/complete",
                json={
                    "expected_food_plan_item_row_version": plan_items[0]["row_version"],
                },
            )
            # Idempotent complete returns the same meal without creating another.
            self.assertEqual(replay.status_code, 200, replay.text)
            self.assertEqual(replay.json()["id"], complete.json()["id"])
            self.assert_highlight_kinds([
                ActivityHighlightKind.MEAL_PLAN,
                ActivityHighlightKind.MEAL_PLAN,
                ActivityHighlightKind.MEAL_PLAN,
                ActivityHighlightKind.MEAL,
            ])

        def test_food_plan_delete_and_status_only_highlight_matrix(self) -> None:
            food_response = self.client.post(
                "/api/foods",
                json={
                    "name": "周日早餐粥",
                    "type": "instant",
                    "category": "主食",
                    "flavor_tags": [],
                    "suitable_meal_types": ["breakfast"],
                    "source_name": "家里",
                    "purchase_source": "",
                    "scene": "早餐",
                    "notes": "",
                    "routine_note": "",
                    "stock_quantity": None,
                    "stock_unit": "",
                    "favorite": False,
                    "media_ids": [],
                },
            )
            self.assertEqual(food_response.status_code, 201, food_response.text)
            food = food_response.json()

            plan_response = self.client.post(
                "/api/food-plan",
                json={"food_id": food["id"], "plan_date": "2026-05-17", "meal_type": "breakfast", "note": ""},
            )
            self.assertEqual(plan_response.status_code, 201, plan_response.text)
            plan = plan_response.json()
            self.assert_highlight_kinds([ActivityHighlightKind.MEAL_PLAN])

            status_only = self.client.patch(
                f"/api/food-plan/{plan['id']}",
                json={"status": "skipped", "expected_row_version": plan["row_version"]},
            )
            self.assertEqual(status_only.status_code, 200, status_only.text)
            self.assertEqual(status_only.json()["status"], "skipped")
            self.assert_highlight_kinds([ActivityHighlightKind.MEAL_PLAN])

            delete_response = self.client.delete(
                f"/api/food-plan/{plan['id']}",
                params={"expected_row_version": status_only.json()["row_version"]},
            )
            self.assertEqual(delete_response.status_code, 204, delete_response.text)
            self.assert_highlight_kinds([
                ActivityHighlightKind.MEAL_PLAN,
                ActivityHighlightKind.MEAL_PLAN,
            ])

        def test_meal_log_create_and_update_highlight_matrix(self) -> None:
            food_response = self.client.post(
                "/api/foods",
                json={
                    "name": "快手面",
                    "type": "instant",
                    "category": "速食",
                    "flavor_tags": [],
                    "suitable_meal_types": ["lunch"],
                    "source_name": "便利店",
                    "purchase_source": "便利店",
                    "scene": "午餐",
                    "notes": "",
                    "routine_note": "",
                    "stock_quantity": None,
                    "stock_unit": "",
                    "favorite": False,
                    "media_ids": [],
                },
            )
            self.assertEqual(food_response.status_code, 201, food_response.text)
            food = food_response.json()

            create_response = self.client.post(
                "/api/meal-logs",
                json={
                    "date": "2026-05-16",
                    "meal_type": "dinner",
                    "food_entries": [{"food_id": food["id"], "servings": 1, "note": "家庭聚餐"}],
                    "participant_user_ids": [self.user.id],
                    "notes": "家庭聚餐",
                    "mood": "开心",
                    "media_ids": [],
                },
            )
            self.assertEqual(create_response.status_code, 201, create_response.text)
            meal = create_response.json()
            self.assert_highlight_kinds([ActivityHighlightKind.MEAL])

            update_response = self.client.patch(
                f"/api/meal-logs/{meal['id']}",
                json={
                    "expected_row_version": meal["row_version"],
                    "notes": "补充备注",
                    "mood": "满足",
                },
            )
            self.assertEqual(update_response.status_code, 200, update_response.text)
            self.assert_highlight_kinds([ActivityHighlightKind.MEAL])

            record = self.client.post(
                "/api/meal-logs/record",
                json={
                    "client_request_id": "workspace-highlight-record-1",
                    "date": "2026-05-16",
                    "meal_type": "lunch",
                    "target": {"kind": "new"},
                    "new_foods": [],
                    "entries": [{"food_id": food["id"], "servings": 1}],
                },
            )
            self.assertEqual(record.status_code, 200, record.text)
            self.assert_highlight_kinds([
                ActivityHighlightKind.MEAL,
                ActivityHighlightKind.MEAL,
            ])

        def test_food_plan_create_commit_failure_rolls_back_highlight(self) -> None:
            food_response = self.client.post(
                "/api/foods",
                json={
                    "name": "回滚测试食物",
                    "type": "instant",
                    "category": "测试",
                    "flavor_tags": [],
                    "suitable_meal_types": ["dinner"],
                    "source_name": "",
                    "purchase_source": "",
                    "scene": "",
                    "notes": "",
                    "routine_note": "",
                    "stock_quantity": None,
                    "stock_unit": "",
                    "favorite": False,
                    "media_ids": [],
                },
            )
            self.assertEqual(food_response.status_code, 201, food_response.text)
            food = food_response.json()

            with fail_next_commit("food plan commit failed"):
                with self.assertRaisesRegex(RuntimeError, "food plan commit failed"):
                    self.client.post(
                        "/api/food-plan",
                        json={
                            "food_id": food["id"],
                            "plan_date": "2026-05-18",
                            "meal_type": "dinner",
                            "note": "应回滚",
                        },
                    )

            with self.SessionLocal() as db:
                self.assertIsNone(
                    db.scalar(
                        select(FoodPlanItem).where(
                            FoodPlanItem.family_id == self.family.id,
                            FoodPlanItem.food_id == food["id"],
                        )
                    )
                )
                self.assertEqual(
                    list(
                        db.scalars(
                            select(ActivityLog).where(
                                ActivityLog.family_id == self.family.id,
                                ActivityLog.highlight_kind.is_not(None),
                            )
                        )
                    ),
                    [],
                )

        def test_meal_logs_can_load_current_ready_made_food_types(self) -> None:
            with self.SessionLocal() as db:
                food = Food(
                    id="food-ready-made",
                    family_id=self.family.id,
                    name="即食鸡胸",
                    type="readyMade",
                    category="成品",
                    flavor_tags=[],
                    suitable_meal_types=["lunch"],
                    source_name="便利店",
                    purchase_source="便利店",
                    scene="加班",
                    notes="",
                    routine_note="",
                    favorite=False,
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                meal_log = MealLog(
                    id="meal-ready-made",
                    family_id=self.family.id,
                    date=date(2026, 5, 14),
                    meal_type=MealType.LUNCH,
                    participant_user_ids=[],
                    notes="",
                    mood="",
                    created_by=self.user.id,
                    updated_by=self.user.id,
                )
                db.add_all([food, meal_log])
                db.flush()
                db.add(
                    MealLogFood(
                        id="meal-food-ready-made",
                        meal_log_id=meal_log.id,
                        food_id=food.id,
                        servings=1,
                        note="",
                    )
                )
                db.commit()

            response = self.client.get("/api/meal-logs")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()[0]["food_entries"][0]["food_name"], "即食鸡胸")
