from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import select

from ._support import RecipeApiTestCase

from app.ai.tools.draft_validation import normalize_food_profile_draft_for_tools
from app.core.enums import ActivityAction, FoodType, MediaSource, UserRole
from app.core.utils import utcnow
from app.models.domain import (
    AIImageGenerationJob,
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
                    payload={"name": "伪造家常菜", "type": "selfMade", "category": "家常菜"},
                )
            with self.assertRaisesRegex(ValueError, "普通食物不能关联菜谱"):
                normalize_food_profile_draft_for_tools(
                    db,
                    family_id=self.family.id,
                    payload={"name": "挂菜谱速食", "type": "instant", "category": "速食", "recipe_id": "recipe-fake"},
                )

            with self.assertRaises(FoodWriteValidationError) as self_made_err:
                execute_food_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={"name": "伪造家常菜", "type": "selfMade", "category": "家常菜"},
                    assert_updated_at_matches=_noop_updated_at,
                )
            self.assertEqual(str(self_made_err.exception), SYNCED_SELF_MADE_MESSAGE)

            with self.assertRaises(FoodWriteValidationError) as recipe_err:
                execute_food_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={"name": "挂菜谱速食", "type": "instant", "category": "速食", "recipe_id": "recipe-fake"},
                    assert_updated_at_matches=_noop_updated_at,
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
                    existing_food=target_food,
                )
                updated = execute_food_profile_draft(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    payload={
                        "action": "update",
                        "targetId": target_food.id,
                        "baseUpdatedAt": target_food.updated_at.isoformat(),
                        "payload": normalized,
                    },
                    assert_updated_at_matches=_noop_updated_at,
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
                            "action": "update",
                            "targetId": target_food.id,
                            "baseUpdatedAt": target_food.updated_at.isoformat(),
                            "payload": {
                                "name": target_food.name,
                                "type": "instant",
                                "category": "速食",
                                "recipe_id": None,
                            },
                        },
                        assert_updated_at_matches=_noop_updated_at,
                    )
                with self.assertRaises(FoodWriteValidationError):
                    execute_food_profile_draft(
                        db,
                        family_id=self.family.id,
                        user_id=self.user.id,
                        payload={
                            "action": "update",
                            "targetId": target_food.id,
                            "baseUpdatedAt": target_food.updated_at.isoformat(),
                            "payload": {
                                "name": target_food.name,
                                "type": "selfMade",
                                "category": "家常菜",
                                "recipe_id": "recipe-other",
                            },
                        },
                        assert_updated_at_matches=_noop_updated_at,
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
                "stock_quantity": 2,
                "stock_unit": "袋",
                "storage_location": "冷冻",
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
                        "action": "update",
                        "targetId": food.id,
                        "baseUpdatedAt": food.updated_at.isoformat(),
                        "payload": {"name": "伪装家常水饺", "type": "selfMade", "category": "家常菜"},
                    },
                    assert_updated_at_matches=_noop_updated_at,
                )

            updated = execute_food_profile_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
                    "action": "update",
                    "targetId": food.id,
                    "baseUpdatedAt": food.updated_at.isoformat(),
                    "payload": {
                        "name": "速食三鲜水饺",
                        "type": "instant",
                        "category": "速食",
                        "flavor_tags": [" 三鲜 ", "三鲜", " "],
                        "scene_tags": [" 夜宵 "],
                        "scene": "加班、省事",
                        "suitable_meal_types": ["dinner", "snack"],
                        "storage_location": "",
                        "stock_quantity": 2,
                        "stock_unit": "袋",
                        "media_ids": [],
                        "pending_image_job_id": job.id,
                    },
                },
                assert_updated_at_matches=_noop_updated_at,
            )
            db.commit()

            self.assertEqual(updated.storage_location, "冷冻")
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
                "stock_quantity": None,
                "stock_unit": "份",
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
                    "action": "set_favorite",
                    "targetId": food.id,
                    "baseUpdatedAt": food.updated_at.isoformat(),
                    "payload": {"favorite": True},
                },
                assert_updated_at_matches=_noop_updated_at,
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

        with self.SessionLocal() as db:
            linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert linked_food is not None
            food_assets = list(
                db.scalars(
                    select(MediaAsset).where(
                        MediaAsset.family_id == self.family.id,
                        MediaAsset.entity_type == "food",
                        MediaAsset.entity_id == linked_food.id,
                    )
                )
            )
            self.assertEqual([asset.file_path for asset in food_assets], [create_media.file_path])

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
            },
        )
        self.assertEqual(update_resp.status_code, 200, update_resp.text)

        with self.SessionLocal() as db:
            linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == recipe_id))
            assert linked_food is not None
            food_assets = list(
                db.scalars(
                    select(MediaAsset).where(
                        MediaAsset.family_id == self.family.id,
                        MediaAsset.entity_type == "food",
                        MediaAsset.entity_id == linked_food.id,
                    )
                )
            )
            self.assertEqual([asset.file_path for asset in food_assets], [update_media.file_path])

            # 3. AI execute_recipe_draft create with already-succeeded pending_image_job_id
            ai_recipe = execute_recipe_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload={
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
                assert_updated_at_matches=_noop_updated_at,
            )
            db.commit()

            ai_linked_food = db.scalar(select(Food).where(Food.family_id == self.family.id, Food.recipe_id == ai_recipe.id))
            assert ai_linked_food is not None
            ai_food_assets = list(
                db.scalars(
                    select(MediaAsset).where(
                        MediaAsset.family_id == self.family.id,
                        MediaAsset.entity_type == "food",
                        MediaAsset.entity_id == ai_linked_food.id,
                    )
                )
            )
            self.assertEqual([asset.file_path for asset in ai_food_assets], [ai_create_media.file_path])
