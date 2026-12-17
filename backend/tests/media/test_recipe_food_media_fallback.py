from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.ai.images.jobs import _bind_generated_asset_to_target
from app.ai.tools.catalog.common import entity_media_map
from app.core.enums import ImageGenerationMode, MealType, MediaSource
from app.models.domain import AIImageGenerationJob, Food, MealLog, MealLogFood, MediaAsset
from app.repos.meal_log_candidates import serialize_meal_log_candidates
from app.repos.media import (
    build_media_map,
    get_food_media_map,
    get_media_assets_for_family,
)
from app.services.meal_log_insights import _load_cover_map
from app.services.serializers import serialize_food, serialize_meal_log
from tests.recipes._support import RecipeApiTestCase


class RecipeFoodMediaFallbackTestCase(RecipeApiTestCase):
    def _create_upload_media(
        self,
        *,
        media_id: str,
        file_path: str,
        size_bytes: int = 1024,
        entity_type: str | None = None,
        entity_id: str | None = None,
    ) -> MediaAsset:
        with self.SessionLocal() as db:
            asset = MediaAsset(
                id=media_id,
                family_id=self.family.id,
                name=f"{media_id}.webp",
                url=f"/media/{file_path}",
                file_path=file_path,
                source=MediaSource.UPLOAD,
                alt="测试图片",
                size_bytes=size_bytes,
                entity_type=entity_type,
                entity_id=entity_id,
                created_by=self.user.id,
            )
            db.add(asset)
            db.commit()
            return asset

    def test_recipe_sync_avoids_duplicate_media_rows_and_falls_back_across_food_readers(
        self,
    ) -> None:
        self._create_upload_media(
            media_id="photo-recipe-only-1",
            file_path="recipes/no-dup-1.webp",
            size_bytes=4096,
        )
        self._create_upload_media(
            media_id="photo-recipe-only-2",
            file_path="recipes/no-dup-2.webp",
            size_bytes=2048,
        )

        create_resp = self.client.post(
            "/api/recipes",
            json={
                "title": "清炒西兰花",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": [
                    {
                        "ingredient_id": self.tomato.id,
                        "ingredient_name": "番茄",
                        "quantity": 1,
                        "unit": "个",
                        "note": "",
                    }
                ],
                "steps": [{"text": "翻炒出锅"}],
                "tips": "",
                "scene_tags": ["工作日晚餐"],
                "media_ids": ["photo-recipe-only-1"],
            },
        )
        self.assertEqual(create_resp.status_code, 201, create_resp.text)
        recipe_id = create_resp.json()["id"]

        with self.SessionLocal() as db:
            linked_food = db.scalar(
                select(Food).where(
                    Food.family_id == self.family.id,
                    Food.recipe_id == recipe_id,
                )
            )
            assert linked_food is not None
            linked_food_id = linked_food.id

            # Zero duplicated rows on entity_type="food"; single authoritative row on "recipe".
            all_rows_for_path = list(
                db.scalars(
                    select(MediaAsset).where(
                        MediaAsset.family_id == self.family.id,
                        MediaAsset.file_path == "recipes/no-dup-1.webp",
                    )
                )
            )
            self.assertEqual(len(all_rows_for_path), 1)
            self.assertEqual(all_rows_for_path[0].entity_type, "recipe")
            self.assertEqual(all_rows_for_path[0].entity_id, recipe_id)

            # Repo helper, full-family serializer, AI entity_media_map, meal insights & candidates all resolve fallback.
            fallback_map = get_food_media_map(
                db,
                family_id=self.family.id,
                food_ids=[linked_food_id],
            )
            self.assertEqual(
                [asset.id for asset in fallback_map.get(("food", linked_food_id), [])],
                ["photo-recipe-only-1"],
            )

            family_media_map = build_media_map(
                get_media_assets_for_family(db, self.family.id)
            )
            serialized = serialize_food(linked_food, family_media_map)
            self.assertEqual([img["id"] for img in serialized["images"]], ["photo-recipe-only-1"])

            ai_map = entity_media_map(
                db,
                family_id=self.family.id,
                entity_types={"food"},
                entity_ids=[linked_food_id],
            )
            self.assertEqual(
                [asset.id for asset in ai_map.get(("food", linked_food_id), [])],
                ["photo-recipe-only-1"],
            )

            covers = _load_cover_map(db, family_id=self.family.id, food_ids=[linked_food_id])
            assert covers[linked_food_id] is not None
            self.assertEqual(covers[linked_food_id]["id"], "photo-recipe-only-1")

            meal_log = MealLog(
                id="meal-log-fallback-1",
                family_id=self.family.id,
                date=date(2026, 12, 1),
                meal_type=MealType.DINNER,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add(meal_log)
            db.flush()
            db.add(
                MealLogFood(
                    id="mlf-fallback-1",
                    meal_log_id=meal_log.id,
                    food_id=linked_food_id,
                    servings=Decimal("1"),
                )
            )
            db.flush()
            candidates = serialize_meal_log_candidates(
                db,
                family_id=self.family.id,
                meal_logs=[meal_log],
            )
            self.assertEqual(candidates[0]["preview_media"]["id"], "photo-recipe-only-1")
            self.assertEqual(candidates[0]["foods"][0]["cover"]["id"], "photo-recipe-only-1")

        # HTTP /api/foods exposes the linked recipe image seamlessly.
        foods_resp = self.client.get("/api/foods")
        self.assertEqual(foods_resp.status_code, 200)
        food_item = next(item for item in foods_resp.json() if item["id"] == linked_food_id)
        self.assertEqual([img["id"] for img in food_item["images"]], ["photo-recipe-only-1"])

        # Updating recipe photos reflects immediately on food with zero duplicate rows.
        patch_resp = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "expected_row_version": create_resp.json()["row_version"],
                "title": "清炒西兰花",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": [
                    {
                        "ingredient_id": self.tomato.id,
                        "ingredient_name": "番茄",
                        "quantity": 1,
                        "unit": "个",
                        "note": "",
                    }
                ],
                "steps": [{"text": "翻炒出锅"}],
                "tips": "",
                "scene_tags": ["工作日晚餐"],
                "media_ids": ["photo-recipe-only-2"],
            },
        )
        self.assertEqual(patch_resp.status_code, 200, patch_resp.text)
        foods_resp2 = self.client.get("/api/foods")
        food_item2 = next(item for item in foods_resp2.json() if item["id"] == linked_food_id)
        self.assertEqual([img["id"] for img in food_item2["images"]], ["photo-recipe-only-2"])

    def test_linked_recipe_cover_overrides_stale_food_upload_on_read_and_detaches_on_ai_bind(
        self,
    ) -> None:
        recipe = self.create_recipe(auto_create_food=True)
        recipe_id = recipe["id"]

        with self.SessionLocal() as db:
            linked_food = db.scalar(
                select(Food).where(
                    Food.family_id == self.family.id,
                    Food.recipe_id == recipe_id,
                )
            )
            assert linked_food is not None
            linked_food_id = linked_food.id

            # Seed a pre-P12 legacy duplicated AI row on linked_food.
            legacy_food_ai = MediaAsset(
                id="legacy-food-ai-dup",
                family_id=self.family.id,
                name="legacy.png",
                url="/media/legacy.png",
                file_path="recipes/legacy-ai.png",
                source=MediaSource.AI,
                alt="旧 AI 图",
                entity_type="food",
                entity_id=linked_food_id,
                created_by=self.user.id,
            )
            new_recipe_ai = MediaAsset(
                id="new-recipe-ai-1",
                family_id=self.family.id,
                name="new.png",
                url="/media/new.png",
                file_path="recipes/new-ai.png",
                source=MediaSource.AI,
                generation_mode=ImageGenerationMode.TEXT,
                alt="新 AI 图",
                created_by=self.user.id,
            )
            job = AIImageGenerationJob(
                id="img-job-recipe-dedup-1",
                family_id=self.family.id,
                user_id=self.user.id,
                status="succeeded",
                bind_status="pending",
                target_entity_type="recipe",
                target_entity_id=recipe_id,
                request_payload={"bind_strategy": "replace"},
                generated_media_id=new_recipe_ai.id,
            )
            db.add_all((legacy_food_ai, new_recipe_ai, job))
            db.flush()

            self.assertEqual(_bind_generated_asset_to_target(db, job), "bound")
            db.flush()

            # Legacy duplicate detached, zero new duplicate food rows created, fallback shows new_recipe_ai.
            self.assertIsNone(legacy_food_ai.entity_type)
            self.assertIsNotNone(legacy_food_ai.detached_at)
            direct_rows = list(
                db.scalars(
                    select(MediaAsset).where(
                        MediaAsset.family_id == self.family.id,
                        MediaAsset.entity_type == "food",
                        MediaAsset.entity_id == linked_food_id,
                    )
                )
            )
            self.assertEqual(direct_rows, [])
            resolved = get_food_media_map(
                db,
                family_id=self.family.id,
                food_ids=[linked_food_id],
            ).get(("food", linked_food_id), [])
            self.assertEqual([asset.id for asset in resolved], ["new-recipe-ai-1"])

            # Even if a stale UPLOAD row lingers on the linked self-made food (e.g. an older
            # imported thumbnail whose original recipe row was already replaced/GC'd), all read
            # paths immediately prefer the linked recipe's authoritative cover before any write.
            stale_food_upload = MediaAsset(
                id="stale-food-upload-1",
                family_id=self.family.id,
                name="stale-thumb.png",
                url="/media/stale-thumb.png",
                file_path="foods/stale-thumb.png",
                source=MediaSource.UPLOAD,
                alt="旧视频截图封面",
                entity_type="food",
                entity_id=linked_food_id,
                created_by=self.user.id,
            )
            meal_log = MealLog(
                id="meal-log-stale-food-1",
                family_id=self.family.id,
                date=date(2026, 12, 2),
                meal_type=MealType.LUNCH,
                created_by=self.user.id,
                updated_by=self.user.id,
            )
            db.add_all((stale_food_upload, meal_log))
            db.flush()
            db.add(
                MealLogFood(
                    id="mlf-stale-food-1",
                    meal_log_id=meal_log.id,
                    food_id=linked_food_id,
                    servings=Decimal("1"),
                )
            )
            db.commit()

            resolved_before_write = get_food_media_map(
                db,
                family_id=self.family.id,
                food_ids=[linked_food_id],
            ).get(("food", linked_food_id), [])
            self.assertEqual(
                [asset.id for asset in resolved_before_write],
                ["new-recipe-ai-1"],
            )

            family_media_map = build_media_map(
                get_media_assets_for_family(db, self.family.id)
            )
            serialized_food = serialize_food(linked_food, family_media_map)
            self.assertEqual(
                [img["id"] for img in serialized_food["images"]],
                ["new-recipe-ai-1"],
            )

            serialized_meal = serialize_meal_log(meal_log, family_media_map)
            self.assertEqual(
                serialized_meal["food_entries"][0]["food_cover"]["id"],
                "new-recipe-ai-1",
            )

            ai_map = entity_media_map(
                db,
                family_id=self.family.id,
                entity_types={"food"},
                entity_ids=[linked_food_id],
            )
            self.assertEqual(
                [asset.id for asset in ai_map.get(("food", linked_food_id), [])],
                ["new-recipe-ai-1"],
            )

            covers = _load_cover_map(db, family_id=self.family.id, food_ids=[linked_food_id])
            assert covers[linked_food_id] is not None
            self.assertEqual(covers[linked_food_id]["id"], "new-recipe-ai-1")

            candidates = serialize_meal_log_candidates(
                db,
                family_id=self.family.id,
                meal_logs=[meal_log],
            )
            self.assertEqual(candidates[0]["preview_media"]["id"], "new-recipe-ai-1")
            self.assertEqual(candidates[0]["foods"][0]["cover"]["id"], "new-recipe-ai-1")

        foods_before_rebind = self.client.get("/api/foods")
        self.assertEqual(foods_before_rebind.status_code, 200)
        food_before_rebind = next(
            item for item in foods_before_rebind.json() if item["id"] == linked_food_id
        )
        self.assertEqual(
            [img["id"] for img in food_before_rebind["images"]],
            ["new-recipe-ai-1"],
        )

        # Regenerating the recipe AI cover detaches the stale food upload so GC can reclaim it.
        with self.SessionLocal() as db:
            second_recipe_ai = MediaAsset(
                id="new-recipe-ai-2",
                family_id=self.family.id,
                name="new2.png",
                url="/media/new2.png",
                file_path="recipes/new-ai-2.png",
                source=MediaSource.AI,
                generation_mode=ImageGenerationMode.TEXT,
                alt="新 AI 图 2",
                created_by=self.user.id,
            )
            job2 = AIImageGenerationJob(
                id="img-job-recipe-dedup-2",
                family_id=self.family.id,
                user_id=self.user.id,
                status="succeeded",
                bind_status="pending",
                target_entity_type="recipe",
                target_entity_id=recipe_id,
                request_payload={"bind_strategy": "replace"},
                generated_media_id=second_recipe_ai.id,
            )
            db.add_all((second_recipe_ai, job2))
            db.flush()

            self.assertEqual(_bind_generated_asset_to_target(db, job2), "bound")
            db.commit()

            stale_after_rebind = db.get(MediaAsset, "stale-food-upload-1")
            assert stale_after_rebind is not None
            self.assertIsNone(stale_after_rebind.entity_type)
            self.assertIsNone(stale_after_rebind.entity_id)
            self.assertIsNotNone(stale_after_rebind.detached_at)

            resolved_after_rebind = get_food_media_map(
                db,
                family_id=self.family.id,
                food_ids=[linked_food_id],
            ).get(("food", linked_food_id), [])
            self.assertEqual(
                [asset.id for asset in resolved_after_rebind],
                ["new-recipe-ai-2"],
            )

    def test_recipe_update_detaches_stale_food_media_when_recipe_has_cover_and_preserves_fallback_when_empty(
        self,
    ) -> None:
        self._create_upload_media(
            media_id="photo-recipe-base",
            file_path="recipes/base-photo.webp",
            size_bytes=2048,
        )
        create_resp = self.client.post(
            "/api/recipes",
            json={
                "title": "番茄炒蛋",
                "servings": 2,
                "prep_minutes": 10,
                "difficulty": "easy",
                "ingredient_items": [
                    {
                        "ingredient_id": self.tomato.id,
                        "ingredient_name": "番茄",
                        "quantity": 2,
                        "unit": "个",
                        "note": "",
                    }
                ],
                "steps": [{"text": "翻炒"}],
                "tips": "原备注",
                "scene_tags": ["快手"],
                "media_ids": ["photo-recipe-base"],
            },
        )
        self.assertEqual(create_resp.status_code, 201, create_resp.text)
        recipe_id = create_resp.json()["id"]

        with self.SessionLocal() as db:
            linked_food = db.scalar(
                select(Food).where(
                    Food.family_id == self.family.id,
                    Food.recipe_id == recipe_id,
                )
            )
            assert linked_food is not None
            linked_food_id = linked_food.id
            # Seed a stale food-only upload alongside a pre-P12 legacy recipe copy.
            db.add_all(
                (
                    MediaAsset(
                        id="food-stale-upload",
                        family_id=self.family.id,
                        name="food-own.webp",
                        url="/media/foods/stale-own.webp",
                        file_path="foods/stale-own.webp",
                        source=MediaSource.UPLOAD,
                        alt="残留食物封面",
                        size_bytes=1024,
                        entity_type="food",
                        entity_id=linked_food_id,
                        created_by=self.user.id,
                    ),
                    MediaAsset(
                        id="food-legacy-recipe-copy",
                        family_id=self.family.id,
                        name="copy.webp",
                        url="/media/recipes/base-photo.webp",
                        file_path="recipes/base-photo.webp",
                        source=MediaSource.UPLOAD,
                        alt="旧菜谱副本",
                        size_bytes=0,
                        entity_type="food",
                        entity_id=linked_food_id,
                        created_by=self.user.id,
                    ),
                )
            )
            db.commit()

        # 1. Recipe PATCH with active cover detaches all stale food-bound assets; food shows recipe cover.
        patch_resp = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "expected_row_version": create_resp.json()["row_version"],
                "title": "番茄炒蛋",
                "servings": 2,
                "prep_minutes": 10,
                "difficulty": "easy",
                "ingredient_items": [
                    {
                        "ingredient_id": self.tomato.id,
                        "ingredient_name": "番茄",
                        "quantity": 2,
                        "unit": "个",
                        "note": "",
                    }
                ],
                "steps": [{"text": "翻炒"}],
                "tips": "只改了文字备注",
                "scene_tags": ["快手"],
                "media_ids": ["photo-recipe-base"],
            },
        )
        self.assertEqual(patch_resp.status_code, 200, patch_resp.text)

        foods_after_patch = self.client.get("/api/foods").json()
        food_after_patch = next(item for item in foods_after_patch if item["id"] == linked_food_id)
        self.assertEqual(
            [img["id"] for img in food_after_patch["images"]],
            ["photo-recipe-base"],
        )

        with self.SessionLocal() as db:
            stale_asset = db.get(MediaAsset, "food-stale-upload")
            legacy_copy = db.get(MediaAsset, "food-legacy-recipe-copy")
            assert stale_asset is not None and legacy_copy is not None
            self.assertIsNone(stale_asset.entity_type)
            self.assertIsNone(stale_asset.entity_id)
            self.assertIsNotNone(stale_asset.detached_at)
            self.assertIsNone(legacy_copy.entity_type)
            self.assertIsNone(legacy_copy.entity_id)
            self.assertIsNotNone(legacy_copy.detached_at)

            # 2. When clearing the recipe cover (media_ids=[]), a legacy copy matching the
            # previous recipe file_path is detached, while an unrelated food upload survives as fallback.
            db.add_all(
                (
                    MediaAsset(
                        id="food-fallback-upload",
                        family_id=self.family.id,
                        name="fallback.webp",
                        url="/media/foods/fallback-own.webp",
                        file_path="foods/fallback-own.webp",
                        source=MediaSource.UPLOAD,
                        alt="无菜谱图时的兜底图",
                        size_bytes=1024,
                        entity_type="food",
                        entity_id=linked_food_id,
                        created_by=self.user.id,
                    ),
                    MediaAsset(
                        id="food-legacy-copy-before-clear",
                        family_id=self.family.id,
                        name="copy-clear.webp",
                        url="/media/recipes/base-photo.webp",
                        file_path="recipes/base-photo.webp",
                        source=MediaSource.UPLOAD,
                        alt="待清理的旧菜谱副本",
                        size_bytes=0,
                        entity_type="food",
                        entity_id=linked_food_id,
                        created_by=self.user.id,
                    ),
                )
            )
            db.commit()

        clear_resp = self.client.patch(
            f"/api/recipes/{recipe_id}",
            json={
                "expected_row_version": patch_resp.json()["row_version"],
                "title": "番茄炒蛋",
                "servings": 2,
                "prep_minutes": 10,
                "difficulty": "easy",
                "ingredient_items": [
                    {
                        "ingredient_id": self.tomato.id,
                        "ingredient_name": "番茄",
                        "quantity": 2,
                        "unit": "个",
                        "note": "",
                    }
                ],
                "steps": [{"text": "翻炒"}],
                "tips": "清空菜谱图",
                "scene_tags": ["快手"],
                "media_ids": [],
            },
        )
        self.assertEqual(clear_resp.status_code, 200, clear_resp.text)

        foods_after_clear = self.client.get("/api/foods").json()
        food_after_clear = next(item for item in foods_after_clear if item["id"] == linked_food_id)
        self.assertEqual(
            [img["id"] for img in food_after_clear["images"]],
            ["food-fallback-upload"],
        )

        with self.SessionLocal() as db:
            fallback_asset = db.get(MediaAsset, "food-fallback-upload")
            cleared_copy = db.get(MediaAsset, "food-legacy-copy-before-clear")
            assert fallback_asset is not None and cleared_copy is not None
            self.assertEqual(fallback_asset.entity_type, "food")
            self.assertIsNone(fallback_asset.detached_at)
            self.assertIsNone(cleared_copy.entity_type)
            self.assertIsNotNone(cleared_copy.detached_at)

            # 3. Once the recipe receives a new AI cover, fallback food upload is detached and
            # the recipe's AI cover becomes authoritative everywhere.
            generated = MediaAsset(
                id="recipe-ai-new-cover",
                family_id=self.family.id,
                name="ai-cover.png",
                url="/media/recipes/ai-cover.png",
                file_path="recipes/ai-cover.png",
                source=MediaSource.AI,
                generation_mode=ImageGenerationMode.TEXT,
                alt="菜谱新 AI 图",
                created_by=self.user.id,
            )
            job = AIImageGenerationJob(
                id="img-job-mixed-food-assets",
                family_id=self.family.id,
                user_id=self.user.id,
                status="succeeded",
                bind_status="pending",
                target_entity_type="recipe",
                target_entity_id=recipe_id,
                request_payload={"bind_strategy": "append"},
                generated_media_id=generated.id,
            )
            db.add_all((generated, job))
            db.flush()

            self.assertEqual(_bind_generated_asset_to_target(db, job), "bound")
            db.commit()

        foods_after_ai = self.client.get("/api/foods").json()
        food_after_ai = next(item for item in foods_after_ai if item["id"] == linked_food_id)
        self.assertEqual(
            [img["id"] for img in food_after_ai["images"]],
            ["recipe-ai-new-cover"],
        )
        with self.SessionLocal() as db:
            fallback_after_ai = db.get(MediaAsset, "food-fallback-upload")
            assert fallback_after_ai is not None
            self.assertIsNone(fallback_after_ai.entity_type)
            self.assertIsNotNone(fallback_after_ai.detached_at)
