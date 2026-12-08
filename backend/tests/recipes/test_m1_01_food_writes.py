from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from ._support import RecipeApiTestCase

from app.services.ai_contracts.draft_validation import normalize_food_profile_draft_for_tools
from app.ai.workspace_service import AIApplicationService
from app.core.enums import ActivityAction, FoodType, MediaSource, UserRole
from app.core.utils import utcnow
from app.models.domain import (
    AIImageGenerationJob,
    AIMessage,
    ActivityLog,
    Food,
    MediaAsset,
    SearchIndexJob,
)
from app.services.ai_operations.foods import execute_food_profile_draft
from app.services.ai_operations.recipes import execute_recipe_draft
from app.services.ai_revert.adapters.food_favorite import FoodFavoriteRevertAdapter
from app.services.ai_revert.types import AIRevertContext
from app.services.food_writes import FoodWriteValidationError, SYNCED_SELF_MADE_MESSAGE


def _noop_updated_at(*, actual, expected: str, label: str) -> None:
    return None


class M101FoodWriteKernelTestCase(RecipeApiTestCase):
    def _create_succeeded_image_job(self, db, *, job_id: str, media_id: str, file_path: str) -> tuple[AIImageGenerationJob, MediaAsset]:
        media = MediaAsset(
            id=media_id,
            family_id=self.family.id,
            name=f"{media_id}.webp",
            url=f"/media/{media_id}.webp",
            file_path=file_path,
            source=MediaSource.AI,
            alt="AI 生成图",
            created_by=self.user.id,
        )
        job = AIImageGenerationJob(
            id=job_id,
            family_id=self.family.id,
            user_id=self.user.id,
            status="succeeded",
            request_payload={"kind": "recipe"},
            generated_media_id=media.id,
            bind_status="pending",
        )
        db.add_all([media, job])
        db.flush()
        return job, media

    def test_ai_food_profile_create_rejects_self_made_and_recipe_id(self) -> None:
        with self.SessionLocal() as db:
            with self.assertRaisesRegex(ValueError, SYNCED_SELF_MADE_MESSAGE):
                normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "create",
                        "payload": {"name": "伪造家常菜", "type": "selfMade", "category": "家常菜"},
                    },
                )
            with self.assertRaisesRegex(ValueError, "普通食物不能关联菜谱"):
                normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "create",
                        "payload": {"name": "挂菜谱速食", "type": "instant", "category": "速食", "recipe_id": "recipe-fake"},
                    },
                )

            with self.assertRaises(FoodWriteValidationError) as self_made_err:
                execute_food_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "create",
                        "payload": {"name": "伪造家常菜", "type": "selfMade", "category": "家常菜"},
                    },
                )
            self.assertEqual(str(self_made_err.exception), SYNCED_SELF_MADE_MESSAGE)

            with self.assertRaises(FoodWriteValidationError) as recipe_err:
                execute_food_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "create",
                        "payload": {"name": "挂菜谱速食", "type": "instant", "category": "速食", "recipe_id": "recipe-fake"},
                    },
                )
            self.assertEqual(str(recipe_err.exception), "普通食物不能关联菜谱")

    def test_ai_food_profile_update_synced_and_orphan_self_made_protects_media_and_type(self) -> None:
        recipe = self.create_recipe(auto_create_food=True)
        recipe_id = recipe["id"]

        with self.SessionLocal() as db:
            linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert linked_food is not None
            linked_cover = MediaAsset(
                id="photo-linked-cover",
                family_id=self.family.id,
                name="linked.webp",
                url="/media/linked.webp",
                file_path="foods/linked.webp",
                source=MediaSource.UPLOAD,
                alt="菜谱同步图",
                entity_type="food",
                entity_id=linked_food.id,
                created_by=self.user.id,
            )
            orphan_food = Food(
                id="food-orphan-self-made",
                family_id=self.family.id,
                name="手写家常豆腐",
                type=FoodType.SELF_MADE.value,
                category="家常菜",
                flavor_tags=["原味"],
                scene_tags=["日常"],
                suitable_meal_types=["dinner"],
                source_name="家庭厨房",
                purchase_source="家庭厨房",
                scene="日常",
                notes="旧备注",
                routine_note="",
                favorite=False,
                recipe_id=None,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            orphan_cover = MediaAsset(
                id="photo-orphan-cover",
                family_id=self.family.id,
                name="orphan.webp",
                url="/media/orphan.webp",
                file_path="foods/orphan.webp",
                source=MediaSource.UPLOAD,
                alt="孤儿图",
                entity_type="food",
                entity_id=orphan_food.id,
                created_by=self.user.id,
            )
            db.add_all([linked_cover, orphan_food, orphan_cover])
            db.commit()

            # Existing selfMade (both linked and orphan) can update profile tags/notes without wiping cover media
            for target_food, cover_id in ((linked_food, linked_cover.id), (orphan_food, orphan_cover.id)):
                normalized = normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "update",
                        "targetId": target_food.id,
                        "expectedRowVersion": target_food.row_version,
                        "payload": {
                            "name": target_food.name,
                            "type": "selfMade",
                            "category": target_food.category,
                            "recipe_id": target_food.recipe_id,
                            "flavor_tags": ["  清淡 ", "清淡", ""],
                            "scene_tags": [" 带饭 "],
                            "scene": "工作日、周末",
                            "suitable_meal_types": ["lunch", "dinner"],
                            "notes": "少油少盐",
                            "routine_note": "常做",
                            "favorite": True,
                            "media_ids": [],
                        },
                    },
                    existing_food=target_food,
                )
                updated = execute_food_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload=normalized,
                )
                db.commit()

                self.assertEqual(updated.flavor_tags, ["清淡"])
                self.assertEqual(updated.scene_tags, ["带饭", "工作日", "周末", "清淡"])
                self.assertEqual(updated.notes, "少油少盐")
                self.assertTrue(updated.favorite)
                cover = db.get(MediaAsset, cover_id)
                assert cover is not None
                self.assertEqual(cover.entity_type, "food")
                self.assertEqual(cover.entity_id, target_food.id)

                # Reject switching type away from selfMade or changing recipe_id
                with self.assertRaises(FoodWriteValidationError):
                    execute_food_profile_draft(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload={
                            "draftType": "food_profile",
                            "schemaVersion": "food_profile_operation.v1",
                            "action": "update",
                            "targetId": target_food.id,
                            "expectedRowVersion": target_food.row_version,
                            "payload": {
                                "name": target_food.name,
                                "type": "instant",
                                "category": "速食",
                                "recipe_id": None,
                            },
                        },
                    )
                with self.assertRaises(FoodWriteValidationError):
                    execute_food_profile_draft(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload={
                            "draftType": "food_profile",
                            "schemaVersion": "food_profile_operation.v1",
                            "action": "update",
                            "targetId": target_food.id,
                            "expectedRowVersion": target_food.row_version,
                            "payload": {
                                "name": target_food.name,
                                "type": "selfMade",
                                "category": "家常菜",
                                "recipe_id": "recipe-other",
                            },
                        },
                    )

    def test_ai_food_profile_update_non_synced_preserves_storage_and_attaches_image_job(self) -> None:
        create_response = self.client.post(
            "/api/foods",
            json={
                "name": "速食水饺",
                "type": "instant",
                "category": "速食",
                "flavor_tags": ["鲜香"],
                "suitable_meal_types": ["dinner"],
                "source_name": "超市",
                "purchase_source": "超市",
                "scene": "加班",
                "notes": "",
                "routine_note": "",
                "default_unit": "袋",
                "default_storage": "冷冻",
                "favorite": False,
                "media_ids": [],
            },
        )
        self.assertEqual(create_response.status_code, 201, create_response.text)
        food_id = create_response.json()["id"]

        with self.SessionLocal() as db:
            food = db.get(Food, food_id)
            assert food is not None
            job, generated_media = self._create_succeeded_image_job(
                db,
                job_id="image-job-food-update",
                media_id="photo-food-ai-update",
                file_path="foods/ai-update.webp",
            )
            db.commit()

            # Non-synced food cannot be flipped to selfMade or bound to recipe_id
            with self.assertRaises(FoodWriteValidationError):
                execute_food_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "update",
                        "targetId": food.id,
                        "expectedRowVersion": food.row_version,
                        "payload": {"name": "伪装家常水饺", "type": "selfMade", "category": "家常菜"},
                    },
                )

            updated = execute_food_profile_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "update",
                    "targetId": food.id,
                    "expectedRowVersion": food.row_version,
                    "payload": {
                        "name": "速食三鲜水饺",
                        "type": "instant",
                        "category": "速食",
                        "flavor_tags": [" 三鲜 ", "三鲜", " "],
                        "scene_tags": [" 夜宵 "],
                        "scene": "加班、省事",
                        "suitable_meal_types": ["dinner", "snack"],
                        "default_unit": "袋",
                        "media_ids": [],
                        "pending_image_job_id": job.id,
                    },
                },
            )
            db.commit()

            self.assertEqual(updated.default_storage, "冷冻")
            self.assertEqual(updated.flavor_tags, ["三鲜"])
            self.assertEqual(updated.scene_tags, ["夜宵", "加班", "省事", "三鲜"])

            bound_media = db.get(MediaAsset, generated_media.id)
            assert bound_media is not None
            self.assertEqual(bound_media.entity_type, "food")
            self.assertEqual(bound_media.entity_id, food.id)

    def test_set_food_favorite_enqueues_search_index_job_for_ai_and_revert(self) -> None:
        create_response = self.client.post(
            "/api/foods",
            json={
                "name": "收藏索引食物",
                "type": "instant",
                "category": "速食",
                "flavor_tags": [],
                "suitable_meal_types": ["dinner"],
                "source_name": "",
                "purchase_source": "",
                "scene": "",
                "notes": "",
                "routine_note": "",
                "default_unit": "份",
                "favorite": False,
                "media_ids": [],
            },
        )
        self.assertEqual(create_response.status_code, 201, create_response.text)
        food_id = create_response.json()["id"]

        with self.SessionLocal() as db:
            food = db.get(Food, food_id)
            assert food is not None
            initial_jobs = list(
                db.scalars(
                    select(SearchIndexJob).where(
                        SearchIndexJob.family_id == self.family.id,
                        SearchIndexJob.entity_type == "food",
                        SearchIndexJob.entity_id == food.id,
                    )
                )
            )
            for job in initial_jobs:
                job.status = "succeeded"
            db.commit()
            count_before = len(initial_jobs)
            revert_capture: dict = {}
            updated = execute_food_profile_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "set_favorite",
                    "targetId": food.id,
                    "expectedRowVersion": food.row_version,
                    "payload": {"favorite": True},
                },
                revert_capture=revert_capture,
            )
            db.commit()

            self.assertTrue(updated.favorite)
            self.assertEqual(revert_capture["food_id"], food.id)
            self.assertFalse(revert_capture["before_favorite"])
            self.assertTrue(revert_capture["after_favorite"])

            jobs_after_ai = list(
                db.scalars(
                    select(SearchIndexJob).where(
                        SearchIndexJob.family_id == self.family.id,
                        SearchIndexJob.entity_type == "food",
                        SearchIndexJob.entity_id == food.id,
                    )
                )
            )
            self.assertEqual(len(jobs_after_ai), count_before + 1)
            for job in jobs_after_ai:
                job.status = "succeeded"
            db.commit()

            adapter = FoodFavoriteRevertAdapter()
            revert_result = adapter.revert(
                AIRevertContext(
                    db=db,
                    operation=SimpleNamespace(revert_context_json=revert_capture),
                    family_id=self.family.id,
                    actor_user_id=self.user.id,
                    actor_role=UserRole.OWNER,
                    now=utcnow(),
                )
            )
            db.commit()

            self.assertEqual(revert_result.result_json, {"restored": True})
            refreshed = db.get(Food, food_id)
            assert refreshed is not None
            self.assertFalse(refreshed.favorite)
            count_after_revert = len(
                list(
                    db.scalars(
                        select(SearchIndexJob).where(
                            SearchIndexJob.family_id == self.family.id,
                            SearchIndexJob.entity_type == "food",
                            SearchIndexJob.entity_id == food.id,
                        )
                    )
                )
            )
            self.assertEqual(count_after_revert, len(jobs_after_ai) + 1)

    def test_recipe_food_sync_preserves_custom_category_source_and_orphan_profile(self) -> None:
        recipe = self.create_recipe(auto_create_food=True)
        recipe_id = recipe["id"]

        with self.SessionLocal() as db:
            linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert linked_food is not None
            self.assertEqual(linked_food.category, "家常菜")
            self.assertEqual(linked_food.source_name, "家庭厨房")
            self.assertEqual(linked_food.scene_tags, ["工作日晚餐"])

            linked_food.category = "快手家常"
            linked_food.source_name = "外婆秘方"
            linked_food.purchase_source = "家庭厨房定制"
            db.commit()

        update_response = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "title": "升级番茄炒蛋",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": recipe["ingredient_items"],
                "steps": [{"text": "炒蛋"}, {"text": "合炒"}],
                "tips": "更新小贴士",
                "scene_tags": ["周日家宴"],
                "media_ids": [],
                "expected_row_version": recipe["row_version"],
            },
        )
        self.assertEqual(update_response.status_code, 200, update_response.text)

        with self.SessionLocal() as db:
            refreshed = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert refreshed is not None
            self.assertEqual(refreshed.name, "升级番茄炒蛋")
            self.assertEqual(refreshed.category, "快手家常")
            self.assertEqual(refreshed.source_name, "外婆秘方")
            self.assertEqual(refreshed.purchase_source, "家庭厨房定制")
            self.assertEqual(refreshed.scene_tags, ["周日家宴"])

            # Seed an orphan selfMade Food and create a matching recipe
            orphan = Food(
                id="food-orphan-steamed-fish",
                family_id=self.family.id,
                name="清蒸鲈鱼",
                type=FoodType.SELF_MADE.value,
                category="海鲜家常",
                flavor_tags=["鲜嫩"],
                scene_tags=["聚餐"],
                suitable_meal_types=["dinner"],
                source_name="爷爷私房",
                purchase_source="自家做",
                scene="家宴",
                notes="不要蒸过头",
                routine_note="周末常做",
                favorite=True,
                recipe_id=None,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(orphan)
            db.commit()

        adopted_recipe = self.create_recipe(title="清蒸鲈鱼", auto_create_food=True)

        with self.SessionLocal() as db:
            adopted = db.get(Food, "food-orphan-steamed-fish")
            assert adopted is not None
            self.assertEqual(adopted.recipe_id, adopted_recipe["id"])
            self.assertEqual(adopted.category, "海鲜家常")
            self.assertEqual(adopted.source_name, "爷爷私房")
            self.assertEqual(adopted.purchase_source, "自家做")
            self.assertEqual(adopted.flavor_tags, ["鲜嫩"])
            self.assertEqual(adopted.notes, "不要蒸过头")
            self.assertEqual(adopted.routine_note, "周末常做")
            self.assertTrue(adopted.favorite)
            self.assertEqual(adopted.scene_tags, ["工作日晚餐", "聚餐"])

            food_logs = list(
                db.scalars(
                    select(ActivityLog)
                    .where(
                        ActivityLog.family_id == self.family.id,
                        ActivityLog.entity_type == "Food",
                        ActivityLog.entity_id == adopted.id,
                    )
                    .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
                )
            )
            self.assertTrue(food_logs)
            self.assertEqual(food_logs[0].action, ActivityAction.UPDATE)
            self.assertIn("关联家常菜", food_logs[0].summary)

    def test_recipe_create_and_update_pending_image_job_syncs_cover_to_linked_food(self) -> None:
        with self.SessionLocal() as db:
            create_job, create_media = self._create_succeeded_image_job(
                db,
                job_id="image-job-recipe-create",
                media_id="photo-recipe-ai-create",
                file_path="recipes/ai-create.webp",
            )
            update_job, update_media = self._create_succeeded_image_job(
                db,
                job_id="image-job-recipe-update",
                media_id="photo-recipe-ai-update",
                file_path="recipes/ai-update.webp",
            )
            ai_create_job, ai_create_media = self._create_succeeded_image_job(
                db,
                job_id="image-job-ai-recipe-create",
                media_id="photo-ai-recipe-create",
                file_path="recipes/ai-draft-create.webp",
            )
            db.commit()

        # 1. REST create_recipe with already-succeeded pending_image_job_id
        create_resp = self.client.post(
            "/api/recipes",
            json={
                "title": "生图测试红烧肉",
                "servings": 2,
                "prep_minutes": 45,
                "difficulty": "medium",
                "ingredient_items": [
                    {"ingredient_id": self.tomato.id, "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""}
                ],
                "steps": [{"text": "炖煮"}],
                "tips": "",
                "scene_tags": ["周末"],
                "media_ids": [],
                "pending_image_job_id": create_job.id,
            },
        )
        self.assertEqual(create_resp.status_code, 201, create_resp.text)
        recipe_id = create_resp.json()["id"]

        from app.repos.media import get_food_media_map

        with self.SessionLocal() as db:
            linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert linked_food is not None
            direct_food_assets = list(
                db.scalars(
                    select(MediaAsset).where(
                        MediaAsset.family_id == self.family.id,
                        MediaAsset.entity_type == "food",
                        MediaAsset.entity_id == linked_food.id,
                    )
                )
            )
            self.assertEqual(direct_food_assets, [])
            resolved_food_assets = get_food_media_map(
                db,
                family_id=self.family.id,
                food_ids=[linked_food.id],
                foods=[linked_food],
            ).get(("food", linked_food.id), [])
            self.assertEqual([asset.file_path for asset in resolved_food_assets], [create_media.file_path])

        foods_after_create = self.client.get("/api/foods").json()
        linked_create_out = next(item for item in foods_after_create if item["recipe_id"] == recipe_id)
        self.assertEqual([img["id"] for img in linked_create_out["images"]], [create_media.id])

        # 2. REST update_recipe with new already-succeeded pending_image_job_id and media_ids=[]
        update_resp = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "title": "生图测试红烧肉新版",
                "servings": 2,
                "prep_minutes": 45,
                "difficulty": "medium",
                "ingredient_items": [
                    {"ingredient_id": self.tomato.id, "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""}
                ],
                "steps": [{"text": "炖煮收汁"}],
                "tips": "",
                "scene_tags": ["周末"],
                "media_ids": [],
                "pending_image_job_id": update_job.id,
                "expected_row_version": create_resp.json()["row_version"],
            },
        )
        self.assertEqual(update_resp.status_code, 200, update_resp.text)

        with self.SessionLocal() as db:
            linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert linked_food is not None
            direct_food_assets = list(
                db.scalars(
                    select(MediaAsset).where(
                        MediaAsset.family_id == self.family.id,
                        MediaAsset.entity_type == "food",
                        MediaAsset.entity_id == linked_food.id,
                    )
                )
            )
            self.assertEqual(direct_food_assets, [])
            resolved_food_assets = get_food_media_map(
                db,
                family_id=self.family.id,
                food_ids=[linked_food.id],
                foods=[linked_food],
            ).get(("food", linked_food.id), [])
            self.assertEqual([asset.file_path for asset in resolved_food_assets], [update_media.file_path])

            # 3. AI execute_recipe_draft create with already-succeeded pending_image_job_id
            ai_recipe = execute_recipe_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "draftType": "recipe",
                    "schemaVersion": "recipe_operation.v1",
                    "action": "create",
                    "payload": {
                        "title": "AI 生图番茄汤",
                        "servings": 2,
                        "prep_minutes": 20,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {"ingredient_id": self.tomato.id, "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""}
                        ],
                        "steps": [{"text": "熬煮番茄汤"}],
                        "tips": "",
                        "scene_tags": ["快手"],
                        "media_ids": [],
                        "pending_image_job_id": ai_create_job.id,
                    },
                },
            )
            db.commit()

            ai_linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == ai_recipe.id))
            assert ai_linked_food is not None
            ai_direct_food_assets = list(
                db.scalars(
                    select(MediaAsset).where(
                        MediaAsset.family_id == self.family.id,
                        MediaAsset.entity_type == "food",
                        MediaAsset.entity_id == ai_linked_food.id,
                    )
                )
            )
            self.assertEqual(ai_direct_food_assets, [])
            ai_resolved_food_assets = get_food_media_map(
                db,
                family_id=self.family.id,
                food_ids=[ai_linked_food.id],
                foods=[ai_linked_food],
            ).get(("food", ai_linked_food.id), [])
            self.assertEqual([asset.file_path for asset in ai_resolved_food_assets], [ai_create_media.file_path])

    def test_food_writes_and_sync_modules_import_without_circular_dependency(self) -> None:
        backend_root = Path(__file__).resolve().parents[2]
        env = {**os.environ, "PYTHONPATH": str(backend_root)}
        for module_name in (
            "app.services.food_writes",
            "app.services.recipe_food_sync",
            "app.services.recipe_cook_completion",
            "app.api.foods",
        ):
            with self.subTest(module=module_name):
                result = subprocess.run(
                    [sys.executable, "-c", f"import {module_name}"],
                    cwd=str(backend_root),
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    f"Standalone import failed for {module_name}:\n{result.stderr}",
                )

    def test_recipe_update_preserves_food_custom_scene_tags_and_avoids_spurious_version_bump(self) -> None:
        recipe = self.create_recipe(auto_create_food=True)
        recipe_id = recipe["id"]
        linked_food = next(item for item in self.client.get("/api/foods").json() if item["recipe_id"] == recipe_id)

        # Simulate FoodEditorForm saving custom scene_tags with flavor_tags=[] and scene="日常".
        edit_food_resp = self.client.patch(
            f"/api/foods/{linked_food['id']}",
            json={
                **linked_food,
                "expected_row_version": linked_food["row_version"],
                "flavor_tags": [],
                "scene": "日常",
                "scene_tags": ["工作日晚餐", "带饭", "孩子爱吃"],
                "notes": "初次备注",
                "media_ids": [],
            },
        )
        self.assertEqual(edit_food_resp.status_code, 200, edit_food_resp.text)
        edited_food = edit_food_resp.json()
        self.assertEqual(edited_food["scene_tags"], ["工作日晚餐", "带饭", "孩子爱吃", "日常"])
        saved_version = edited_food["row_version"]

        # Editing only recipe tips (same title & same scene_tags) must preserve custom tags
        # AND must not spuriously bump linked food's row_version.
        tips_only_resp = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "title": recipe["title"],
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": recipe["ingredient_items"],
                "steps": [{"text": "先炒蛋"}, {"text": "番茄炒出汁后合炒"}],
                "tips": "只改小贴士",
                "scene_tags": ["工作日晚餐"],
                "media_ids": [],
                "expected_row_version": recipe["row_version"],
            },
        )
        self.assertEqual(tips_only_resp.status_code, 200, tips_only_resp.text)

        after_tips = next(item for item in self.client.get("/api/foods").json() if item["recipe_id"] == recipe_id)
        self.assertEqual(after_tips["scene_tags"], ["工作日晚餐", "带饭", "孩子爱吃", "日常"])
        self.assertEqual(after_tips["row_version"], saved_version)

        # Saving food notes using the pre-recipe-edit row_version must still succeed (200, not 409).
        follow_up_food = self.client.patch(
            f"/api/foods/{linked_food['id']}",
            json={
                **edited_food,
                "expected_row_version": saved_version,
                "notes": "继续补充备注",
                "media_ids": [],
            },
        )
        self.assertEqual(follow_up_food.status_code, 200, follow_up_food.text)
        self.assertEqual(follow_up_food.json()["scene_tags"], ["工作日晚餐", "带饭", "孩子爱吃", "日常"])

        # Changing recipe scene_tags replaces only old recipe-contributed tags and preserves food custom tags.
        change_tags_resp = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "title": recipe["title"],
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": recipe["ingredient_items"],
                "steps": [{"text": "先炒蛋"}, {"text": "番茄炒出汁后合炒"}],
                "tips": "换场景标签",
                "scene_tags": ["周末午餐"],
                "media_ids": [],
                "expected_row_version": tips_only_resp.json()["row_version"],
            },
        )
        self.assertEqual(change_tags_resp.status_code, 200, change_tags_resp.text)
        after_tag_change = next(item for item in self.client.get("/api/foods").json() if item["recipe_id"] == recipe_id)
        self.assertEqual(after_tag_change["scene_tags"], ["带饭", "孩子爱吃", "日常", "周末午餐"])

    def test_ai_food_profile_update_synced_food_allows_omitted_recipe_id_and_rejects_explicit_mismatch(self) -> None:
        recipe = self.create_recipe(auto_create_food=True)
        recipe_id = recipe["id"]

        with self.SessionLocal() as db:
            linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert linked_food is not None

            # Omitting optional recipe_id in action="update" must preserve linked_food.recipe_id
            normalized_op = normalize_food_profile_draft_for_tools(
                db,
                family_id=self.family.id,
                payload={
                    "draftType": "food_profile",
                    "schemaVersion": "food_profile_operation.v1",
                    "action": "update",
                    "targetId": linked_food.id,
                    "expectedRowVersion": linked_food.row_version,
                    "payload": {
                        "name": linked_food.name,
                        "type": "selfMade",
                        "category": linked_food.category,
                        "notes": "AI 补充少油备注",
                    },
                },
            )
            self.assertEqual(normalized_op["payload"]["recipe_id"], recipe_id)
            updated = execute_food_profile_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload=normalized_op,
            )
            db.commit()
            self.assertEqual(updated.recipe_id, recipe_id)
            self.assertEqual(updated.notes, "AI 补充少油备注")

            # Explicitly passing recipe_id=None, recipeId=None, or mismatched recipe_id must be rejected
            for bad_fields in (
                {"recipe_id": None},
                {"recipeId": None},
                {"recipe_id": "recipe-other"},
                {"recipeId": "recipe-other"},
            ):
                with self.subTest(bad_fields=bad_fields):
                    with self.assertRaises(FoodWriteValidationError) as exc_ctx:
                        normalize_food_profile_draft_for_tools(
                            db,
                            family_id=self.family.id,
                            payload={
                                "draftType": "food_profile",
                                "schemaVersion": "food_profile_operation.v1",
                                "action": "update",
                                "targetId": linked_food.id,
                                "expectedRowVersion": linked_food.row_version,
                                "payload": {
                                    "name": linked_food.name,
                                    "type": "selfMade",
                                    "category": linked_food.category,
                                    **bad_fields,
                                },
                            },
                        )
                    self.assertEqual(str(exc_ctx.exception), SYNCED_SELF_MADE_MESSAGE)

    def test_non_synced_food_update_replaces_upload_cover_with_succeeded_pending_image_job(self) -> None:
        create_response = self.client.post(
            "/api/foods",
            json={
                "name": "老封面速食面",
                "type": "instant",
                "category": "速食",
                "flavor_tags": [],
                "suitable_meal_types": ["dinner"],
                "source_name": "超市",
                "purchase_source": "超市",
                "scene": "加班",
                "notes": "",
                "routine_note": "",
                "default_unit": "包",
                "default_storage": "常温",
                "favorite": False,
                "media_ids": [],
            },
        )
        self.assertEqual(create_response.status_code, 201, create_response.text)
        food_json = create_response.json()
        food_id = food_json["id"]

        with self.SessionLocal() as db:
            upload_cover_1 = MediaAsset(
                id="photo-upload-food-1",
                family_id=self.family.id,
                name="upload1.webp",
                url="/media/upload1.webp",
                file_path="foods/upload1.webp",
                source=MediaSource.UPLOAD,
                alt="旧上传图1",
                entity_type="food",
                entity_id=food_id,
                created_by=self.user.id,
            )
            db.add(upload_cover_1)
            rest_job, rest_ai_media = self._create_succeeded_image_job(
                db,
                job_id="image-job-food-replace-rest",
                media_id="photo-food-replace-rest",
                file_path="foods/ai-replace-rest.webp",
            )
            db.commit()

        # 1. REST PATCH replacing existing UPLOAD cover with media_ids=[] + succeeded pending_image_job_id
        patch_resp = self.client.patch(
            f"/api/foods/{food_id}",
            json={
                **food_json,
                "expected_row_version": food_json["row_version"],
                "media_ids": [],
                "pending_image_job_id": rest_job.id,
            },
        )
        self.assertEqual(patch_resp.status_code, 200, patch_resp.text)
        self.assertEqual([img["id"] for img in patch_resp.json()["images"]], [rest_ai_media.id])

        with self.SessionLocal() as db:
            refreshed_rest_job = db.get(AIImageGenerationJob, rest_job.id)
            assert refreshed_rest_job is not None
            self.assertEqual(refreshed_rest_job.bind_status, "bound")
            old_upload = db.get(MediaAsset, "photo-upload-food-1")
            assert old_upload is not None
            self.assertIsNone(old_upload.entity_id)

            # 2. AI approval entry replacing an UPLOAD cover with media_ids=[] + succeeded pending_image_job_id
            # Re-attach a fresh UPLOAD cover first so we exercise autoflush=False through approval commit too.
            for asset in db.scalars(
                select(MediaAsset).where(
                    MediaAsset.family_id == self.family.id,
                    MediaAsset.entity_type == "food",
                    MediaAsset.entity_id == food_id,
                )
            ):
                asset.entity_type = None
                asset.entity_id = None
            upload_cover_2 = MediaAsset(
                id="photo-upload-food-2",
                family_id=self.family.id,
                name="upload2.webp",
                url="/media/upload2.webp",
                file_path="foods/upload2.webp",
                source=MediaSource.UPLOAD,
                alt="旧上传图2",
                entity_type="food",
                entity_id=food_id,
                created_by=self.user.id,
            )
            db.add(upload_cover_2)
            approval_job, approval_ai_media = self._create_succeeded_image_job(
                db,
                job_id="image-job-food-replace-approval",
                media_id="photo-food-replace-approval",
                file_path="foods/ai-replace-approval.webp",
            )
            db.commit()

            food = db.get(Food, food_id)
            assert food is not None
            service = AIApplicationService(db)
            conversation = service._get_or_create_conversation(
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=None,
                prompt="更新速食面封面和备注",
                quick_task=None,
            )
            message = AIMessage(
                id="ai-message-food-replace-cover",
                family_id=self.family.id,
                conversation_id=conversation.id,
                role="assistant",
                content="",
                parts=[],
                created_by=self.user.id,
            )
            db.add(message)
            db.flush()
            draft, approval = service._create_draft_approval(
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conversation.id,
                message_id=message.id,
                run_id=None,
                draft_payload={
                    "draft_type": "food_profile",
                    "payload": {
                        "draftType": "food_profile",
                        "schemaVersion": "food_profile_operation.v1",
                        "action": "update",
                        "targetId": food.id,
                        "expectedRowVersion": food.row_version,
                        "payload": {
                            "name": "老封面速食面",
                            "type": "instant",
                            "category": "速食",
                            "notes": "审批层换图",
                        },
                    },
                },
            )
            value_key = next(iter(approval.initial_values))
            draft_value = dict(approval.initial_values[value_key])
            draft_value["payload"] = {
                **dict(draft_value["payload"]),
                "media_ids": [],
                "pending_image_job_id": approval_job.id,
            }
            submitted_values = {value_key: draft_value}
            decision_result = service._apply_approval_decision(
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id=conversation.id,
                approval_id=approval.id,
                decision="approved",
                draft_version=draft.version,
                values=submitted_values,
            )
            self.assertEqual(decision_result["draft"]["status"], "executed")
            refreshed_approval_job = db.get(AIImageGenerationJob, approval_job.id)
            assert refreshed_approval_job is not None
            self.assertEqual(refreshed_approval_job.bind_status, "bound")
            bound_assets = list(
                db.scalars(
                    select(MediaAsset).where(
                        MediaAsset.family_id == self.family.id,
                        MediaAsset.entity_type == "food",
                        MediaAsset.entity_id == food.id,
                    )
                )
            )
            self.assertEqual([asset.id for asset in bound_assets], [approval_ai_media.id])

    def test_legacy_recipe_with_empty_food_scene_tags_syncs_all_current_tags_when_appending(self) -> None:
        recipe = self.create_recipe(auto_create_food=True)
        recipe_id = recipe["id"]

        # Simulate a pre-upgrade DB state where recipe had ["工作日晚餐"] while linked food had [].
        with self.SessionLocal() as db:
            linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert linked_food is not None
            linked_food.scene_tags = []
            db.commit()

        append_resp = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "title": recipe["title"],
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": recipe["ingredient_items"],
                "steps": [{"text": "先炒蛋"}, {"text": "合炒"}],
                "tips": "追加场景标签",
                "scene_tags": ["工作日晚餐", "周末"],
                "media_ids": [],
                "expected_row_version": recipe["row_version"],
            },
        )
        self.assertEqual(append_resp.status_code, 200, append_resp.text)
        synced = next(item for item in self.client.get("/api/foods").json() if item["recipe_id"] == recipe_id)
        self.assertEqual(synced["scene_tags"], ["工作日晚餐", "周末"])

        # Repeat with a pre-upgrade food that already had a custom tag ["带饭"] but missed the old recipe tag.
        with self.SessionLocal() as db:
            linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert linked_food is not None
            linked_food.scene_tags = ["带饭"]
            db.commit()

        append_again = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "title": recipe["title"],
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": recipe["ingredient_items"],
                "steps": [{"text": "先炒蛋"}, {"text": "合炒"}],
                "tips": "再次追加场景标签",
                "scene_tags": ["工作日晚餐", "周末", "快手"],
                "media_ids": [],
                "expected_row_version": append_resp.json()["row_version"],
            },
        )
        self.assertEqual(append_again.status_code, 200, append_again.text)
        synced_again = next(item for item in self.client.get("/api/foods").json() if item["recipe_id"] == recipe_id)
        self.assertEqual(synced_again["scene_tags"], ["带饭", "工作日晚餐", "周末", "快手"])
