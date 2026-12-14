from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa

from app.models.domain import InventoryItem, RecipeStep
from app.services.ai_contracts.draft_validation import normalize_recipe_draft_for_tools
from app.services.ai_contracts.drafts import validate_draft_input_envelope
from app.services.ai_contracts.drafts.recipes import RecipeStepDraftModel
from app.services.ai_operations.recipes import execute_recipe_draft
from app.services.serializers import _serialize_step_ingredients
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
                "sort_order INTEGER NOT NULL"
                ")"
            )
        )
        conn.execute(sa.text("CREATE INDEX ix_recipe_steps_recipe_id ON recipe_steps (recipe_id)"))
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
        insp = sa.inspect(conn)
        cols = {col["name"]: col for col in insp.get_columns("recipe_steps")}
        assert "step_ingredients" in cols
        assert cols["step_ingredients"]["nullable"] is False
        indexes = {idx["name"] for idx in insp.get_indexes("recipe_steps")}
        assert "ix_recipe_steps_recipe_id" in indexes
        fks = insp.get_foreign_keys("recipe_steps")
        assert any(fk.get("referred_table") == "recipes" for fk in fks)
        row = conn.execute(sa.text("SELECT step_ingredients FROM recipe_steps WHERE id = 'step-1'")).fetchone()
        assert row is not None and row[0] == "[]"

        # Idempotent re-run is a true no-op when column is already NOT NULL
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

    # Verify JSON column deserialization returns Python list [] at revision w5e6f7a8b9c0
    recipe_steps_tbl = sa.table(
        "recipe_steps",
        sa.column("id", sa.String),
        sa.column("step_ingredients", sa.JSON),
    )
    with engine.connect() as conn:
        value = conn.scalar(
            sa.select(recipe_steps_tbl.c.step_ingredients).where(recipe_steps_tbl.c.id == "step-1")
        )
        assert value == []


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

        # AI draft model accepts nullable note and step_ingredients without throwing schema errors
        nullable_step = RecipeStepDraftModel(
            title="收尾",
            text="装盘。",
            icon="plate",
            step_ingredients=[{"ingredient_name": "番茄", "quantity": None, "unit": None, "note": None}],
        )
        self.assertIsNotNone(nullable_step.step_ingredients)
        null_list_step = RecipeStepDraftModel(title="静置", text="静置 1 分钟。", step_ingredients=None)
        self.assertIsNone(null_list_step.step_ingredients)

        # AI update preserves existing step_ingredients (including partial quantity) on same-servings proposal,
        # honors explicit empty list [] to clear, and drops stale absolute quantities when servings change.
        same_servings_update = {
            "draftType": "recipe",
            "schemaVersion": "recipe_operation.v1",
            "action": "update",
            "targetId": recipe_id,
            "expectedRowVersion": fetched["row_version"],
            "payload": {
                "title": "AI 番茄炒蛋（微调）",
                "servings": 2,
                "prep_minutes": 14,
                "difficulty": "easy",
                "ingredient_items": [
                    {"ingredient_id": self.tomato.id, "ingredient_name": "番茄", "quantity": 2, "unit": "个", "note": ""},
                    {"ingredient_id": self.egg.id, "ingredient_name": "鸡蛋", "quantity": 3, "unit": "个", "note": ""},
                ],
                "steps": [
                    {"title": "切配", "text": "番茄切块，鸡蛋打散。", "icon": "tomato"},
                    {"title": "炒蛋", "text": "热油滑炒鸡蛋盛出。", "icon": "pan", "step_ingredients": []},
                    {"title": "合炒装盘", "text": "炒出番茄汁后回锅鸡蛋拌匀装盘。", "icon": "plate", "step_ingredients": None},
                ],
                "tips": "少盐提鲜。",
                "scene_tags": ["家常菜"],
            },
        }
        with self.SessionLocal() as db:
            normalized_same = normalize_recipe_draft_for_tools(
                db, family_id=self.family.id, payload=same_servings_update, phase="proposal"
            )
            self.assertEqual(
                normalized_same["payload"]["steps"][0]["step_ingredients"],
                [
                    {"ingredient_name": "番茄", "quantity": None, "unit": "", "note": "切块"},
                    {"ingredient_name": "鸡蛋", "quantity": 3.0, "unit": "个", "note": ""},
                ],
            )
            self.assertEqual(normalized_same["payload"]["steps"][1]["step_ingredients"], [])
            self.assertEqual(
                normalized_same["payload"]["steps"][2]["step_ingredients"],
                [
                    {"ingredient_name": "番茄", "quantity": None, "unit": "", "note": ""},
                    {"ingredient_name": "鸡蛋", "quantity": None, "unit": "", "note": ""},
                ],
            )

            # When servings change on proposal, backfilled step_ingredients drop stale absolute quantities
            scaled_update = {
                **same_servings_update,
                "payload": {
                    **same_servings_update["payload"],
                    "servings": 4,
                    "ingredient_items": [
                        {"ingredient_id": self.tomato.id, "ingredient_name": "番茄", "quantity": 4, "unit": "个", "note": ""},
                        {"ingredient_id": self.egg.id, "ingredient_name": "鸡蛋", "quantity": 6, "unit": "个", "note": ""},
                    ],
                },
            }
            normalized_scaled = normalize_recipe_draft_for_tools(
                db, family_id=self.family.id, payload=scaled_update, phase="proposal"
            )
            self.assertEqual(
                normalized_scaled["payload"]["steps"][0]["step_ingredients"],
                [
                    {"ingredient_name": "番茄", "quantity": None, "unit": "", "note": "切块"},
                    {"ingredient_name": "鸡蛋", "quantity": None, "unit": "", "note": ""},
                ],
            )

            # Reordered + replaced steps never double-assign existing step_ingredients or resurrect removed ingredients
            reordered_update = {
                **same_servings_update,
                "payload": {
                    **same_servings_update["payload"],
                    "ingredient_items": [
                        {"ingredient_id": self.egg.id, "ingredient_name": "鸡蛋", "quantity": 3, "unit": "个", "note": ""},
                        {"ingredient_id": self.salt.id, "ingredient_name": "盐", "quantity": 2, "unit": "g", "note": ""},
                    ],
                    "steps": [
                        {"title": "腌制", "text": "鸡蛋加盐拌匀。", "icon": "bowl"},
                        {"title": "切配", "text": "打散鸡蛋备用。", "icon": "tomato"},
                        {"title": "合炒装盘", "text": "翻炒后装盘。", "icon": "plate"},
                    ],
                },
            }
            normalized_reordered = normalize_recipe_draft_for_tools(
                db, family_id=self.family.id, payload=reordered_update, phase="proposal"
            )
            # Brand-new step 0 ("腌制") must NOT steal old step 0 ("切配") because "切配" moved to index 1
            self.assertEqual(normalized_reordered["payload"]["steps"][0]["step_ingredients"], [])
            # Moved step 1 ("切配") keeps 鸡蛋 but drops removed ingredient 番茄
            self.assertEqual(
                normalized_reordered["payload"]["steps"][1]["step_ingredients"],
                [{"ingredient_name": "鸡蛋", "quantity": 3.0, "unit": "个", "note": ""}],
            )
            # Step 2 ("合炒装盘") also drops removed ingredient 番茄
            self.assertEqual(
                normalized_reordered["payload"]["steps"][2]["step_ingredients"],
                [{"ingredient_name": "鸡蛋", "quantity": None, "unit": "", "note": ""}],
            )

            # In phase="approval", omitted step_ingredients (e.g. user added a new step) MUST NOT be silently backfilled
            approval_update = {
                **same_servings_update,
                "payload": {
                    **same_servings_update["payload"],
                    "steps": [
                        {"title": "切配", "text": "新加步骤未选本步用料。", "icon": "tomato"},
                        {"title": "炒蛋", "text": "热油滑炒。", "icon": "pan"},
                        {"title": "合炒装盘", "text": "装盘。", "icon": "plate"},
                    ],
                },
            }
            normalized_approval = normalize_recipe_draft_for_tools(
                db, family_id=self.family.id, payload=approval_update, phase="approval"
            )
            self.assertEqual(normalized_approval["payload"]["steps"][0]["step_ingredients"], [])
            self.assertEqual(normalized_approval["payload"]["steps"][1]["step_ingredients"], [])
            self.assertEqual(normalized_approval["payload"]["steps"][2]["step_ingredients"], [])

        # Deferred changeset envelope validation strips whitespace and rejects blank step ingredient names
        with self.assertRaisesRegex(ValueError, "ingredient_name"):
            validate_draft_input_envelope(
                "recipe",
                {
                    "action": "create",
                    "payload": {
                        "title": "组合变更篮菜谱",
                        "servings": 2,
                        "prep_minutes": 10,
                        "difficulty": "easy",
                        "ingredient_items": [
                            {"ingredient_id": "$ref:ing_1", "ingredient_name": "鸡蛋", "quantity": 2, "unit": "个", "note": ""}
                        ],
                        "steps": [
                            {"title": "s1", "text": "步骤1", "step_ingredients": [{"ingredient_name": "   "}]},
                            {"title": "s2", "text": "步骤2"},
                            {"title": "s3", "text": "步骤3"},
                        ],
                        "tips": "",
                        "scene_tags": [],
                    },
                },
            )

    def test_step_ingredients_rejects_invalid_values_and_handles_underflow_and_cook_ssot(self) -> None:
        base_payload = {
            "title": "边界测试菜谱",
            "servings": 2,
            "prep_minutes": 10,
            "difficulty": "easy",
            "ingredient_items": [
                {"ingredient_id": self.egg.id, "ingredient_name": "鸡蛋", "quantity": 2, "unit": "个", "note": ""},
            ],
            "tips": "",
            "scene_tags": [],
            "media_ids": [],
        }

        # Reject Infinity, bool, <=0, whitespace-only name, and >24 items
        bad_steps_cases = [
            [{"title": "s", "text": "t", "step_ingredients": [{"ingredient_name": "鸡蛋", "quantity": True}]}],
            [{"title": "s", "text": "t", "step_ingredients": [{"ingredient_name": "鸡蛋", "quantity": 0}]}],
            [{"title": "s", "text": "t", "step_ingredients": [{"ingredient_name": "鸡蛋", "quantity": -2}]}],
            [{"title": "s", "text": "t", "step_ingredients": [{"ingredient_name": "   "}]}],
            [
                {
                    "title": "s",
                    "text": "t",
                    "step_ingredients": [{"ingredient_name": f"食材{i}"} for i in range(25)],
                }
            ],
        ]
        for bad_steps in bad_steps_cases:
            res = self.client.post("/api/recipes", json={**base_payload, "steps": bad_steps})
            self.assertEqual(res.status_code, 422, f"Expected 422 for {bad_steps}, got {res.status_code}: {res.text}")

        # Complex recipes with >12 ingredients, >8 steps, >60m slow-cook step, 6 key_points, and 24 step_ingredients
        # must pass AI draft SSOT validation cleanly without forcing premature compression.
        from app.services.ai_contracts.drafts.recipes import RecipeBaseDraftModel, RecipeInputDraftModel

        complex_payload = {
            "title": "复杂宴客硬菜",
            "servings": 16,
            "prep_minutes": 300,
            "difficulty": "hard",
            "ingredient_items": [
                {"ingredient_id": self.egg.id, "ingredient_name": f"配料{i}", "quantity": 1, "unit": "个", "note": ""}
                for i in range(20)
            ],
            "steps": [
                {
                    "title": f"工序{i + 1}",
                    "text": f"执行第 {i + 1} 步，慢炖 150 分钟至软烂。",
                    "icon": "timer" if i == 0 else "pan",
                    "estimated_minutes": 150 if i == 0 else 10,
                    "key_points": [f"要点{k}" for k in range(1, 7)],
                    "step_ingredients": [{"ingredient_name": f"配料{j}"} for j in range(24)] if i == 0 else [],
                }
                for i in range(12)
            ],
            "tips": "慢火久炖更入味。",
            "scene_tags": ["宴客菜", "家常菜", "下饭菜", "慢炖", "年夜菜", "硬菜", "备餐"],
        }
        parsed_base = RecipeBaseDraftModel.model_validate(complex_payload)
        self.assertEqual(len(parsed_base.ingredient_items), 20)
        self.assertEqual(len(parsed_base.steps), 12)
        self.assertEqual(parsed_base.steps[0].estimated_minutes, 150)
        self.assertEqual(len(parsed_base.steps[0].key_points), 6)
        self.assertEqual(len(parsed_base.steps[0].step_ingredients or []), 24)
        parsed_input = RecipeInputDraftModel.model_validate({"action": "create", "payload": complex_payload})
        self.assertEqual(len(parsed_input.payload.ingredient_items or []), 20)
        self.assertEqual(len(parsed_input.payload.steps or []), 12)

        # Raw RFC 8259 JSON with 1e309 (Infinity) must be rejected cleanly with 422 instead of 500
        inf_res = self.client.post(
            "/api/recipes",
            content=(
                '{"title":"无穷数测试","servings":2,"prep_minutes":10,"difficulty":"easy",'
                f'"ingredient_items":[{{"ingredient_id":"{self.egg.id}","ingredient_name":"鸡蛋","quantity":2,"unit":"个","note":""}}],'
                '"steps":[{"title":"s","text":"t","step_ingredients":[{"ingredient_name":"鸡蛋","quantity":1e309}]}],'
                '"tips":"","scene_tags":[],"media_ids":[]}'
            ),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(inf_res.status_code, 422, inf_res.text)

        # Tiny positive quantity that rounds to 0.0 at 4 decimals coerces to None so PATCH roundtrip succeeds
        tiny_res = self.client.post(
            "/api/recipes",
            json={
                **base_payload,
                "steps": [
                    {
                        "title": "炒蛋",
                        "text": "炒鸡蛋。",
                        "step_ingredients": [
                            {"ingredient_name": "鸡蛋", "quantity": 0.00001, "unit": "个", "note": "极少量"},
                            {"ingredient_name": "鸡蛋", "quantity": 99, "unit": "个", "note": "夸张引导量不影响库存"},
                        ],
                    }
                ],
            },
        )
        self.assertEqual(tiny_res.status_code, 201, tiny_res.text)
        created = tiny_res.json()
        self.assertIsNone(created["steps"][0]["step_ingredients"][0]["quantity"])

        # Roundtrip PATCH succeeds without 422
        patch_res = self.client.patch(
            f"/api/recipes/{created['id']}",
            json={
                **base_payload,
                "steps": created["steps"],
                "expected_row_version": created["row_version"],
            },
        )
        self.assertEqual(patch_res.status_code, 200, patch_res.text)

        # Real POST /cook deducts ONLY from recipe.ingredient_items (2 eggs), ignoring step_ingredients (99 eggs)
        inv_res = self.client.post(
            "/api/inventory",
            json={
                "ingredient_id": self.egg.id,
                "quantity": 10,
                "unit": "个",
                "storage_location": "冷藏",
                "status": "fresh",
                "purchase_date": "2026-06-01",
            },
        )
        self.assertEqual(inv_res.status_code, 201, inv_res.text)
        inv_id = inv_res.json()["id"]

        cook_res = self.client.post(
            f"/api/recipes/{created['id']}/cook",
            json={"servings": 2, "meal_type": "dinner", "completion_request_id": "cook-ssot-req-1"},
        )
        self.assertEqual(cook_res.status_code, 200, cook_res.text)
        inv_list = self.client.get("/api/inventory").json()
        egg_batch = next(item for item in inv_list if item["id"] == inv_id)
        self.assertEqual(float(egg_batch["remaining_quantity"]), 8.0)

        # Serializer resilience against malformed legacy JSON payloads
        self.assertEqual(_serialize_step_ingredients("not-a-list"), [])
        self.assertEqual(
            _serialize_step_ingredients(
                [
                    "bad-entry",
                    {"ingredient_name": "   "},
                    {"ingredient_name": "盐", "quantity": "适量", "unit": "", "note": ""},
                    {"ingredient_name": "糖", "quantity": True, "unit": "g", "note": ""},
                    {"ingredient_name": "油", "quantity": float("inf"), "unit": "ml", "note": ""},
                    {"ingredient_name": "醋", "quantity": 1.5, "unit": "勺", "note": "沿锅边"},
                ]
            ),
            [
                {"ingredient_name": "盐", "quantity": None, "unit": "", "note": ""},
                {"ingredient_name": "糖", "quantity": None, "unit": "g", "note": ""},
                {"ingredient_name": "油", "quantity": None, "unit": "ml", "note": ""},
                {"ingredient_name": "醋", "quantity": 1.5, "unit": "勺", "note": "沿锅边"},
            ],
        )
