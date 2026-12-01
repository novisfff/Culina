from __future__ import annotations

from datetime import date
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.ai.errors import AIConflictError
from app.ai.tools.draft_validation import normalize_meal_plan_draft
from app.core.enums import ActivityHighlightKind, MealType
from app.models.domain import ActivityLog, Food, FoodPlanItem, MealLog, SearchDocument, SearchIndexJob
from app.services import food_plan_writes, food_writes
from app.services.food_plan_locking import FoodPlanConflict
from app.services.ai_operations.draft_specs.common import DRAFT_APPROVAL_BASE_CONFIGS
from app.services.ai_operations.draft_specs.planning import _approval_config_for_meal_plan
from app.services.ai_operations.meal_logs import execute_meal_log_draft
from app.services.ai_operations.meal_plans import execute_meal_plan_draft
from app.services.search.jobs import process_search_index_job
from tests.recipes._support import RecipeApiTestCase


class M103AFoodPlanWritesTestCase(RecipeApiTestCase):
    def _create_instant_food(self, name: str = "番茄意面", category: str = "主食") -> dict:
        response = self.client.post(
            "/api/foods",
            json={
                "name": name,
                "type": "instant",
                "category": category,
                "flavor_tags": [],
                "suitable_meal_types": ["dinner"],
                "source_name": "家里",
                "purchase_source": "",
                "scene": "",
                "notes": "",
                "routine_note": "",
                "price": None,
                "rating": None,
                "repurchase": False,
                "expiry_date": None,
                "stock_quantity": None,
                "stock_unit": "份",
                "favorite": False,
                "media_ids": [],
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def _create_plan(
        self,
        food_id: str,
        *,
        plan_date: str = "2026-07-01",
        meal_type: str = "dinner",
        note: str = "默认备注",
    ) -> dict:
        response = self.client.post(
            "/api/food-plan",
            json={
                "food_id": food_id,
                "plan_date": plan_date,
                "meal_type": meal_type,
                "note": note,
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def _process_pending_jobs(self, *, entity_type: str, entity_id: str) -> int:
        with self.SessionLocal() as db:
            job_ids = list(
                db.scalars(
                    select(SearchIndexJob.id)
                    .where(
                        SearchIndexJob.family_id == self.family.id,
                        SearchIndexJob.entity_type == entity_type,
                        SearchIndexJob.entity_id == entity_id,
                        SearchIndexJob.status.in_(("queued", "pending")),
                    )
                    .order_by(SearchIndexJob.created_at.asc(), SearchIndexJob.id.asc())
                )
            )
        for job_id in job_ids:
            process_search_index_job(job_id, session_factory=self.SessionLocal)
        return len(job_ids)

    def test_open_001_rest_prevents_duplicate_planned_items_and_allows_after_skip_or_cook(self) -> None:
        food = self._create_instant_food("红烧牛肉面")
        first = self._create_plan(food["id"], plan_date="2026-07-02", meal_type="dinner", note="第一次")
        self.assertEqual(first["row_version"], 1)

        # Duplicate planned item in the same slot is rejected with structured 409.
        dup = self.client.post(
            "/api/food-plan",
            json={"food_id": food["id"], "plan_date": "2026-07-02", "meal_type": "dinner", "note": "重复"},
        )
        self.assertEqual(dup.status_code, 409, dup.text)
        self.assertEqual(dup.json()["detail"]["code"], "food_plan_duplicate_planned")
        self.assertEqual(dup.json()["detail"]["existing_plan_item_id"], first["id"])

        # Updating note in place does NOT self-conflict.
        note_update = self.client.patch(
            f"/api/food-plan/{first['id']}",
            json={"note": "加个荷包蛋", "expected_row_version": first["row_version"]},
        )
        self.assertEqual(note_update.status_code, 200, note_update.text)
        self.assertEqual(note_update.json()["row_version"], 2)

        # Moving another planned item of the same food into the occupied slot is rejected.
        second_day = self._create_plan(food["id"], plan_date="2026-07-03", meal_type="dinner", note="次日")
        move_conflict = self.client.patch(
            f"/api/food-plan/{second_day['id']}",
            json={"plan_date": "2026-07-02", "meal_type": "dinner", "expected_row_version": second_day["row_version"]},
        )
        self.assertEqual(move_conflict.status_code, 409, move_conflict.text)
        self.assertEqual(move_conflict.json()["detail"]["code"], "food_plan_duplicate_planned")

        # Once the first item is skipped, a new planned item can occupy that slot.
        skipped = self.client.patch(
            f"/api/food-plan/{first['id']}",
            json={"status": "skipped", "expected_row_version": note_update.json()["row_version"]},
        )
        self.assertEqual(skipped.status_code, 200, skipped.text)
        replacement = self._create_plan(food["id"], plan_date="2026-07-02", meal_type="dinner", note="重新安排")
        self.assertNotEqual(replacement["id"], first["id"])

        # Restoring the skipped item back to planned now conflicts with replacement.
        restore_conflict = self.client.patch(
            f"/api/food-plan/{first['id']}",
            json={"status": "planned", "expected_row_version": skipped.json()["row_version"]},
        )
        self.assertEqual(restore_conflict.status_code, 409, restore_conflict.text)
        self.assertEqual(restore_conflict.json()["detail"]["code"], "food_plan_duplicate_planned")

    def test_open_001_ai_rejects_duplicate_and_allows_skip_then_create_in_one_batch(self) -> None:
        food = self._create_instant_food("照烧鸡排饭")
        first = self._create_plan(food["id"], plan_date="2026-07-04", meal_type="lunch")

        with self.SessionLocal() as db:
            # Direct duplicate create via AI meal_plan.v1 raises AIConflictError.
            with self.assertRaises(AIConflictError):
                execute_meal_plan_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "meal_plan",
                        "schemaVersion": "meal_plan.v1",
                        "items": [
                            {
                                "date": "2026-07-04",
                                "mealType": "lunch",
                                "title": food["name"],
                                "foodId": food["id"],
                                "recipeId": None,
                                "reason": "重复",
                                "usedInventory": [],
                                "missingIngredients": [],
                                "missingIngredientItems": [],
                                "source": {},
                            }
                        ],
                        "source": {},
                    },
                    assert_updated_at_matches=lambda *_: None,
                )
            db.rollback()

            # Skipping the existing item and creating a fresh planned item in one operation batch succeeds.
            batch_result, entity_ids = execute_meal_plan_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [
                        {
                            "operationId": "op-skip",
                            "action": "set_status",
                            "targetId": first["id"],
                            "baseUpdatedAt": first["updated_at"],
                            "payload": {"status": "skipped", "reason": "重排"},
                        },
                        {
                            "operationId": "op-create",
                            "action": "create",
                            "payload": {
                                "date": "2026-07-04",
                                "mealType": "lunch",
                                "title": food["name"],
                                "foodId": food["id"],
                                "recipeId": None,
                                "reason": "新安排",
                            },
                        },
                    ],
                },
                assert_updated_at_matches=lambda *_: None,
            )
            db.commit()
            self.assertEqual(len(batch_result["operations"]), 2)
            self.assertEqual(len(entity_ids), 2)
            self.assertEqual(db.get(FoodPlanItem, first["id"]).status, "skipped")

    def test_linked_meal_log_plan_blocks_status_revert_slot_change_and_delete_across_rest_and_ai(self) -> None:
        food_a = self._create_instant_food("三明治")
        food_b = self._create_instant_food("燕麦粥")
        plan = self._create_plan(food_a["id"], plan_date="2026-07-05", meal_type="breakfast")

        completed = self.client.post(
            f"/api/food-plan/{plan['id']}/complete",
            json={"expected_food_plan_item_row_version": plan["row_version"]},
        )
        self.assertEqual(completed.status_code, 200, completed.text)
        meal_log_id = completed.json()["id"]
        linked_plan = self.client.get(f"/api/food-plan/{plan['id']}").json()
        self.assertEqual(linked_plan["meal_log_id"], meal_log_id)

        # REST PATCH status back to planned/skipped is blocked.
        for next_status in ("planned", "skipped"):
            res = self.client.patch(
                f"/api/food-plan/{plan['id']}",
                json={"status": next_status, "expected_row_version": linked_plan["row_version"]},
            )
            self.assertEqual(res.status_code, 409, res.text)
            self.assertEqual(res.json()["detail"]["code"], "food_plan_item_linked_to_meal_log")
            self.assertEqual(res.json()["detail"]["meal_log_id"], meal_log_id)

        # REST PATCH changing food/date/meal_type is blocked.
        for patch_body in (
            {"food_id": food_b["id"], "expected_row_version": linked_plan["row_version"]},
            {"plan_date": "2026-07-06", "expected_row_version": linked_plan["row_version"]},
            {"meal_type": "lunch", "expected_row_version": linked_plan["row_version"]},
        ):
            res = self.client.patch(f"/api/food-plan/{plan['id']}", json=patch_body)
            self.assertEqual(res.status_code, 409, res.text)
            self.assertEqual(res.json()["detail"]["code"], "food_plan_item_linked_to_meal_log")

        # REST PATCH note-only is allowed and preserves meal_log_id & cooked status.
        note_ok = self.client.patch(
            f"/api/food-plan/{plan['id']}",
            json={"note": "吃得很香", "expected_row_version": linked_plan["row_version"]},
        )
        self.assertEqual(note_ok.status_code, 200, note_ok.text)
        self.assertEqual(note_ok.json()["status"], "cooked")
        self.assertEqual(note_ok.json()["meal_log_id"], meal_log_id)

        # REST DELETE is blocked.
        delete_res = self.client.delete(
            f"/api/food-plan/{plan['id']}",
            params={"expected_row_version": note_ok.json()["row_version"]},
        )
        self.assertEqual(delete_res.status_code, 409, delete_res.text)
        self.assertEqual(delete_res.json()["detail"]["code"], "food_plan_item_linked_to_meal_log")

        # AI draft validation and execution both block delete / set_status / slot update on linked plan.
        refreshed = self.client.get(f"/api/food-plan/{plan['id']}").json()
        with self.SessionLocal() as db:
            for operation in (
                {
                    "action": "delete",
                    "targetId": plan["id"],
                    "baseUpdatedAt": refreshed["updated_at"],
                    "payload": {"reason": "清理"},
                },
                {
                    "action": "set_status",
                    "targetId": plan["id"],
                    "baseUpdatedAt": refreshed["updated_at"],
                    "payload": {"status": "planned", "reason": "改回"},
                },
                {
                    "action": "update",
                    "targetId": plan["id"],
                    "baseUpdatedAt": refreshed["updated_at"],
                    "payload": {
                        "date": "2026-07-06",
                        "mealType": "breakfast",
                        "foodId": food_a["id"],
                        "reason": "改期",
                    },
                },
            ):
                draft_payload = {
                    "draftType": "meal_plan",
                    "schemaVersion": "meal_plan_operation.v1",
                    "operations": [operation],
                }
                with self.assertRaisesRegex(ValueError, "餐食记录"):
                    normalize_meal_plan_draft(
                        db, family_id=self.family.id, user_id=self.user.id, payload=draft_payload
                    )
                with self.assertRaises(AIConflictError):
                    execute_meal_plan_draft(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload=draft_payload,
                        assert_updated_at_matches=lambda *_: None,
                    )
                db.rollback()

        # Legacy unlinked cooked plan (meal_log_id is None) can still be restored or deleted.
        legacy = self._create_plan(food_b["id"], plan_date="2026-07-05", meal_type="lunch")
        with self.SessionLocal() as db:
            row = db.get(FoodPlanItem, legacy["id"])
            row.status = "cooked"
            db.commit()
        legacy_current = self.client.get(f"/api/food-plan/{legacy['id']}").json()
        restored = self.client.patch(
            f"/api/food-plan/{legacy['id']}",
            json={"status": "planned", "expected_row_version": legacy_current["row_version"]},
        )
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(restored.json()["status"], "planned")
        self.assertEqual(
            self.client.delete(
                f"/api/food-plan/{legacy['id']}",
                params={"expected_row_version": restored.json()["row_version"]},
            ).status_code,
            204,
        )

    def test_required_expected_row_version_occ_on_patch_and_delete(self) -> None:
        food = self._create_instant_food("麻酱凉面")
        plan = self._create_plan(food["id"], plan_date="2026-07-06", meal_type="lunch")
        self.assertEqual(plan["row_version"], 1)

        # Omitting expected_row_version on PATCH or DELETE is rejected with 422.
        missing_patch = self.client.patch(
            f"/api/food-plan/{plan['id']}",
            json={"note": "漏传版本"},
        )
        self.assertEqual(missing_patch.status_code, 422, missing_patch.text)
        missing_delete = self.client.delete(f"/api/food-plan/{plan['id']}")
        self.assertEqual(missing_delete.status_code, 422, missing_delete.text)

        # Matching expected_row_version succeeds and increments row_version.
        updated = self.client.patch(
            f"/api/food-plan/{plan['id']}",
            json={"note": "多加麻酱", "expected_row_version": 1},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["row_version"], 2)

        # Stale expected_row_version on PATCH returns structured 409.
        stale_patch = self.client.patch(
            f"/api/food-plan/{plan['id']}",
            json={"note": "旧版本覆盖", "expected_row_version": 1},
        )
        self.assertEqual(stale_patch.status_code, 409, stale_patch.text)
        self.assertEqual(stale_patch.json()["detail"]["code"], "food_plan_item_stale")
        self.assertEqual(stale_patch.json()["detail"]["expected_row_version"], 1)
        self.assertEqual(stale_patch.json()["detail"]["current_row_version"], 2)

        # Stale expected_row_version on DELETE returns structured 409.
        stale_delete = self.client.delete(f"/api/food-plan/{plan['id']}?expected_row_version=1")
        self.assertEqual(stale_delete.status_code, 409, stale_delete.text)
        self.assertEqual(stale_delete.json()["detail"]["code"], "food_plan_item_stale")

        # Matching expected_row_version on DELETE succeeds.
        ok_delete = self.client.delete(f"/api/food-plan/{plan['id']}?expected_row_version=2")
        self.assertEqual(ok_delete.status_code, 204, ok_delete.text)

    def test_all_six_search_index_hooks_and_approval_copy(self) -> None:
        # 1) food_plan_completion enqueues meal_plan search index refresh.
        food_1 = self._create_instant_food("冬阴功汤面")
        plan_1 = self._create_plan(food_1["id"], plan_date="2026-07-10", meal_type="dinner")
        self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_1["id"])
        complete_res = self.client.post(
            f"/api/food-plan/{plan_1['id']}/complete",
            json={"expected_food_plan_item_row_version": plan_1["row_version"]},
        )
        self.assertEqual(complete_res.status_code, 200, complete_res.text)
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_1["id"]), 1)
        with self.SessionLocal() as db:
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == plan_1["id"],
                )
            )
            self.assertIsNotNone(doc)
            self.assertEqual(doc.metadata_json["status"], "cooked")
            self.assertEqual(doc.metadata_json["meal_log_id"], complete_res.json()["id"])

        # 2) meal_recording + meal_log_record_history revert both enqueue meal_plan search index refresh.
        food_2 = self._create_instant_food("照烧鸡肉饭")
        plan_2 = self._create_plan(food_2["id"], plan_date="2026-07-11", meal_type="lunch")
        self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_2["id"])
        record_res = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "m1-03a-record-plan-index",
                "date": "2026-07-11",
                "meal_type": "lunch",
                "target": {"kind": "new"},
                "entries": [{"food_id": food_2["id"], "servings": 1}],
                "plan_item_completions": [
                    {
                        "food_plan_item_id": plan_2["id"],
                        "expected_food_plan_item_row_version": plan_2["row_version"],
                    }
                ],
            },
        )
        self.assertEqual(record_res.status_code, 200, record_res.text)
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_2["id"]), 1)
        with self.SessionLocal() as db:
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == plan_2["id"],
                )
            )
            self.assertEqual(doc.metadata_json["status"], "cooked")

        operation_id = record_res.json()["operation"]["id"]
        revert_res = self.client.post(f"/api/meal-logs/record-operations/{operation_id}/revert")
        self.assertEqual(revert_res.status_code, 200, revert_res.text)
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_2["id"]), 1)
        with self.SessionLocal() as db:
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == plan_2["id"],
                )
            )
            self.assertEqual(doc.metadata_json["status"], "planned")
            self.assertIsNone(doc.metadata_json["meal_log_id"])

        # 3) ai_operations/meal_logs completing a plan logs FoodPlanItem activity + enqueues search index.
        food_3 = self._create_instant_food("韩式拌饭")
        plan_3 = self._create_plan(food_3["id"], plan_date="2026-07-12", meal_type="dinner")
        self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_3["id"])
        with self.SessionLocal() as db:
            execute_meal_log_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log.v1",
                    "date": "2026-07-12",
                    "mealType": "dinner",
                    "participantUserIds": [self.user.id],
                    "notes": "AI 记餐完成计划",
                    "mood": "",
                    "mediaIds": [],
                    "planItemId": plan_3["id"],
                    "planItemBaseUpdatedAt": plan_3["updated_at"],
                    "foods": [{"foodId": food_3["id"], "name": food_3["name"], "servings": 1, "note": ""}],
                },
                assert_updated_at_matches=lambda *_: None,
            )
            db.commit()
            plan_logs = list(
                db.scalars(
                    select(ActivityLog).where(
                        ActivityLog.family_id == self.family.id,
                        ActivityLog.entity_type == "FoodPlanItem",
                        ActivityLog.entity_id == plan_3["id"],
                    )
                )
            )
            self.assertTrue(any("AI 完成菜单计划" in log.summary for log in plan_logs))
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_3["id"]), 1)
        with self.SessionLocal() as db:
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == plan_3["id"],
                )
            )
            self.assertEqual(doc.metadata_json["status"], "cooked")

        # 4) recipe_cook_completion: auto-created food + completed plan both enqueue search index jobs.
        recipe = self.create_recipe(title="清炒西兰花", auto_create_food=False)
        cook_no_food = self.client.post(
            f"/api/recipes/{recipe['id']}/cook",
            json={
                "completion_request_id": "m1-03a-cook-creates-food",
                "date": "2026-07-13",
                "meal_type": "dinner",
                "servings": 2,
                "participant_user_ids": [self.user.id],
                "allow_partial_inventory_deduction": True,
            },
        )
        self.assertEqual(cook_no_food.status_code, 200, cook_no_food.text)
        with self.SessionLocal() as db:
            auto_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe["id"]))
            self.assertIsNotNone(auto_food)
            auto_food_id = auto_food.id
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="food", entity_id=auto_food_id), 1)

        plan_4 = self._create_plan(auto_food_id, plan_date="2026-07-14", meal_type="dinner")
        self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_4["id"])
        cook_with_plan = self.client.post(
            f"/api/recipes/{recipe['id']}/cook",
            json={
                "completion_request_id": "m1-03a-cook-completes-plan",
                "date": "2026-07-14",
                "meal_type": "dinner",
                "servings": 2,
                "participant_user_ids": [self.user.id],
                "allow_partial_inventory_deduction": True,
                "food_plan_item_id": plan_4["id"],
                "expected_food_plan_item_row_version": plan_4["row_version"],
            },
        )
        self.assertEqual(cook_with_plan.status_code, 200, cook_with_plan.text)
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_4["id"]), 1)
        with self.SessionLocal() as db:
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == plan_4["id"],
                )
            )
            self.assertEqual(doc.metadata_json["status"], "cooked")
            # Cook completion logs FoodPlanItem activity without emitting an extra MEAL_PLAN highlight.
            meal_plan_highlights = list(
                db.scalars(
                    select(ActivityLog).where(
                        ActivityLog.family_id == self.family.id,
                        ActivityLog.entity_id == plan_4["id"],
                        ActivityLog.highlight_kind == ActivityHighlightKind.MEAL_PLAN,
                    )
                )
            )
            self.assertEqual(len(meal_plan_highlights), 1)  # only the initial create highlight

        # 5) Food rename and Recipe rename cascade meal_plan search index refresh.
        food_rename = self.client.patch(
            f"/api/foods/{food_2['id']}",
            json={
                "name": "照烧嫩鸡饭",
                "type": "instant",
                "category": "主食",
                "flavor_tags": [],
                "suitable_meal_types": ["dinner"],
                "source_name": "家里",
                "purchase_source": "",
                "scene": "",
                "notes": "",
                "routine_note": "",
                "price": None,
                "rating": None,
                "repurchase": False,
                "expiry_date": None,
                "stock_quantity": None,
                "stock_unit": "份",
                "favorite": False,
                "media_ids": [],
                "expected_row_version": food_2["row_version"],
            },
        )
        self.assertEqual(food_rename.status_code, 200, food_rename.text)
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_2["id"]), 1)
        with self.SessionLocal() as db:
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == plan_2["id"],
                )
            )
            self.assertEqual(doc.metadata_json["food_name"], "照烧嫩鸡饭")

        recipe_rename = self.client.patch(
            f"/api/recipes/{recipe['id']}",
            json={
                "title": "蒜蓉西兰花",
                "servings": 2,
                "prep_minutes": 10,
                "difficulty": "easy",
                "ingredient_items": recipe["ingredient_items"],
                "steps": [{"text": "焯水蒜炒"}],
                "tips": "",
                "scene_tags": [],
                "media_ids": [],
                "expected_row_version": recipe["row_version"],
            },
        )
        self.assertEqual(recipe_rename.status_code, 200, recipe_rename.text)
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="meal_plan", entity_id=plan_4["id"]), 1)
        with self.SessionLocal() as db:
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == plan_4["id"],
                )
            )
            self.assertEqual(doc.metadata_json["food_name"], "蒜蓉西兰花")
            self.assertEqual(doc.metadata_json["recipe_title"], "蒜蓉西兰花")

        # 6) Outdated meal_plan approval instruction copy is cleaned up.
        self.assertNotIn("未关联食物的条目会先创建", DRAFT_APPROVAL_BASE_CONFIGS["meal_plan"]["instruction"])
        op_cfg = _approval_config_for_meal_plan({"operations": [{"action": "create"}]})
        self.assertNotIn("未关联食物的条目会先创建", op_cfg["instruction"])

    def test_revert_meal_record_blocked_when_slot_reoccupied_by_new_planned_item(self) -> None:
        food = self._create_instant_food("鲜虾云吞面")
        plan_a = self._create_plan(food["id"], plan_date="2026-07-20", meal_type="dinner", note="原计划")

        record_res = self.client.post(
            "/api/meal-logs/record",
            json={
                "client_request_id": "m1-03a-revert-slot-occupied",
                "date": "2026-07-20",
                "meal_type": "dinner",
                "target": {"kind": "new"},
                "entries": [{"food_id": food["id"], "servings": 1}],
                "plan_item_completions": [
                    {
                        "food_plan_item_id": plan_a["id"],
                        "expected_food_plan_item_row_version": plan_a["row_version"],
                    }
                ],
            },
        )
        self.assertEqual(record_res.status_code, 200, record_res.text)
        meal_log_id = record_res.json()["meal_log"]["id"]
        operation_id = record_res.json()["operation"]["id"]

        # Because plan_a is now cooked, creating plan_b in the same slot succeeds.
        plan_b = self._create_plan(food["id"], plan_date="2026-07-20", meal_type="dinner", note="新计划")

        # Reverting the meal record must fail with 409 instead of restoring a second planned item.
        revert_res = self.client.post(f"/api/meal-logs/record-operations/{operation_id}/revert")
        self.assertEqual(revert_res.status_code, 409, revert_res.text)
        self.assertEqual(revert_res.json()["detail"]["code"], "meal_record_plan_changed")

        with self.SessionLocal() as db:
            row_a = db.get(FoodPlanItem, plan_a["id"])
            row_b = db.get(FoodPlanItem, plan_b["id"])
            meal = db.get(MealLog, meal_log_id)
            self.assertIsNotNone(meal)
            self.assertEqual(row_a.status, "cooked")
            self.assertEqual(row_a.meal_log_id, meal_log_id)
            self.assertEqual(row_b.status, "planned")

    def test_legacy_duplicate_planned_items_allow_note_only_patch_and_block_slot_change(self) -> None:
        food = self._create_instant_food("番茄牛腩")
        with self.SessionLocal() as db:
            p1 = FoodPlanItem(
                id="legacy-dup-p1",
                family_id=self.family.id,
                user_id=self.user.id,
                food_id=food["id"],
                plan_date=date(2026, 7, 21),
                meal_type=MealType.DINNER,
                note="历史1",
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            p2 = FoodPlanItem(
                id="legacy-dup-p2",
                family_id=self.family.id,
                user_id=self.user.id,
                food_id=food["id"],
                plan_date=date(2026, 7, 21),
                meal_type=MealType.DINNER,
                note="历史2",
                status="planned",
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all([p1, p2])
            db.commit()

        # Pure note edit on a legacy duplicate planned row succeeds.
        note_res = self.client.patch(
            "/api/food-plan/legacy-dup-p1",
            json={"note": "少油少盐", "expected_row_version": 1},
        )
        self.assertEqual(note_res.status_code, 200, note_res.text)
        self.assertEqual(note_res.json()["note"], "少油少盐")
        self.assertEqual(note_res.json()["row_version"], 2)

        # Marking p1 skipped and trying to restore it back to planned is still blocked by p2.
        skip_res = self.client.patch(
            "/api/food-plan/legacy-dup-p1",
            json={"status": "skipped", "expected_row_version": 2},
        )
        self.assertEqual(skip_res.status_code, 200, skip_res.text)
        restore_res = self.client.patch(
            "/api/food-plan/legacy-dup-p1",
            json={"status": "planned", "expected_row_version": skip_res.json()["row_version"]},
        )
        self.assertEqual(restore_res.status_code, 409, restore_res.text)
        self.assertEqual(restore_res.json()["detail"]["code"], "food_plan_duplicate_planned")

    def test_flush_stale_data_error_maps_to_409_on_patch_and_delete(self) -> None:
        food = self._create_instant_food("咖喱鸡饭")
        plan = self._create_plan(food["id"], plan_date="2026-07-22", meal_type="lunch")

        original_flush = Session.flush

        def fail_food_plan_flush(session_self: Session, *args, **kwargs):
            if any(
                isinstance(obj, FoodPlanItem)
                for obj in (*session_self.dirty, *session_self.deleted)
            ):
                raise StaleDataError("simulated concurrent version mismatch")
            return original_flush(session_self, *args, **kwargs)

        with patch.object(Session, "flush", autospec=True, side_effect=fail_food_plan_flush):
            patch_res = self.client.patch(
                f"/api/food-plan/{plan['id']}",
                json={"note": "触发 flush 冲突", "expected_row_version": plan["row_version"]},
            )
            self.assertEqual(patch_res.status_code, 409, patch_res.text)
            self.assertEqual(patch_res.json()["detail"]["code"], "food_plan_item_stale")

            delete_res = self.client.delete(
                f"/api/food-plan/{plan['id']}?expected_row_version={plan['row_version']}"
            )
            self.assertEqual(delete_res.status_code, 409, delete_res.text)
            self.assertEqual(delete_res.json()["detail"]["code"], "food_plan_item_stale")

        # Verify plan row remained intact after both rolled-back 409 conflicts.
        current = self.client.get(f"/api/food-plan/{plan['id']}")
        self.assertEqual(current.status_code, 200, current.text)
        self.assertEqual(current.json()["note"], "默认备注")

    def test_single_connection_mysql_rest_create_and_update_succeed_and_block_duplicates(self) -> None:
        food = self._create_instant_food("葱油拌面")
        with (
            patch.object(food_plan_writes, "_is_mysql_session", return_value=True),
            patch.object(food_plan_writes, "_probe_committed_mysql_row", return_value=(False, None)),
        ):
            # Empty slots must succeed when REST ended auth read tx before locking parent Food.
            plan_1_res = self.client.post(
                "/api/food-plan",
                json={"food_id": food["id"], "plan_date": "2026-07-23", "meal_type": "dinner", "note": "单连接创建1"},
            )
            self.assertEqual(plan_1_res.status_code, 201, plan_1_res.text)
            plan_1 = plan_1_res.json()

            plan_2_res = self.client.post(
                "/api/food-plan",
                json={"food_id": food["id"], "plan_date": "2026-07-24", "meal_type": "dinner", "note": "单连接创建2"},
            )
            self.assertEqual(plan_2_res.status_code, 201, plan_2_res.text)
            plan_2 = plan_2_res.json()

            # Duplicate slot is still rejected using the post-Food-lock snapshot.
            dup_res = self.client.post(
                "/api/food-plan",
                json={"food_id": food["id"], "plan_date": "2026-07-23", "meal_type": "dinner", "note": "重复"},
            )
            self.assertEqual(dup_res.status_code, 409, dup_res.text)
            self.assertEqual(dup_res.json()["detail"]["code"], "food_plan_duplicate_planned")
            self.assertEqual(dup_res.json()["detail"]["existing_plan_item_id"], plan_1["id"])

            # Moving plan_2 to an empty slot succeeds; moving it onto plan_1's slot returns 409.
            move_ok = self.client.patch(
                f"/api/food-plan/{plan_2['id']}",
                json={"plan_date": "2026-07-25", "expected_row_version": plan_2["row_version"]},
            )
            self.assertEqual(move_ok.status_code, 200, move_ok.text)

            move_dup = self.client.patch(
                f"/api/food-plan/{plan_2['id']}",
                json={"plan_date": "2026-07-23", "expected_row_version": move_ok.json()["row_version"]},
            )
            self.assertEqual(move_dup.status_code, 409, move_dup.text)
            self.assertEqual(move_dup.json()["detail"]["code"], "food_plan_duplicate_planned")

    def test_mysql_probe_unavailable_with_open_tx_fails_closed_with_retryable_409(self) -> None:
        food = self._create_instant_food("阳春面")
        with self.SessionLocal() as db:
            # Simulate an already-open REPEATABLE READ transaction (e.g. AI DraftCommitCoordinator).
            self.assertEqual(db.scalar(select(Food.id).where(Food.id == food["id"])), food["id"])
            self.assertTrue(db.in_transaction())
            with (
                patch.object(food_plan_writes, "_is_mysql_session", return_value=True),
                patch.object(food_plan_writes, "_probe_committed_mysql_row", return_value=(False, None)),
            ):
                with self.assertRaises(FoodPlanConflict) as ctx:
                    food_plan_writes.create_plan_items(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        specs=[
                            food_plan_writes.FoodPlanCreateSpec(
                                food_id=food["id"],
                                plan_date=date(2026, 7, 23),
                                meal_type=MealType.DINNER,
                                note="旧快照池满测试",
                            )
                        ],
                    )
            self.assertEqual(ctx.exception.code, "food_plan_targets_changed")
            db.rollback()
        with self.SessionLocal() as db:
            rows = list(db.scalars(select(FoodPlanItem).where(FoodPlanItem.food_id == food["id"])))
            self.assertEqual(rows, [])

    def test_food_search_job_catches_stale_meal_plan_documents_and_skips_unrelated_updates(self) -> None:
        food = self._create_instant_food("牛奶", category="饮品")
        plan = self._create_plan(food["id"], plan_date="2026-07-26", meal_type="breakfast", note="热一热")
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="food", entity_id=food["id"]), 1)
        self.assertGreaterEqual(self._process_pending_jobs(entity_type="meal_plan", entity_id=plan["id"]), 1)

        with self.SessionLocal() as db:
            before_doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == plan["id"],
                )
            )
            self.assertIsNotNone(before_doc)
            self.assertEqual(before_doc.metadata_json["food_name"], "牛奶")

        # Simulate a stale-snapshot + exhausted-pool rename where write-time cascade missed the plan.
        with patch.object(food_writes, "enqueue_meal_plan_reindex_for_food", return_value=0):
            rename_res = self.client.patch(
                f"/api/foods/{food['id']}",
                json={
                    "name": "无糖豆浆",
                    "type": "instant",
                    "category": "饮品",
                    "flavor_tags": [],
                    "suitable_meal_types": ["breakfast"],
                    "source_name": "家里",
                    "purchase_source": "",
                    "scene": "",
                    "notes": "",
                    "routine_note": "",
                    "price": None,
                    "rating": None,
                    "repurchase": False,
                    "expiry_date": None,
                    "stock_quantity": None,
                    "stock_unit": "份",
                    "favorite": False,
                    "media_ids": [],
                    "expected_row_version": food["row_version"],
                },
            )
        self.assertEqual(rename_res.status_code, 200, rename_res.text)
        renamed_food = rename_res.json()

        # No meal_plan job existed before the food job ran; processing the food job must enqueue one.
        with self.SessionLocal() as db:
            queued_before_food_job = list(
                db.scalars(
                    select(SearchIndexJob.id).where(
                        SearchIndexJob.family_id == self.family.id,
                        SearchIndexJob.entity_type == "meal_plan",
                        SearchIndexJob.entity_id == plan["id"],
                        SearchIndexJob.status.in_(("queued", "pending")),
                    )
                )
            )
            self.assertEqual(queued_before_food_job, [])

        self.assertGreaterEqual(self._process_pending_jobs(entity_type="food", entity_id=food["id"]), 1)
        self.assertEqual(self._process_pending_jobs(entity_type="meal_plan", entity_id=plan["id"]), 1)

        with self.SessionLocal() as db:
            after_doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_type == "meal_plan",
                    SearchDocument.entity_id == plan["id"],
                )
            )
            self.assertIsNotNone(after_doc)
            self.assertEqual(after_doc.title_text, "无糖豆浆")
            self.assertEqual(after_doc.metadata_json["food_name"], "无糖豆浆")
            plan_row = db.get(FoodPlanItem, plan["id"])
            self.assertIsNotNone(plan_row)
            self.assertEqual(plan_row.row_version, 1)

        # Updating a field that does not affect meal_plan search documents must not enqueue extra meal_plan jobs.
        fav_res = self.client.patch(
            f"/api/foods/{food['id']}/favorite",
            json={"favorite": True, "expected_row_version": renamed_food["row_version"]},
        )
        self.assertEqual(fav_res.status_code, 200, fav_res.text)
        self._process_pending_jobs(entity_type="food", entity_id=food["id"])
        with self.SessionLocal() as db:
            extra_meal_plan_jobs = list(
                db.scalars(
                    select(SearchIndexJob.id).where(
                        SearchIndexJob.family_id == self.family.id,
                        SearchIndexJob.entity_type == "meal_plan",
                        SearchIndexJob.entity_id == plan["id"],
                        SearchIndexJob.status.in_(("queued", "pending")),
                    )
                )
            )
            self.assertEqual(extra_meal_plan_jobs, [])
