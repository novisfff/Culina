from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa

from app.services.ai_contracts.draft_validation import normalize_recipe_draft_for_tools
from app.services.ai_contracts.drafts.recipes import RecipeStepDraftModel
from app.services.ai_operations.recipes import execute_recipe_draft
from ._support import RecipeApiTestCase


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "w5e6f7a8b9c0_add_recipe_step_ingredients.py"
)


def _load_migration() -> ModuleType:
    spec = spec_from_file_location("recipe_step_ingredients_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_step_ingredients_migration_upgrade_downgrade_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "step_ingredients.db"
    engine = sa.create_engine(f"sqlite:///{db_file}", future=True)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE recipe_steps ("
                "id VARCHAR(64) PRIMARY KEY, "
                "recipe_id VARCHAR(64) NOT NULL, "
                "title VARCHAR(80), "
                "text TEXT NOT NULL, "
                "icon VARCHAR(32) NOT NULL, "
                "summary VARCHAR(255) NOT NULL, "
                "estimated_minutes INTEGER, "
                "tip VARCHAR(255) NOT NULL, "
                "key_points JSON NOT NULL, "
                "sort_order INTEGER NOT NULL"
                ")"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO recipe_steps VALUES "
                "('step-1', 'recipe-1', '备菜', '切洋葱', 'tomato', '', 3, '', '[]', 0)"
            )
        )

    migration = _load_migration()
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()
        cols = {col["name"] for col in sa.inspect(conn).get_columns("recipe_steps")}
        assert "step_ingredients" in cols
        row = conn.execute(sa.text("SELECT step_ingredients FROM recipe_steps WHERE id = 'step-1'")).fetchone()
        assert row is not None and row[0] == "[]"

        # Idempotent re-run
        with Operations.context(ctx):
            migration.upgrade()

        # Downgrade removes the column cleanly
        with Operations.context(ctx):
            migration.downgrade()
        cols_after_down = {col["name"] for col in sa.inspect(conn).get_columns("recipe_steps")}
        assert "step_ingredients" not in cols_after_down

        # Re-upgrade works cleanly
        with Operations.context(ctx):
            migration.upgrade()
        cols_after_reup = {col["name"] for col in sa.inspect(conn).get_columns("recipe_steps")}
        assert "step_ingredients" in cols_after_reup


class RecipeStepIngredientsTestCase(RecipeApiTestCase):
    def test_recipe_crud_persists_and_normalizes_step_ingredients(self) -> None:
        create_res = self.client.post(
            "/api/recipes",
            json={
                "title": "香炒番茄鸡蛋",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": "easy",
                "ingredient_items": [
                    {"ingredient_id": self.egg.id, "ingredient_name": "鸡蛋", "quantity": 2, "unit": "个", "note": ""},
                    {"ingredient_id": self.tomato.id, "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""},
                    {"ingredient_id": self.salt.id, "ingredient_name": "盐", "quantity": 2, "unit": "g", "note": ""},
                ],
                "steps": [
                    {
                        "title": "切配",
                        "text": "番茄切块，鸡蛋打散。",
                        "icon": "tomato",
                        "estimated_minutes": 3,
                        "step_ingredients": [
                            {"ingredient_name": " 番茄 ", "note": "切块"},
                            {"ingredient_name": "番茄", "note": "切块"},
                            {"ingredient_name": "鸡蛋"},
                        ],
                    },
                    {
                        "title": "炒鸡蛋",
                        "text": "先放少量盐滑散鸡蛋。",
                        "icon": "pan",
                        "estimated_minutes": 2,
                        "step_ingredients": [
                            {"ingredient_name": "盐", "quantity": 0.5, "unit": "g", "note": "打蛋底味"},
                            {"ingredient_name": "鸡蛋", "quantity": 2, "unit": "个", "note": None},
                        ],
                    },
                    {
                        "title": "合炒出锅",
                        "text": "加剩余盐翻炒出锅。",
                        "icon": "plate",
                        "estimated_minutes": 3,
                    },
                ],
                "tips": "",
                "scene_tags": ["家常菜"],
                "media_ids": [],
            },
        )
        self.assertEqual(create_res.status_code, 201, create_res.text)
        created = create_res.json()
        self.assertEqual(
            created["steps"][0]["step_ingredients"],
            [
                {"ingredient_name": "番茄", "quantity": None, "unit": "", "note": "切块"},
                {"ingredient_name": "鸡蛋", "quantity": None, "unit": "", "note": ""},
            ],
        )
        self.assertEqual(
            created["steps"][1]["step_ingredients"],
            [
                {"ingredient_name": "盐", "quantity": 0.5, "unit": "g", "note": "打蛋底味"},
                {"ingredient_name": "鸡蛋", "quantity": 2.0, "unit": "个", "note": ""},
            ],
        )
        self.assertEqual(created["steps"][2]["step_ingredients"], [])

        # Update persists new step_ingredients and does not alter cook-preview totals (SSOT = ingredient_items)
        update_res = self.client.patch(
            f"/api/recipes/{created['id']}",
            json={
                "title": created["title"],
                "servings": created["servings"],
                "prep_minutes": created["prep_minutes"],
                "difficulty": created["difficulty"],
                "ingredient_items": [
                    {"ingredient_id": self.egg.id, "ingredient_name": "鸡蛋", "quantity": 2, "unit": "个", "note": ""},
                    {"ingredient_id": self.tomato.id, "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""},
                    {"ingredient_id": self.salt.id, "ingredient_name": "盐", "quantity": 2, "unit": "g", "note": ""},
                ],
                "steps": [
                    {
                        "title": "切配",
                        "text": "番茄切块。",
                        "icon": "tomato",
                        "step_ingredients": [{"ingredient_name": "番茄", "quantity": 1, "unit": "个", "note": "先切一半"}],
                    }
                ],
                "tips": "",
                "scene_tags": ["家常菜"],
                "media_ids": [],
                "expected_row_version": created["row_version"],
            },
        )
        self.assertEqual(update_res.status_code, 200, update_res.text)
        updated = update_res.json()
        self.assertEqual(
            updated["steps"][0]["step_ingredients"],
            [{"ingredient_name": "番茄", "quantity": 1.0, "unit": "个", "note": "先切一半"}],
        )

        # Cook preview still computes required quantities solely from recipe.ingredient_items
        preview_res = self.client.post(f"/api/recipes/{created['id']}/cook-preview", json={"servings": 4})
        self.assertEqual(preview_res.status_code, 200, preview_res.text)
        preview = preview_res.json()
        by_name = {item["ingredient_name"]: item for item in preview["shortages"]}
        self.assertEqual(by_name["鸡蛋"]["required_quantity"], 4.0)
        self.assertEqual(by_name["番茄"]["required_quantity"], 4.0)

    def test_ai_recipe_draft_schema_and_commit_preserve_step_ingredients(self) -> None:
        step_model = RecipeStepDraftModel(
            title="备料",
            text="番茄切块，鸡蛋打散。",
            icon="tomato",
            step_ingredients=[{"ingredient_name": "番茄", "note": "切块"}, {"ingredient_name": "鸡蛋"}],
        )
        self.assertEqual(len(step_model.step_ingredients), 2)

        raw_draft = {
            "draftType": "recipe",
            "schemaVersion": "recipe_operation.v1",
            "action": "create",
            "payload": {
                "title": "AI 番茄炒蛋",
                "servings": 2,
                "prep_minutes": 12,
                "difficulty": "easy",
                "ingredient_items": [
                    {"ingredient_id": self.tomato.id, "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""},
                    {"ingredient_id": self.egg.id, "ingredient_name": "鸡蛋", "quantity": 3, "unit": "个", "note": ""},
                ],
                "steps": [
                    {
                        "title": "切配",
                        "text": "番茄切块，鸡蛋打散。",
                        "icon": "tomato",
                        "estimated_minutes": 3,
                        "step_ingredients": [
                            {"ingredient_name": "番茄", "note": "切块"},
                            {"ingredient_name": "鸡蛋", "quantity": 3, "unit": "个"},
                        ],
                    },
                    {
                        "title": "炒蛋",
                        "text": "热油滑炒鸡蛋盛出。",
                        "icon": "pan",
                        "estimated_minutes": 3,
                        "step_ingredients": [{"ingredient_name": "鸡蛋"}],
                    },
                    {
                        "title": "合炒装盘",
                        "text": "炒出番茄汁后回锅鸡蛋拌匀装盘。",
                        "icon": "plate",
                        "estimated_minutes": 6,
                        "step_ingredients": [{"ingredient_name": "番茄"}, {"ingredient_name": "鸡蛋"}],
                    },
                ],
                "tips": "少盐提鲜。",
                "scene_tags": ["家常菜"],
            },
        }
        with self.SessionLocal() as db:
            normalized = normalize_recipe_draft_for_tools(db, family_id=self.family.id, payload=raw_draft)
            self.assertEqual(
                normalized["payload"]["steps"][0]["step_ingredients"],
                [
                    {"ingredient_name": "番茄", "quantity": None, "unit": "", "note": "切块"},
                    {"ingredient_name": "鸡蛋", "quantity": 3.0, "unit": "个", "note": ""},
                ],
            )
            created_recipe = execute_recipe_draft(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                payload=normalized,
            )
            db.commit()
            recipe_id = created_recipe.id

        recipes = self.client.get("/api/recipes").json()
        fetched = next(item for item in recipes if item["id"] == recipe_id)
        self.assertEqual(
            fetched["steps"][0]["step_ingredients"],
            [
                {"ingredient_name": "番茄", "quantity": None, "unit": "", "note": "切块"},
                {"ingredient_name": "鸡蛋", "quantity": 3.0, "unit": "个", "note": ""},
            ],
        )
