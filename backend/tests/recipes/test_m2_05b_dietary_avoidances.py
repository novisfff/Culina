from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from fastapi import Depends
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.tools.base import ToolContext, ToolResult
from app.ai.tools.catalog.family_context import execute_family_read_context
from app.ai.tools.catalog.meal_ideas import execute_propose_meal_idea
from app.ai.tools.catalog.meal_plan import meal_plan_recommend_today
from app.services.dietary_avoidances import (
    collect_effective_family_dietary_context,
    food_matches_avoidances,
    ingredient_matches_avoidances,
    match_avoidance_terms,
    recipe_matches_avoidances,
)
from app.core.deps import get_current_auth
from app.core.enums import (
    FoodType,
    IngredientExpiryMode,
    InventoryStatus,
    MembershipStatus,
    UserRole,
)
from app.db.session import get_db
from app.main import app
from app.models.domain import (
    Base,
    Family,
    Food,
    Ingredient,
    InventoryItem,
    Membership,
    Recipe,
    RecipeIngredient,
    User,
)
from app.services.dietary_avoidances import collect_effective_family_dietary_context


@dataclass(frozen=True)
class DietaryTestContext:
    client: TestClient
    SessionLocal: sessionmaker[Session]
    family_id: str
    owner_id: str
    active_member_id: str
    disabled_member_id: str
    removed_member_id: str
    use_auth: object


@pytest.fixture()
def dietary_ctx() -> Iterator[DietaryTestContext]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    with SessionLocal() as db:
        family = Family(
            id="fam-diet",
            name="饮食家庭",
            motto="",
            location="上海",
            food_preferences=["清淡"],
            food_avoidances=["花生"],
            created_by="u-owner",
            updated_by="u-owner",
        )
        owner = User(id="u-owner", username="diet_owner", display_name="主理人", avatar_seed="主", is_active=True)
        active_m = User(id="u-active", username="diet_active", display_name="活跃成员", avatar_seed="活", is_active=True)
        disabled_m = User(id="u-disabled", username="diet_disabled", display_name="停用成员", avatar_seed="停", is_active=True)
        removed_m = User(id="u-removed", username="diet_removed", display_name="移除成员", avatar_seed="移", is_active=True)

        m_owner = Membership(
            id="m-owner",
            family_id=family.id,
            user_id=owner.id,
            role=UserRole.OWNER,
            status=MembershipStatus.ACTIVE,
            food_preferences=["少油"],
            food_avoidances=[],
        )
        m_active = Membership(
            id="m-active",
            family_id=family.id,
            user_id=active_m.id,
            role=UserRole.MEMBER,
            status=MembershipStatus.ACTIVE,
            food_preferences=["喝汤"],
            food_avoidances=["香菜"],
        )
        m_disabled = Membership(
            id="m-disabled",
            family_id=family.id,
            user_id=disabled_m.id,
            role=UserRole.MEMBER,
            status=MembershipStatus.DISABLED,
            food_preferences=["重辣"],
            food_avoidances=["西红柿"],
        )
        m_removed = Membership(
            id="m-removed",
            family_id=family.id,
            user_id=removed_m.id,
            role=UserRole.MEMBER,
            status=MembershipStatus.REMOVED,
            food_preferences=["甜口"],
            food_avoidances=["鸡蛋"],
        )

        ing_peanut = Ingredient(
            id="ing-peanut",
            family_id=family.id,
            name="花生米",
            category="坚果",
            default_unit="克",
            unit_conversions=[],
            default_storage="常温",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=owner.id,
            updated_by=owner.id,
        )
        ing_cilantro = Ingredient(
            id="ing-cilantro",
            family_id=family.id,
            name="香菜",
            category="蔬菜",
            default_unit="把",
            unit_conversions=[],
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=owner.id,
            updated_by=owner.id,
        )
        ing_tomato = Ingredient(
            id="ing-tomato",
            family_id=family.id,
            name="西红柿",
            category="蔬菜",
            default_unit="个",
            unit_conversions=[],
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=owner.id,
            updated_by=owner.id,
        )
        ing_egg = Ingredient(
            id="ing-egg",
            family_id=family.id,
            name="鸡蛋",
            category="蛋奶",
            default_unit="个",
            unit_conversions=[],
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
            created_by=owner.id,
            updated_by=owner.id,
        )

        # Recipes: one with cilantro (active member avoidance), one safe tomato+egg (only disabled/removed avoid)
        recipe_cilantro = Recipe(
            id="rec-cilantro",
            family_id=family.id,
            title="清拌牛肉",
            servings=2,
            prep_minutes=15,
            difficulty="easy",
            tips="",
            scene_tags=["晚餐"],
            created_by=owner.id,
            updated_by=owner.id,
        )
        recipe_safe = Recipe(
            id="rec-safe",
            family_id=family.id,
            title="西红柿炒鸡蛋",
            servings=2,
            prep_minutes=10,
            difficulty="easy",
            tips="",
            scene_tags=["晚餐"],
            created_by=owner.id,
            updated_by=owner.id,
        )
        rec_ing_1 = RecipeIngredient(
            id="ri-1",
            recipe_id=recipe_cilantro.id,
            ingredient_id=ing_cilantro.id,
            ingredient_name="香菜",
            quantity=Decimal("1"),
            unit="把",
            note="",
            sort_order=0,
        )
        rec_ing_2 = RecipeIngredient(
            id="ri-2",
            recipe_id=recipe_safe.id,
            ingredient_id=ing_tomato.id,
            ingredient_name="西红柿",
            quantity=Decimal("2"),
            unit="个",
            note="",
            sort_order=0,
        )
        rec_ing_3 = RecipeIngredient(
            id="ri-3",
            recipe_id=recipe_safe.id,
            ingredient_id=ing_egg.id,
            ingredient_name="鸡蛋",
            quantity=Decimal("3"),
            unit="个",
            note="",
            sort_order=1,
        )

        # Foods: peanut food (family avoidance), cilantro recipe food (active member avoidance), safe tomato egg food
        food_peanut = Food(
            id="food-peanut",
            family_id=family.id,
            name="宫保鸡丁",
            category="家常菜",
            type=FoodType.SELF_MADE.value,
            scene_tags=["晚餐"],
            flavor_tags=["花生"],
            notes="",
            created_by=owner.id,
            updated_by=owner.id,
        )
        food_cilantro_recipe = Food(
            id="food-cilantro",
            family_id=family.id,
            name="清拌牛肉",
            category="家常菜",
            type=FoodType.SELF_MADE.value,
            recipe_id=recipe_cilantro.id,
            scene_tags=["晚餐"],
            flavor_tags=[],
            notes="",
            created_by=owner.id,
            updated_by=owner.id,
        )
        food_safe = Food(
            id="food-safe",
            family_id=family.id,
            name="西红柿炒鸡蛋",
            category="家常菜",
            type=FoodType.SELF_MADE.value,
            recipe_id=recipe_safe.id,
            scene_tags=["晚餐"],
            flavor_tags=[],
            notes="",
            created_by=owner.id,
            updated_by=owner.id,
        )

        today = date.today()
        inv_items = [
            InventoryItem(
                id="inv-cilantro",
                family_id=family.id,
                ingredient_id=ing_cilantro.id,
                quantity=Decimal("2"),
                consumed_quantity=Decimal("0"),
                unit="把",
                status=InventoryStatus.FRESH,
                purchase_date=today,
                expiry_date=today + timedelta(days=2),
                storage_location="冷藏",
                notes="",
                low_stock_threshold=Decimal("0"),
                created_by=owner.id,
                updated_by=owner.id,
            ),
            InventoryItem(
                id="inv-tomato",
                family_id=family.id,
                ingredient_id=ing_tomato.id,
                quantity=Decimal("4"),
                consumed_quantity=Decimal("0"),
                unit="个",
                status=InventoryStatus.FRESH,
                purchase_date=today,
                expiry_date=today + timedelta(days=3),
                storage_location="冷藏",
                notes="",
                low_stock_threshold=Decimal("0"),
                created_by=owner.id,
                updated_by=owner.id,
            ),
            InventoryItem(
                id="inv-egg",
                family_id=family.id,
                ingredient_id=ing_egg.id,
                quantity=Decimal("6"),
                consumed_quantity=Decimal("0"),
                unit="个",
                status=InventoryStatus.FRESH,
                purchase_date=today,
                expiry_date=today + timedelta(days=5),
                storage_location="冷藏",
                notes="",
                low_stock_threshold=Decimal("0"),
                created_by=owner.id,
                updated_by=owner.id,
            ),
        ]

        db.add_all(
            [
                family,
                owner,
                active_m,
                disabled_m,
                removed_m,
                m_owner,
                m_active,
                m_disabled,
                m_removed,
                ing_peanut,
                ing_cilantro,
                ing_tomato,
                ing_egg,
                recipe_cilantro,
                recipe_safe,
                rec_ing_1,
                rec_ing_2,
                rec_ing_3,
                food_peanut,
                food_cilantro_recipe,
                food_safe,
                *inv_items,
            ]
        )
        db.commit()

    def override_db() -> Iterator[Session]:
        with SessionLocal() as db:
            yield db

    app.dependency_overrides[get_db] = override_db

    def use_auth(user_id: str, membership_id: str) -> None:
        def override_auth(db: Session = Depends(get_db)) -> tuple[User, Membership]:
            user = db.get(User, user_id)
            membership = db.get(Membership, membership_id)
            assert user is not None and membership is not None
            return user, membership

        app.dependency_overrides[get_current_auth] = override_auth

    use_auth("u-owner", "m-owner")

    try:
        yield DietaryTestContext(
            client=TestClient(app),
            SessionLocal=SessionLocal,
            family_id="fam-diet",
            owner_id="u-owner",
            active_member_id="u-active",
            disabled_member_id="u-disabled",
            removed_member_id="u-removed",
            use_auth=use_auth,
        )
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_effective_dietary_context_merges_family_and_active_members_only(
    dietary_ctx: DietaryTestContext,
) -> None:
    with dietary_ctx.SessionLocal() as db:
        preferences, avoidances = collect_effective_family_dietary_context(
            db,
            family_id=dietary_ctx.family_id,
        )

    assert avoidances == ("花生", "香菜")
    assert "西红柿" not in avoidances
    assert "鸡蛋" not in avoidances
    assert preferences == ("清淡", "少油", "喝汤")
    assert "重辣" not in preferences
    assert "甜口" not in preferences


def test_food_recommendations_and_recipe_discovery_exclude_active_member_avoidances(
    dietary_ctx: DietaryTestContext,
) -> None:
    food_recs = dietary_ctx.client.get("/api/foods/recommendations")
    assert food_recs.status_code == 200, food_recs.text
    recommended_food_ids = [item["food"]["id"] for item in food_recs.json()["items"]]
    assert "food-safe" in recommended_food_ids
    assert "food-peanut" not in recommended_food_ids
    assert "food-cilantro" not in recommended_food_ids

    recipe_disc = dietary_ctx.client.get("/api/recipes/discovery")
    assert recipe_disc.status_code == 200, recipe_disc.text
    disc_body = recipe_disc.json()
    for bucket in ("recommended", "ready", "quick", "missing"):
        bucket_ids = set(disc_body[bucket]["recipe_ids"])
        assert "rec-cilantro" not in bucket_ids
    assert "rec-safe" in disc_body["ready"]["recipe_ids"]


def test_profile_and_member_dietary_updates_persist_and_affect_recommendations(
    dietary_ctx: DietaryTestContext,
) -> None:
    # Active member updates their own profile dietary fields via PATCH /api/auth/me
    dietary_ctx.use_auth(dietary_ctx.active_member_id, "m-active")
    resp = dietary_ctx.client.patch(
        "/api/auth/me",
        json={
            "display_name": "活跃成员",
            "food_preferences": ["喝汤", "蒸菜"],
            "food_avoidances": ["香菜", "西红柿"],
        },
    )
    assert resp.status_code == 200, resp.text

    # Now 西红柿炒鸡蛋 should also be excluded from recommendations
    recs = dietary_ctx.client.get("/api/foods/recommendations").json()["items"]
    assert all(item["food"]["id"] != "food-safe" for item in recs)

    # Owner clears active member's 西红柿 avoidance via PATCH /api/members/{id}
    dietary_ctx.use_auth(dietary_ctx.owner_id, "m-owner")
    owner_patch = dietary_ctx.client.patch(
        f"/api/members/{dietary_ctx.active_member_id}",
        json={
            "display_name": "活跃成员",
            "food_preferences": ["喝汤"],
            "food_avoidances": ["香菜"],
        },
    )
    assert owner_patch.status_code == 200, owner_patch.text
    assert owner_patch.json()["food_avoidances"] == ["香菜"]

    recs_after = dietary_ctx.client.get("/api/foods/recommendations").json()["items"]
    assert any(item["food"]["id"] == "food-safe" for item in recs_after)


def test_ai_family_context_and_meal_ideas_respect_effective_member_avoidances(
    dietary_ctx: DietaryTestContext,
) -> None:
    with dietary_ctx.SessionLocal() as db:
        tool_ctx = ToolContext(
            db=db,
            family_id=dietary_ctx.family_id,
            user_id=dietary_ctx.owner_id,
            conversation_id="conv-diet-1",
            run_id="run-diet-1",
            tool_results=[
                ToolResult(
                    name="food.search",
                    input={"query": "晚餐"},
                    permission="read",
                    side_effect="read",
                    output={"count": 0},
                ),
                ToolResult(
                    name="recipe.search",
                    input={"query": "晚餐"},
                    permission="read",
                    side_effect="read",
                    output={"count": 0},
                ),
            ],
        )

        context_res = execute_family_read_context(tool_ctx, {})
        assert context_res["avoidances"] == ["花生", "香菜"]
        assert "西红柿" not in context_res["avoidances"]
        assert "鸡蛋" not in context_res["avoidances"]
        assert context_res["preferences"] == ["清淡", "少油", "喝汤"]
        assert len(context_res["members"]) == 2

        # meal_plan.propose_from_inventory rejects conflicting active member avoidance ingredient
        with pytest.raises(ValueError, match="dietary_avoidance_conflict"):
            execute_propose_meal_idea(
                tool_ctx,
                {
                    "title": "清拌牛肉",
                    "ingredientIds": ["ing-cilantro"],
                    "reason": "消耗冰箱库存",
                },
            )

        # Title matching family avoidance is also rejected
        with pytest.raises(ValueError, match="dietary_avoidance_conflict"):
            execute_propose_meal_idea(
                tool_ctx,
                {
                    "title": "花生炒蛋",
                    "ingredientIds": ["ing-egg"],
                    "reason": "家常快手菜",
                },
            )

        # Positive mention in reason is rejected
        with pytest.raises(ValueError, match="dietary_avoidance_conflict"):
            execute_propose_meal_idea(
                tool_ctx,
                {
                    "title": "家常炒蛋",
                    "ingredientIds": ["ing-tomato", "ing-egg"],
                    "reason": "出锅撒一点香菜更香",
                },
            )

        # Safe ingredients with negated avoidance note ("不放香菜、无花生") succeed
        accepted = execute_propose_meal_idea(
            tool_ctx,
            {
                "title": "西红柿炒鸡蛋",
                "ingredientIds": ["ing-tomato", "ing-egg"],
                "reason": "已避开花生并全程不放香菜，使用现有新鲜食材",
                "preparationSummary": "无花生、不放香菜，小火翻炒",
            },
        )
        assert accepted["card"]["type"] == "meal_idea_proposal"
        assert accepted["card"]["title"] == "西红柿炒鸡蛋"

        # meal_plan.recommend_today filters out avoided items and keeps safe ones
        rec_card = meal_plan_recommend_today(
            tool_ctx,
            {
                "recommendations": [
                    {"foodId": "food-peanut", "reason": "经典下饭菜"},
                    {"recipeId": "rec-cilantro", "reason": "清爽拌菜"},
                    {"foodId": "food-safe", "recipeId": "rec-safe", "reason": "快手家常且不放香菜"},
                ]
            },
        )
        rec_ids = [item["entityId"] for item in rec_card["card"]["data"]["recommendations"]]
        assert rec_ids == ["food-safe"]

        # When every candidate conflicts with effective avoidances (including model-authored evidence), fail closed
        with pytest.raises(ValueError, match="dietary_avoidance_conflict"):
            meal_plan_recommend_today(
                tool_ctx,
                {
                    "recommendations": [
                        {"foodId": "food-peanut", "reason": "经典下饭菜"},
                        {"recipeId": "rec-cilantro", "reason": "清爽拌菜"},
                        {
                            "foodId": "food-safe",
                            "recipeId": "rec-safe",
                            "reason": "家常菜",
                            "evidence": [{"type": "inventory", "label": "搭配花生碎"}],
                        },
                    ]
                },
            )


def test_dietary_avoidance_word_boundaries_negation_and_ingredient_note_consistency(
    dietary_ctx: DietaryTestContext,
) -> None:
    # ASCII word boundary prevents false positives on eggplant / coconut
    assert match_avoidance_terms(["roasted eggplant with coconut milk"], ["egg", "nut"]) == []
    assert match_avoidance_terms(["scrambled eggs with peanut butter"], ["egg", "peanut"]) == ["egg", "peanut"]

    # Negation stripping prevents false positives (including coordinated lists) while catching positive mentions
    assert match_avoidance_terms(["不放香菜，无花生，peanut-free"], ["香菜", "花生", "peanut"], respect_negation=True) == []
    assert match_avoidance_terms(["不放香菜和花生"], ["香菜", "花生"], respect_negation=True) == []
    assert match_avoidance_terms(["不放香菜，但撒一点花生碎"], ["香菜", "花生"], respect_negation=True) == ["花生"]

    # Culinary prep verbs removing parts ("去虾线", "去花生皮", "去鱼鳞", "去蛋壳") must NOT bypass avoidances
    assert match_avoidance_terms(["去虾线、清洗后爆炒"], ["虾"], respect_negation=True) == ["虾"]
    assert match_avoidance_terms(["去掉虾线，爆炒"], ["虾"], respect_negation=True) == ["虾"]
    assert match_avoidance_terms(["去花生皮后小火炒香"], ["花生"], respect_negation=True) == ["花生"]
    assert match_avoidance_terms(["去鱼鳞后清蒸"], ["鱼"], respect_negation=True) == ["鱼"]
    assert match_avoidance_terms(["去蛋壳打散"], ["蛋"], respect_negation=True) == ["蛋"]

    # Ingredient note avoidance is consistently detected across ingredient, linked food, and recipe
    with dietary_ctx.SessionLocal() as db:
        ing = Ingredient(
            id="ing-sauce-note",
            family_id=dietary_ctx.family_id,
            name="拌面酱",
            category="调味品",
            default_unit="勺",
            unit_conversions=[],
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="配料含少量花生酱",
            created_by=dietary_ctx.owner_id,
            updated_by=dietary_ctx.owner_id,
        )
        food = Food(
            id="food-linked-note",
            family_id=dietary_ctx.family_id,
            name="葱油拌面",
            category="主食",
            type=FoodType.SELF_MADE.value,
            linked_ingredient_id=ing.id,
            created_by=dietary_ctx.owner_id,
            updated_by=dietary_ctx.owner_id,
        )
        recipe = Recipe(
            id="rec-linked-note",
            family_id=dietary_ctx.family_id,
            title="家常拌面",
            servings=1,
            prep_minutes=10,
            difficulty="easy",
            tips="",
            scene_tags=["午餐"],
            created_by=dietary_ctx.owner_id,
            updated_by=dietary_ctx.owner_id,
        )
        recipe.ingredient_items = [
            RecipeIngredient(
                id="ri-sauce-note",
                recipe_id=recipe.id,
                ingredient_id=ing.id,
                ingredient_name="拌面酱",
                quantity=Decimal("1"),
                unit="勺",
                note="",
                sort_order=0,
            )
        ]
        lookup = {ing.id: ing}
        assert ingredient_matches_avoidances(ing, ["花生"]) == ["花生"]
        assert food_matches_avoidances(food, ["花生"], ingredient_lookup=lookup) == ["花生"]
        assert recipe_matches_avoidances(recipe, ["花生"], ingredient_lookup=lookup) == ["花生"]
