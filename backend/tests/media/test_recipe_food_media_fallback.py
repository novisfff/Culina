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
from app.services.serializers import serialize_food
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

    def test_ai_recipe_image_bind_detaches_legacy_duplicates_but_preserves_independent_food_photo(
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

            # Independent food-only upload takes precedence and is NOT detached by later recipe AI binds.
            food_only_upload = MediaAsset(
                id="food-only-upload-1",
                family_id=self.family.id,
                name="food-only.png",
                url="/media/food-only.png",
                file_path="foods/custom-upload.png",
                source=MediaSource.UPLOAD,
                alt="食物专属图",
                entity_type="food",
                entity_id=linked_food_id,
                created_by=self.user.id,
            )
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
            db.add_all((food_only_upload, second_recipe_ai, job2))
            db.flush()

            self.assertEqual(_bind_generated_asset_to_target(db, job2), "bound")
            db.flush()

            self.assertEqual(food_only_upload.entity_type, "food")
            self.assertEqual(food_only_upload.entity_id, linked_food_id)
            resolved_with_override = get_food_media_map(
                db,
                family_id=self.family.id,
                food_ids=[linked_food_id],
            ).get(("food", linked_food_id), [])
            self.assertEqual(
                [asset.id for asset in resolved_with_override],
                ["food-only-upload-1"],
            )
