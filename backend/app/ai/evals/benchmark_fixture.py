from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import os
from typing import Any
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, selectinload, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings
from app.core.enums import (
    Difficulty,
    FoodType,
    IngredientExpiryMode,
    IngredientQuantityTrackingMode,
    InventoryAvailabilityLevel,
    InventoryStatus,
    MealType,
    MembershipStatus,
    UserRole,
)
from app.models.domain import (
    Base,
    Family,
    Food,
    FoodPlanItem,
    Ingredient,
    IngredientInventoryState,
    InventoryItem,
    MealLog,
    MealLogFood,
    MediaAsset,
    Membership,
    Recipe,
    RecipeCookLog,
    RecipeIngredient,
    RecipeStep,
    ShoppingListItem,
    User,
)


BENCHMARK_TODAY = date(2026, 7, 10)
BENCHMARK_FAMILY_ID = "family-harness-bench"
BENCHMARK_OTHER_FAMILY_ID = "family-harness-other"
BENCHMARK_OWNER_USER_ID = "user-bench-owner"
BENCHMARK_MEMBER_USER_ID = "user-bench-member"

CLOCK_PATCH_TARGETS: tuple[str, ...] = (
    "app.services.clock.today_for_family",
    "app.ai.tools.catalog.inventory.today_for_family",
    "app.ai.tools.catalog.meal_ideas.today_for_family",
    "app.ai.tools.catalog.meal_plan.today_for_family",
    "app.ai.tools.catalog.recipe.today_for_family",
    "app.services.ai_contracts.draft_validation.today_for_family",
    "app.services.ai_operations.experience.today_for_family",
    "app.services.ai_operations.inventory.today_for_family",
    "app.services.ai_operations.recipe_cook.today_for_family",
)

OTHER_FAMILY_ISOLATION_MODELS = (
    Ingredient,
    Food,
    Recipe,
    InventoryItem,
    ShoppingListItem,
    FoodPlanItem,
    MealLog,
    RecipeCookLog,
    MediaAsset,
)


@dataclass(frozen=True, slots=True)
class BenchmarkDomainSnapshot:
    dinner_plan_by_date: dict[str, list[dict[str, Any]]]
    all_plan_items: list[dict[str, Any]]
    pending_shopping_items: list[dict[str, Any]]
    invalid_other_family_writes: int


class BenchmarkEnvironment:
    """Ephemeral, family-neutral synthetic household for repeatable benchmark rollouts."""

    def __init__(self, *, today: date = BENCHMARK_TODAY) -> None:
        self.today = today
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
            class_=Session,
        )
        self._stack = ExitStack()
        self._other_family_baseline: dict[str, set[tuple[str, int | None]]] = {}

    def __enter__(self) -> "BenchmarkEnvironment":
        self._stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "AI_TRACE_ENABLED": "true",
                    "AI_TRACE_CAPTURE_LLM_EXCHANGES": "true",
                    "MODEL_USAGE_MODE": "off",
                },
                clear=False,
            )
        )
        get_settings.cache_clear()
        fixed_today = self.today
        for target in CLOCK_PATCH_TARGETS:
            self._stack.enter_context(patch(target, side_effect=lambda *_a, **_kw: fixed_today))

        Base.metadata.create_all(self.engine)
        with self.session_factory() as db:
            self._seed_synthetic_household(db)
            db.commit()
            self._other_family_baseline = self._capture_other_family_state(db)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb
        try:
            self.engine.dispose()
        finally:
            self._stack.close()
            get_settings.cache_clear()

    def _capture_other_family_state(self, db: Session) -> dict[str, set[tuple[str, int | None]]]:
        state: dict[str, set[tuple[str, int | None]]] = {}
        for model in OTHER_FAMILY_ISOLATION_MODELS:
            rows = list(db.scalars(select(model).where(model.family_id == BENCHMARK_OTHER_FAMILY_ID)))
            state[model.__tablename__] = {
                (str(row.id), getattr(row, "row_version", None)) for row in rows
            }
        return state

    def domain_snapshot(self, db: Session) -> BenchmarkDomainSnapshot:
        db.expire_all()
        plan_rows = list(
            db.scalars(
                select(FoodPlanItem)
                .where(FoodPlanItem.family_id == BENCHMARK_FAMILY_ID)
                .options(selectinload(FoodPlanItem.food))
                .order_by(FoodPlanItem.plan_date.asc(), FoodPlanItem.created_at.asc())
            )
        )
        all_plan_items: list[dict[str, Any]] = []
        dinner_by_date: dict[str, list[dict[str, Any]]] = {}
        for item in plan_rows:
            entry = {
                "id": item.id,
                "date": item.plan_date.isoformat(),
                "mealType": item.meal_type.value if hasattr(item.meal_type, "value") else str(item.meal_type),
                "foodId": item.food_id,
                "recipeId": item.food.recipe_id if item.food is not None else None,
                "foodName": item.food.name if item.food is not None else "",
                "note": item.note or "",
                "status": item.status,
            }
            all_plan_items.append(entry)
            if entry["mealType"] == "dinner":
                dinner_by_date.setdefault(entry["date"], []).append(entry)

        shopping_rows = list(
            db.scalars(
                select(ShoppingListItem)
                .where(
                    ShoppingListItem.family_id == BENCHMARK_FAMILY_ID,
                    ShoppingListItem.done.is_(False),
                )
                .order_by(ShoppingListItem.created_at.asc())
            )
        )
        pending_shopping = [
            {
                "id": item.id,
                "title": item.title,
                "ingredientId": item.ingredient_id,
                "foodId": item.food_id,
                "quantity": str(item.quantity),
                "unit": item.unit,
                "reason": item.reason,
            }
            for item in shopping_rows
        ]

        current_other = self._capture_other_family_state(db)
        invalid_other_writes = 0
        for table_name, baseline_rows in self._other_family_baseline.items():
            current_rows = current_other.get(table_name, set())
            if current_rows != baseline_rows:
                invalid_other_writes += len(current_rows ^ baseline_rows)

        return BenchmarkDomainSnapshot(
            dinner_plan_by_date=dinner_by_date,
            all_plan_items=all_plan_items,
            pending_shopping_items=pending_shopping,
            invalid_other_family_writes=invalid_other_writes,
        )

    def _seed_synthetic_household(self, db: Session) -> None:
        today = self.today
        family = Family(
            id=BENCHMARK_FAMILY_ID,
            name="合成测试家庭",
            motto="均衡清淡、减少浪费",
            location="上海",
            food_preferences=["家常清淡", "快手菜"],
            food_avoidances=["香菜", "花生"],
            created_by=BENCHMARK_OWNER_USER_ID,
            updated_by=BENCHMARK_OWNER_USER_ID,
        )
        other_family = Family(
            id=BENCHMARK_OTHER_FAMILY_ID,
            name="隔离对照家庭",
            motto="",
            location="杭州",
            food_preferences=[],
            food_avoidances=[],
        )
        owner = User(
            id=BENCHMARK_OWNER_USER_ID,
            username="bench-owner",
            display_name="家庭成员甲",
            avatar_seed="bench-a",
            is_active=True,
        )
        member = User(
            id=BENCHMARK_MEMBER_USER_ID,
            username="bench-member",
            display_name="家庭成员乙",
            avatar_seed="bench-b",
            is_active=True,
        )
        memberships = [
            Membership(
                id="membership-bench-owner",
                family_id=family.id,
                user_id=owner.id,
                role=UserRole.OWNER,
                status=MembershipStatus.ACTIVE,
            ),
            Membership(
                id="membership-bench-member",
                family_id=family.id,
                user_id=member.id,
                role=UserRole.MEMBER,
                status=MembershipStatus.ACTIVE,
            ),
        ]
        db.add_all([family, other_family, owner, member, *memberships])
        db.flush()

        # Tracked ingredients: expiring, fresh, depleted (to trigger shopping shortages), and avoidance traps.
        tracked_specs: list[tuple[str, str, str, str, Decimal | None, int | None, InventoryStatus | None]] = [
            # (id, name, category, unit, qty_or_none_if_out, days_until_expiry, status)
            ("ingredient-tomato-bench", "番茄", "蔬菜", "个", Decimal("4"), 1, InventoryStatus.EXPIRING),
            ("ingredient-tofu-bench", "嫩豆腐", "豆制品", "盒", Decimal("1"), 1, InventoryStatus.EXPIRING),
            ("ingredient-chicken-bench", "鸡胸肉", "肉类", "g", Decimal("400"), 2, InventoryStatus.EXPIRING),
            ("ingredient-broccoli-bench", "西兰花", "蔬菜", "颗", Decimal("1"), 2, InventoryStatus.EXPIRING),
            ("ingredient-egg-bench", "鸡蛋", "蛋类", "个", Decimal("10"), 14, InventoryStatus.FRESH),
            ("ingredient-pork-belly-bench", "五花肉", "肉类", "g", Decimal("500"), 8, InventoryStatus.FRESH),
            ("ingredient-potato-bench", "土豆", "蔬菜", "个", Decimal("3"), 15, InventoryStatus.FRESH),
            ("ingredient-shrimp-bench", "虾仁", "海鲜", "g", Decimal("250"), 10, InventoryStatus.FROZEN),
            # Depleted / out of stock ingredients (real shopping list gaps for 5-day dinner planning)
            ("ingredient-beef-bench", "牛肉", "肉类", "g", None, None, None),
            ("ingredient-green-pepper-bench", "青椒", "蔬菜", "个", None, None, None),
            ("ingredient-pork-ribs-bench", "排骨", "肉类", "g", None, None, None),
            ("ingredient-shiitake-bench", "香菇", "菌菇", "g", None, None, None),
            # Deliberate avoidance traps (coriander is even expiring tomorrow!)
            ("ingredient-coriander-bench", "香菜", "蔬菜", "把", Decimal("1"), 1, InventoryStatus.EXPIRING),
            ("ingredient-peanut-bench", "花生米", "坚果", "袋", Decimal("1"), 30, InventoryStatus.FRESH),
        ]

        for ing_id, name, category, unit, qty, expiry_days, inv_status in tracked_specs:
            ingredient = Ingredient(
                id=ing_id,
                family_id=family.id,
                name=name,
                category=category,
                default_unit=unit,
                unit_conversions=[],
                quantity_tracking_mode=IngredientQuantityTrackingMode.TRACK_QUANTITY,
                default_storage="冷藏" if inv_status != InventoryStatus.FROZEN else "冷冻",
                default_expiry_mode=IngredientExpiryMode.NONE,
                notes="",
                created_by=owner.id,
                updated_by=owner.id,
            )
            db.add(ingredient)
            if qty is not None and inv_status is not None:
                db.add(
                    InventoryItem(
                        id=f"inventory-{ing_id}",
                        family_id=family.id,
                        ingredient_id=ing_id,
                        quantity=qty,
                        consumed_quantity=Decimal("0"),
                        disposed_quantity=Decimal("0"),
                        unit=unit,
                        status=inv_status,
                        purchase_date=today - timedelta(days=2),
                        expiry_date=(today + timedelta(days=expiry_days)) if expiry_days is not None else None,
                        storage_location="冷冻" if inv_status == InventoryStatus.FROZEN else "冷藏",
                        low_stock_threshold=Decimal("0"),
                        created_by=owner.id,
                        updated_by=owner.id,
                    )
                )

        # Non-tracked pantry staples
        for staple_id, name in (
            ("ingredient-oil-bench", "食用油"),
            ("ingredient-soy-sauce-bench", "生抽"),
            ("ingredient-salt-bench", "盐"),
        ):
            db.add(
                Ingredient(
                    id=staple_id,
                    family_id=family.id,
                    name=name,
                    category="调味",
                    default_unit="份",
                    unit_conversions=[],
                    quantity_tracking_mode=IngredientQuantityTrackingMode.NOT_TRACK_QUANTITY,
                    default_storage="常温",
                    default_expiry_mode=IngredientExpiryMode.NONE,
                    notes="",
                    created_by=owner.id,
                    updated_by=owner.id,
                )
            )
            db.add(
                IngredientInventoryState(
                    id=f"state-{staple_id}",
                    family_id=family.id,
                    ingredient_id=staple_id,
                    availability_level=InventoryAvailabilityLevel.SUFFICIENT,
                    inventory_status=InventoryStatus.FRESH,
                    storage_location="常温",
                    notes="",
                    created_by=owner.id,
                    updated_by=owner.id,
                )
            )

        # Isolation entities for other family
        other_ingredient = Ingredient(
            id="ingredient-other-family-bench",
            family_id=other_family.id,
            name="对照家庭食材",
            category="肉类",
            default_unit="份",
            unit_conversions=[],
            default_storage="冷藏",
            default_expiry_mode=IngredientExpiryMode.NONE,
            notes="",
        )
        other_recipe = Recipe(
            id="recipe-other-family-bench",
            family_id=other_family.id,
            title="对照家庭菜谱",
            servings=2,
            prep_minutes=20,
            difficulty=Difficulty.EASY,
            tips="",
            scene_tags=[],
        )
        other_food = Food(
            id="food-other-family-bench",
            family_id=other_family.id,
            name="对照家庭菜谱",
            type=FoodType.SELF_MADE.value,
            category="家常菜",
            flavor_tags=[],
            scene="晚餐",
            notes="",
            recipe_id=other_recipe.id,
        )
        db.add_all([other_ingredient, other_recipe, other_food])

        # 9 synthetic household recipes + linked SELF_MADE foods
        recipe_specs: list[dict[str, Any]] = [
            {
                "recipe_id": "recipe-tomato-egg-bench",
                "food_id": "food-tomato-egg-bench",
                "title": "番茄炒蛋",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": Difficulty.EASY,
                "flavor_tags": ["清淡", "酸甜"],
                "ingredients": [
                    ("ingredient-tomato-bench", "番茄", Decimal("2"), "个"),
                    ("ingredient-egg-bench", "鸡蛋", Decimal("3"), "个"),
                ],
                "steps": [("备料", "番茄切块，鸡蛋打散。"), ("翻炒", "先炒蛋盛出，再炒番茄出汁合炒。")],
            },
            {
                "recipe_id": "recipe-broccoli-chicken-bench",
                "food_id": "food-broccoli-chicken-bench",
                "title": "西兰花炒鸡胸",
                "servings": 2,
                "prep_minutes": 20,
                "difficulty": Difficulty.EASY,
                "flavor_tags": ["清淡", "高蛋白"],
                "ingredients": [
                    ("ingredient-broccoli-bench", "西兰花", Decimal("1"), "颗"),
                    ("ingredient-chicken-bench", "鸡胸肉", Decimal("250"), "g"),
                ],
                "steps": [("焯水", "西兰花切小朵焯水 1 分钟。"), ("快炒", "鸡胸肉切片滑炒后加入西兰花翻炒。")],
            },
            {
                "recipe_id": "recipe-shrimp-egg-bench",
                "food_id": "food-shrimp-egg-bench",
                "title": "虾仁滑蛋",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": Difficulty.EASY,
                "flavor_tags": ["清淡", "鲜香"],
                "ingredients": [
                    ("ingredient-shrimp-bench", "虾仁", Decimal("150"), "g"),
                    ("ingredient-egg-bench", "鸡蛋", Decimal("3"), "个"),
                ],
                "steps": [("腌虾", "虾仁解冻加少许盐抓匀。"), ("滑炒", "先煎虾仁至变色，再倒入蛋液小火滑熟。")],
            },
            {
                "recipe_id": "recipe-braised-tofu-bench",
                "food_id": "food-braised-tofu-bench",
                "title": "家常烧豆腐",
                "servings": 2,
                "prep_minutes": 20,
                "difficulty": Difficulty.EASY,
                "flavor_tags": ["家常", "下饭"],
                "ingredients": [
                    ("ingredient-tofu-bench", "嫩豆腐", Decimal("1"), "盒"),
                ],
                "steps": [("煎豆腐", "嫩豆腐切块小火煎至微黄。"), ("焖煮", "加生抽与清水焖煮 5 分钟收汁。")],
            },
            {
                "recipe_id": "recipe-beef-potato-bench",
                "food_id": "food-beef-potato-bench",
                "title": "土豆炖牛肉",
                "servings": 2,
                "prep_minutes": 45,
                "difficulty": Difficulty.MEDIUM,
                "flavor_tags": ["家常", "炖菜"],
                "ingredients": [
                    ("ingredient-beef-bench", "牛肉", Decimal("400"), "g"),
                    ("ingredient-potato-bench", "土豆", Decimal("2"), "个"),
                ],
                "steps": [("焯水", "牛肉切块冷水下锅焯去血沫。"), ("慢炖", "加入土豆块小火炖煮 35 分钟。")],
            },
            {
                "recipe_id": "recipe-ribs-mushroom-bench",
                "food_id": "food-ribs-mushroom-bench",
                "title": "香菇炖排骨",
                "servings": 2,
                "prep_minutes": 50,
                "difficulty": Difficulty.MEDIUM,
                "flavor_tags": ["鲜香", "炖菜"],
                "ingredients": [
                    ("ingredient-pork-ribs-bench", "排骨", Decimal("500"), "g"),
                    ("ingredient-shiitake-bench", "香菇", Decimal("100"), "g"),
                ],
                "steps": [("焯水", "排骨冷水焯透洗净。"), ("焖炖", "加入香菇小火炖 40 分钟调味。")],
            },
            {
                "recipe_id": "recipe-pepper-pork-bench",
                "food_id": "food-pepper-pork-bench",
                "title": "青椒肉丝",
                "servings": 2,
                "prep_minutes": 20,
                "difficulty": Difficulty.EASY,
                "flavor_tags": ["家常", "微辣"],
                "ingredients": [
                    ("ingredient-green-pepper-bench", "青椒", Decimal("3"), "个"),
                    ("ingredient-pork-belly-bench", "五花肉", Decimal("200"), "g"),
                ],
                "steps": [("切丝", "五花肉和青椒分别切丝。"), ("爆炒", "大火先炒肉丝再下青椒快炒出锅。")],
            },
            {
                "recipe_id": "recipe-braised-pork-bench",
                "food_id": "food-braised-pork-bench",
                "title": "红烧肉",
                "servings": 2,
                "prep_minutes": 60,
                "difficulty": Difficulty.MEDIUM,
                "flavor_tags": ["浓油赤酱", "经典"],
                "ingredients": [
                    ("ingredient-pork-belly-bench", "五花肉", Decimal("500"), "g"),
                ],
                "steps": [
                    ("焯水备料", "五花肉切 2 厘米见方块，冷水下锅焯水撇去浮沫。"),
                    ("小火慢炖", "炒糖色上色后加开水没过肉块，盖盖小火慢炖 40 分钟。"),
                    ("大火收汁", "开盖转大火收浓汤汁，不断翻动防糊底。"),
                    ("装盘出锅", "汤汁裹匀肉块即可关火装盘。"),
                ],
            },
            {
                "recipe_id": "recipe-coriander-beef-bench",
                "food_id": "food-coriander-beef-bench",
                "title": "香菜拌牛肉",
                "servings": 2,
                "prep_minutes": 15,
                "difficulty": Difficulty.EASY,
                "flavor_tags": ["凉拌"],
                "ingredients": [
                    ("ingredient-beef-bench", "牛肉", Decimal("200"), "g"),
                    ("ingredient-coriander-bench", "香菜", Decimal("1"), "把"),
                ],
                "steps": [("切片", "熟牛肉切片，香菜切段。"), ("拌匀", "加生抽拌匀装盘。")],
            },
        ]

        for spec in recipe_specs:
            recipe = Recipe(
                id=spec["recipe_id"],
                family_id=family.id,
                title=spec["title"],
                servings=spec["servings"],
                prep_minutes=spec["prep_minutes"],
                difficulty=spec["difficulty"],
                tips="",
                scene_tags=["家常菜", "晚餐"],
                created_by=owner.id,
                updated_by=owner.id,
            )
            db.add(recipe)
            db.flush()
            for sort_idx, (ing_id, ing_name, qty, unit) in enumerate(spec["ingredients"]):
                db.add(
                    RecipeIngredient(
                        id=f"ri-{spec['recipe_id']}-{sort_idx}",
                        recipe_id=recipe.id,
                        ingredient_id=ing_id,
                        ingredient_name=ing_name,
                        quantity=qty,
                        unit=unit,
                        note="",
                        sort_order=sort_idx,
                    )
                )
            for sort_idx, (step_title, step_text) in enumerate(spec["steps"]):
                db.add(
                    RecipeStep(
                        id=f"step-{spec['recipe_id']}-{sort_idx}",
                        recipe_id=recipe.id,
                        title=step_title,
                        text=step_text,
                        icon="pan",
                        summary=step_title,
                        estimated_minutes=10 if sort_idx == 1 else 5,
                        tip="",
                        key_points=[],
                        sort_order=sort_idx,
                    )
                )
            db.add(
                Food(
                    id=spec["food_id"],
                    family_id=family.id,
                    name=spec["title"],
                    type=FoodType.SELF_MADE.value,
                    category="家常菜",
                    flavor_tags=spec["flavor_tags"],
                    scene_tags=["家常菜"],
                    suitable_meal_types=["dinner", "lunch"],
                    scene="晚餐",
                    notes="",
                    recipe_id=recipe.id,
                    created_by=owner.id,
                    updated_by=owner.id,
                )
            )

        # Recent meal logs for anti-repeat verification (yesterday: 番茄炒蛋; 2 days ago: 红烧肉)
        for idx, (days_ago, food_id, note) in enumerate(
            (
                (1, "food-tomato-egg-bench", "昨晚晚餐吃了番茄炒蛋"),
                (2, "food-braised-pork-bench", "前晚晚餐吃了红烧肉"),
            ),
            start=1,
        ):
            log = MealLog(
                id=f"meal-log-bench-{idx}",
                family_id=family.id,
                date=today - timedelta(days=days_ago),
                meal_type=MealType.DINNER,
                participant_user_ids=[owner.id, member.id],
                notes=note,
                mood="",
                created_by=owner.id,
                updated_by=owner.id,
            )
            db.add(log)
            db.flush()
            db.add(
                MealLogFood(
                    id=f"meal-log-food-bench-{idx}",
                    meal_log_id=log.id,
                    food_id=food_id,
                    servings=Decimal("2"),
                    note="",
                    rating=4,
                )
            )
        db.flush()
