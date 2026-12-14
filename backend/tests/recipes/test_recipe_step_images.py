from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.kitchen.recipe_drafts import RecipeDraftGenerationInput, build_recipe_draft_messages
from app.ai.tools.base import ToolContext
from app.ai.tools.catalog.recipe import recipe_create_draft, recipe_read_by_id
from app.ai.workflows.runner_support.attachments import (
    InvalidCurrentAttachmentError,
    validate_draft_media_attachments,
)
from app.core.enums import MediaSource
from app.core.utils import utcnow
from app.models.domain import Family, MediaAsset, Recipe, RecipeStep
from app.services.ai_contracts.draft_validation import normalize_recipe_draft_for_tools
from app.services.ai_operations.draft_specs.recipes import _validate_recipe_approval_value
from app.services.ai_operations.recipes import execute_recipe_draft
from app.services.media import MEDIA_GC_DELETING_ENTITY_TYPE
from app.services.search.documents import build_recipe_search_document
from ._support import RecipeApiTestCase


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "y7a8b9c0d1e2_add_recipe_step_images.py"
)


def _load_migration() -> ModuleType:
    spec = spec_from_file_location("recipe_step_images_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_step_images_migration_upgrade_downgrade_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "step_images.db"
    engine = sa.create_engine(f"sqlite:///{db_file}", future=True)
    with engine.begin() as conn:
        conn.execute(sa.text("PRAGMA foreign_keys = ON"))
        conn.execute(sa.text("CREATE TABLE recipes (id VARCHAR(64) PRIMARY KEY)"))
        conn.execute(sa.text("INSERT INTO recipes VALUES ('recipe-1')"))
        conn.execute(
            sa.text(
                "CREATE TABLE recipe_steps ("
                "id VARCHAR(64) PRIMARY KEY, "
                "recipe_id VARCHAR(64) NOT NULL REFERENCES recipes(id) ON DELETE CASCADE, "
                "title VARCHAR(80), "
                "text TEXT NOT NULL, "
                "icon VARCHAR(32) NOT NULL, "
                "summary VARCHAR(255) NOT NULL, "
                "estimated_minutes INTEGER, "
                "tip VARCHAR(255) NOT NULL, "
                "key_points JSON NOT NULL, "
                "step_ingredients JSON NOT NULL, "
                "sort_order INTEGER NOT NULL"
                ")"
            )
        )
        conn.execute(sa.text("CREATE INDEX ix_recipe_steps_recipe_id ON recipe_steps (recipe_id)"))
        conn.execute(
            sa.text(
                "INSERT INTO recipe_steps VALUES "
                "('step-1', 'recipe-1', '嫩肉上浆', '1. 抓拌起胶', 'bowl', '', 5, '', '[]', '[]', 0)"
            )
        )

    migration = _load_migration()
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()
        insp = sa.inspect(conn)
        cols = {col["name"]: col for col in insp.get_columns("recipe_steps")}
        assert "step_images" in cols
        assert cols["step_images"]["nullable"] is False
        row = conn.execute(sa.text("SELECT step_images FROM recipe_steps WHERE id = 'step-1'")).fetchone()
        assert row is not None and row[0] == "[]"

        # Idempotent re-run is a no-op
        with Operations.context(ctx):
            migration.upgrade()

        # Downgrade removes column cleanly
        with Operations.context(ctx):
            migration.downgrade()
        cols_after_down = {col["name"] for col in sa.inspect(conn).get_columns("recipe_steps")}
        assert "step_images" not in cols_after_down

        # Re-upgrade works cleanly
        with Operations.context(ctx):
            migration.upgrade()

    with Session(engine) as session:
        step = session.get(RecipeStep, "step-1")
        assert step is not None
        assert step.step_images == []


class RecipeStepImagesTestCase(RecipeApiTestCase):
    def _seed_media(
        self,
        media_id: str,
        *,
        family_id: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
    ) -> str:
        target_family = family_id or self.family.id
        with self.SessionLocal() as db:
            if target_family != self.family.id and db.get(Family, target_family) is None:
                db.add(Family(id=target_family, name="其他家庭", motto="", location=""))
            db.add(
                MediaAsset(
                    id=media_id,
                    family_id=target_family,
                    name=f"{media_id}.webp",
                    url=f"/media/{target_family}/{media_id}.webp",
                    file_path=f"{target_family}/{media_id}.webp",
                    source=MediaSource.UPLOAD,
                    alt=media_id,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    created_at=utcnow(),
                    created_by=self.user.id,
                )
            )
            db.commit()
        return media_id

    def _base_recipe_payload(self, *, media_ids: list[str] | None = None, step_images: list[dict] | None = None) -> dict:
        return {
            "title": "滑蛋嫩肉片",
            "servings": 2,
            "prep_minutes": 15,
            "difficulty": "medium",
            "ingredient_items": [
                {
                    "ingredient_id": self.egg.id,
                    "ingredient_name": self.egg.name,
                    "quantity": 2,
                    "unit": "个",
                    "note": "",
                }
            ],
            "steps": [
                {
                    "title": "上浆嫩肉",
                    "text": "1. 抓拌 1分多钟至**肉片起胶发黏**。\n> 盆中出现少许白沫属正常现象",
                    "icon": "bowl",
                    "estimated_minutes": 5,
                    "step_images": step_images if step_images is not None else [],
                },
                {
                    "title": "滑炒出锅",
                    "text": "中火滑炒 1~2分钟 至断生。",
                    "icon": "pan",
                    "estimated_minutes": 3,
                },
                {
                    "title": "装盘",
                    "text": "趁热装盘即可。",
                    "icon": "plate",
                    "estimated_minutes": 1,
                },
            ],
            "tips": "火候不要太大",
            "scene_tags": ["家常菜"],
            "media_ids": media_ids if media_ids is not None else [],
        }

    def test_recipe_crud_persists_isolates_and_cleans_step_images(self) -> None:
        cover_id = self._seed_media("photo-cover-1")
        step_img_1 = self._seed_media("photo-step-1")
        step_img_2 = self._seed_media("photo-step-2")

        create_res = self.client.post(
            "/api/recipes",
            json=self._base_recipe_payload(
                media_ids=[cover_id],
                step_images=[
                    {"media_id": step_img_1, "caption": "  抓至肉片起胶发黏  "},
                    {"media_id": step_img_1, "caption": "重复项应去重"},
                    {"media_id": step_img_2, "caption": "蛋清吸收后状态"},
                ],
            ),
        )
        self.assertEqual(create_res.status_code, 201, create_res.text)
        created = create_res.json()
        recipe_id = created["id"]

        # Cover only contains cover_id; step images stay isolated from recipe cover
        self.assertEqual([img["id"] for img in created["images"]], [cover_id])
        self.assertEqual(len(created["steps"][0]["step_images"]), 2)
        self.assertEqual(created["steps"][0]["step_images"][0]["media_id"], step_img_1)
        self.assertEqual(created["steps"][0]["step_images"][0]["caption"], "抓至肉片起胶发黏")
        self.assertIn(f"/api/media/{step_img_1}/content", created["steps"][0]["step_images"][0]["image"]["url"])

        # Synced food does NOT inherit step images
        foods_res = self.client.get("/api/foods")
        self.assertEqual(foods_res.status_code, 200)
        synced = [item for item in foods_res.json() if item.get("recipe_id") == recipe_id]
        self.assertEqual(len(synced), 1)
        self.assertEqual([img["id"] for img in synced[0]["images"]], [cover_id])

        # Verify DB bindings: cover -> recipe, step photos -> recipe_step
        with self.SessionLocal() as db:
            cover_asset = db.get(MediaAsset, cover_id)
            s1_asset = db.get(MediaAsset, step_img_1)
            s2_asset = db.get(MediaAsset, step_img_2)
            assert cover_asset and s1_asset and s2_asset
            self.assertEqual((cover_asset.entity_type, cover_asset.entity_id), ("recipe", recipe_id))
            self.assertEqual((s1_asset.entity_type, s1_asset.entity_id), ("recipe_step", recipe_id))
            self.assertEqual((s2_asset.entity_type, s2_asset.entity_id), ("recipe_step", recipe_id))

        # Move cover_id out of cover and into step_images while removing step_img_2
        update_payload = self._base_recipe_payload(
            media_ids=[],
            step_images=[
                {"media_id": step_img_1, "caption": "起胶"},
                {"media_id": cover_id, "caption": "成品状态参考"},
            ],
        )
        update_payload["expected_row_version"] = created["row_version"]
        update_res = self.client.patch(f"/api/recipes/{recipe_id}", json=update_payload)
        self.assertEqual(update_res.status_code, 200, update_res.text)
        updated = update_res.json()
        self.assertEqual(updated["images"], [])
        self.assertEqual(
            [item["media_id"] for item in updated["steps"][0]["step_images"]],
            [step_img_1, cover_id],
        )

        with self.SessionLocal() as db:
            cover_moved = db.get(MediaAsset, cover_id)
            s1_kept = db.get(MediaAsset, step_img_1)
            s2_detached = db.get(MediaAsset, step_img_2)
            assert cover_moved and s1_kept and s2_detached
            self.assertEqual((cover_moved.entity_type, cover_moved.entity_id), ("recipe_step", recipe_id))
            self.assertIsNone(cover_moved.detached_at)
            self.assertEqual((s1_kept.entity_type, s1_kept.entity_id), ("recipe_step", recipe_id))
            self.assertIsNone(s2_detached.entity_type)
            self.assertIsNotNone(s2_detached.detached_at)

        # Delete recipe detaches all recipe_step media for Media GC
        delete_res = self.client.delete(
            f"/api/recipes/{recipe_id}",
            params={"expected_row_version": updated["row_version"]},
        )
        self.assertEqual(delete_res.status_code, 204, delete_res.text)
        with self.SessionLocal() as db:
            for mid in (cover_id, step_img_1):
                asset = db.get(MediaAsset, mid)
                assert asset is not None
                self.assertIsNone(asset.entity_type)
                self.assertIsNone(asset.entity_id)
                self.assertIsNotNone(asset.detached_at)

    def test_step_images_rejects_cross_family_gc_tombstone_and_over_limit(self) -> None:
        valid_cover = self._seed_media("photo-valid-cover")
        valid_step = self._seed_media("photo-valid-step")
        other_family_photo = self._seed_media("photo-other-family", family_id="family-other")
        tombstone_photo = self._seed_media("photo-gc-dead", entity_type=MEDIA_GC_DELETING_ENTITY_TYPE)

        create_res = self.client.post(
            "/api/recipes",
            json=self._base_recipe_payload(
                media_ids=[valid_cover],
                step_images=[{"media_id": valid_step, "caption": "正常步骤图"}],
            ),
        )
        self.assertEqual(create_res.status_code, 201)
        created = create_res.json()

        # Cross-family step photo fails atomically with 404 without detaching existing cover/step media
        bad_payload = self._base_recipe_payload(
            media_ids=[valid_cover],
            step_images=[{"media_id": other_family_photo, "caption": "越权图"}],
        )
        bad_payload["expected_row_version"] = created["row_version"]
        bad_res = self.client.patch(f"/api/recipes/{created['id']}", json=bad_payload)
        self.assertEqual(bad_res.status_code, 404)

        # GC tombstone step photo fails with 404
        gc_payload = self._base_recipe_payload(
            media_ids=[valid_cover],
            step_images=[{"media_id": tombstone_photo, "caption": "已清理"}],
        )
        gc_payload["expected_row_version"] = created["row_version"]
        gc_res = self.client.patch(f"/api/recipes/{created['id']}", json=gc_payload)
        self.assertEqual(gc_res.status_code, 404)

        # Existing bindings remain intact after rejected attempts
        with self.SessionLocal() as db:
            self.assertEqual(db.get(MediaAsset, valid_cover).entity_type, "recipe")
            self.assertEqual(db.get(MediaAsset, valid_step).entity_type, "recipe_step")

        # Over max_length=3 returns 422
        m1 = self._seed_media("photo-m1")
        m2 = self._seed_media("photo-m2")
        m3 = self._seed_media("photo-m3")
        m4 = self._seed_media("photo-m4")
        over_res = self.client.post(
            "/api/recipes",
            json=self._base_recipe_payload(
                step_images=[{"media_id": mid, "caption": ""} for mid in (m1, m2, m3, m4)]
            ),
        )
        self.assertEqual(over_res.status_code, 422)

    def test_ai_recipe_draft_preserves_step_images_and_enforces_attachment_security(self) -> None:
        existing_step_photo = self._seed_media("photo-ai-existing-step")
        current_chat_photo = self._seed_media("photo-ai-chat-step")
        stale_family_photo = self._seed_media("photo-ai-stale-step")

        create_res = self.client.post(
            "/api/recipes",
            json=self._base_recipe_payload(
                step_images=[{"media_id": existing_step_photo, "caption": "原步骤参考图"}],
            ),
        )
        self.assertEqual(create_res.status_code, 201)
        created = create_res.json()

        with self.SessionLocal() as db:
            # 1. recipe_read_by_id returns step_images with resolved image URLs
            ctx = ToolContext(
                db=db,
                family_id=self.family.id,
                user_id=self.user.id,
                conversation_id="conv-test",
                run_id="run-test",
                current_message_attachments=[{"mediaId": current_chat_photo, "kind": "image"}],
            )
            read_result = recipe_read_by_id(ctx, {"id": created["id"]})
            self.assertEqual(
                read_result["item"]["steps"][0]["step_images"][0]["media_id"],
                existing_step_photo,
            )

            # 2. AI update proposal omitting step_images preserves existing step photos
            omitted_draft = {
                "action": "update",
                "targetId": created["id"],
                "expectedRowVersion": created["row_version"],
                "payload": {
                    "title": "滑蛋嫩肉片（升级）",
                    "servings": 2,
                    "prep_minutes": 15,
                    "difficulty": "medium",
                    "ingredient_items": [
                        {
                            "ingredient_id": self.egg.id,
                            "ingredient_name": self.egg.name,
                            "quantity": 2,
                            "unit": "个",
                            "note": "",
                        }
                    ],
                    "steps": [
                        {"title": "上浆嫩肉", "text": "1. 加盐抓拌\n2. 放蛋清搅匀", "icon": "bowl"},
                        {"title": "滑炒出锅", "text": "中火滑炒 2 分钟。", "icon": "pan"},
                        {"title": "装盘", "text": "趁热装盘。", "icon": "plate"},
                    ],
                    "tips": "",
                    "scene_tags": ["家常菜"],
                },
            }
            tool_out = recipe_create_draft(ctx, {"draft": omitted_draft})
            normalized = tool_out["draft"]
            self.assertEqual(
                normalized["payload"]["steps"][0]["step_images"],
                [{"media_id": existing_step_photo, "caption": "原步骤参考图"}],
            )
            # before snapshot also reflects step media
            self.assertEqual(normalized["before"]["mediaCount"], 1)
            self.assertEqual(
                normalized["before"]["steps"][0]["step_images"][0]["media_id"],
                existing_step_photo,
            )

            # 3. Explicit empty step_images: [] clears photos intentionally
            cleared_draft = {
                **omitted_draft,
                "payload": {
                    **omitted_draft["payload"],
                    "steps": [
                        {**omitted_draft["payload"]["steps"][0], "step_images": []},
                        *omitted_draft["payload"]["steps"][1:],
                    ],
                },
            }
            cleared_norm = normalize_recipe_draft_for_tools(
                db, family_id=self.family.id, payload=cleared_draft, phase="proposal"
            )
            self.assertEqual(cleared_norm["payload"]["steps"][0]["step_images"], [])

            # 4. Attaching a current-message photo to a step succeeds; stale photo is rejected
            with_chat_photo = {
                **omitted_draft,
                "payload": {
                    **omitted_draft["payload"],
                    "steps": [
                        {
                            **omitted_draft["payload"]["steps"][0],
                            "step_images": [
                                {"media_id": existing_step_photo, "caption": "原步骤参考图"},
                                {"media_id": current_chat_photo, "caption": "新拍参考图"},
                            ],
                        },
                        *omitted_draft["payload"]["steps"][1:],
                    ],
                },
            }
            attached_out = recipe_create_draft(ctx, {"draft": with_chat_photo})["draft"]
            self.assertEqual(len(attached_out["payload"]["steps"][0]["step_images"]), 2)

            with_stale_photo = {
                **omitted_draft,
                "payload": {
                    **omitted_draft["payload"],
                    "steps": [
                        {
                            **omitted_draft["payload"]["steps"][0],
                            "step_images": [{"media_id": stale_family_photo, "caption": "偷渡旧图"}],
                        },
                        *omitted_draft["payload"]["steps"][1:],
                    ],
                },
            }
            with pytest.raises(InvalidCurrentAttachmentError):
                recipe_create_draft(ctx, {"draft": with_stale_photo})
            with pytest.raises(InvalidCurrentAttachmentError):
                validate_draft_media_attachments(
                    db,
                    family_id=self.family.id,
                    draft_type="recipe",
                    payload=with_stale_photo,
                    current_attachments=[{"mediaId": current_chat_photo, "kind": "image"}],
                )

            # 5. Approval validation allows removing/editing caption, blocks injecting unauthorized media_id
            approved_edit_caption = {
                **attached_out,
                "payload": {
                    **attached_out["payload"],
                    "steps": [
                        {
                            **attached_out["payload"]["steps"][0],
                            "step_images": [{"media_id": current_chat_photo, "caption": "改后图注"}],
                        },
                        *attached_out["payload"]["steps"][1:],
                    ],
                },
            }
            _validate_recipe_approval_value(attached_out, approved_edit_caption)

            tampered_approval = {
                **attached_out,
                "payload": {
                    **attached_out["payload"],
                    "steps": [
                        {
                            **attached_out["payload"]["steps"][0],
                            "step_images": [{"media_id": stale_family_photo, "caption": "注入"}],
                        },
                        *attached_out["payload"]["steps"][1:],
                    ],
                },
            }
            with pytest.raises(ValueError, match="invalid_current_attachment"):
                _validate_recipe_approval_value(attached_out, tampered_approval)

            # 6. Execute approved draft persists new step_images cleanly
            updated_recipe = execute_recipe_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload=approved_edit_caption,
            )
            db.commit()
            self.assertEqual(
                updated_recipe.steps[0].step_images,
                [{"media_id": current_chat_photo, "caption": "改后图注"}],
            )

            # 7. Search document strips markdown markers from step text
            doc = build_recipe_search_document(updated_recipe)
            self.assertNotIn("**", doc.detail_text)
            self.assertNotIn("> ", doc.detail_text)

    def test_recipe_draft_prompt_guides_light_markdown_steps(self) -> None:
        from types import SimpleNamespace

        fake_context = SimpleNamespace(family=self.family, ingredients=[self.egg])
        system_prompt, _ = build_recipe_draft_messages(
            fake_context,
            RecipeDraftGenerationInput(prompt="做一道滑蛋嫩肉片"),
        )
        self.assertIn("受限做菜轻 Markdown", system_prompt)
        self.assertIn("**...**", system_prompt)
        self.assertIn("禁止输出 `#`", system_prompt)
