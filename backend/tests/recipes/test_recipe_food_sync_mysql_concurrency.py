from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, selectinload, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.enums import Difficulty, FoodType, MembershipStatus, UserRole
from app.models.domain import Base, Family, Food, Membership, Recipe, User
from app.services.food_writes import set_food_favorite
from app.services.recipe_food_sync import ensure_food_for_recipe


pytestmark = pytest.mark.mysql


def _require_test_mysql_url() -> str:
    url = (os.environ.get("CULINA_TEST_MYSQL_URL") or "").strip()
    if not url:
        pytest.skip("CULINA_TEST_MYSQL_URL is not set")
    parsed = urlparse(url)
    database = (parsed.path or "").lstrip("/")
    if not database or not database.endswith("_test"):
        pytest.fail("CULINA_TEST_MYSQL_URL database name must end with _test")
    return url


def _run_barriered(
    workers: list[Callable[[], Any]],
    *,
    timeout: float = 25.0,
) -> list[Any]:
    barrier = threading.Barrier(len(workers), timeout=timeout)
    results: list[Any] = [None] * len(workers)
    errors: list[BaseException] = []

    def _wrap(index: int, worker: Callable[[], Any]) -> None:
        try:
            barrier.wait(timeout=timeout)
            results[index] = worker()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=_wrap, args=(index, worker), daemon=True)
        for index, worker in enumerate(workers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=timeout + 5)
        if thread.is_alive():
            pytest.fail("barriered concurrency worker hung / deadlocked")
    if errors:
        raise errors[0]
    return results


@pytest.fixture()
def mysql_recipe_sync_context() -> Iterator[dict[str, Any]]:
    url = _require_test_mysql_url()
    engine = create_engine(url, poolclass=NullPool, future=True, pool_pre_ping=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    family_id = "family-recipe-sync-mysql"
    user_id = "user-recipe-sync-mysql"
    with SessionLocal() as db:
        db.add_all(
            [
                Family(id=family_id, name="同步并发家庭", motto="", location=""),
                User(
                    id=user_id,
                    username="recipe-sync-owner",
                    display_name="Owner",
                    avatar_seed="",
                    is_active=True,
                ),
                Membership(
                    id="membership-recipe-sync-mysql",
                    family_id=family_id,
                    user_id=user_id,
                    role=UserRole.OWNER,
                    status=MembershipStatus.ACTIVE,
                ),
            ]
        )
        db.commit()
    try:
        yield {
            "SessionLocal": SessionLocal,
            "family_id": family_id,
            "user_id": user_id,
        }
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_concurrent_distinct_recipe_creates_do_not_deadlock_on_empty_foods(
    mysql_recipe_sync_context: dict[str, Any],
) -> None:
    SessionLocal = mysql_recipe_sync_context["SessionLocal"]
    family_id = mysql_recipe_sync_context["family_id"]
    user_id = mysql_recipe_sync_context["user_id"]

    # Two concurrent transactions creating distinct recipes on an empty foods
    # table must never take gap locks on foods and deadlock (MySQL 1213).
    def _create_recipe_and_sync(recipe_id: str, title: str) -> str:
        with SessionLocal() as db:
            recipe = Recipe(
                id=recipe_id,
                family_id=family_id,
                title=title,
                servings=2,
                prep_minutes=15,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=["快手"],
                created_by=user_id,
                updated_by=user_id,
            )
            db.add(recipe)
            db.flush()
            food, created = ensure_food_for_recipe(
                db,
                family_id=family_id,
                user_id=user_id,
                recipe=recipe,
                sync_media=False,
            )
            assert created is True
            db.commit()
            return food.id

    food_ids = _run_barriered(
        [
            lambda: _create_recipe_and_sync("recipe-concurrent-a", "番茄炒蛋"),
            lambda: _create_recipe_and_sync("recipe-concurrent-b", "青椒土豆丝"),
        ]
    )
    assert len(set(food_ids)) == 2


def test_recipe_update_refreshes_preloaded_food_version_after_concurrent_favorite_commit(
    mysql_recipe_sync_context: dict[str, Any],
) -> None:
    SessionLocal = mysql_recipe_sync_context["SessionLocal"]
    family_id = mysql_recipe_sync_context["family_id"]
    user_id = mysql_recipe_sync_context["user_id"]

    with SessionLocal() as db:
        recipe = Recipe(
            id="recipe-stale-version",
            family_id=family_id,
            title="红烧排骨",
            servings=3,
            prep_minutes=45,
            difficulty=Difficulty.MEDIUM,
            tips="",
            scene_tags=["周末"],
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(recipe)
        db.flush()
        food, _ = ensure_food_for_recipe(
            db,
            family_id=family_id,
            user_id=user_id,
            recipe=recipe,
            sync_media=False,
        )
        db.commit()
        food_id = food.id

    # Session A preloads Recipe.foods (caching row_version=1 in its identity map),
    # then Session B toggles favorite and commits (row_version=2). Session A must
    # refresh the locked Food via populate_existing=True and commit without StaleDataError.
    with SessionLocal() as db_a:
        loaded_recipe = db_a.scalar(
            select(Recipe)
            .where(Recipe.family_id == family_id, Recipe.id == "recipe-stale-version")
            .options(selectinload(Recipe.foods))
        )
        assert loaded_recipe is not None
        assert len(loaded_recipe.foods) == 1
        assert loaded_recipe.foods[0].row_version == 1

        with SessionLocal() as db_b:
            set_food_favorite(
                db_b,
                family_id=family_id,
                user_id=user_id,
                food_id=food_id,
                favorite=True,
                expected_row_version=1,
            )
            db_b.commit()

        prev_tags = list(loaded_recipe.scene_tags or [])
        loaded_recipe.scene_tags = ["聚餐"]
        synced_food, created = ensure_food_for_recipe(
            db_a,
            family_id=family_id,
            user_id=user_id,
            recipe=loaded_recipe,
            sync_media=False,
            previous_recipe_scene_tags=prev_tags,
        )
        assert created is False
        db_a.commit()
        assert synced_food.favorite is True
        assert synced_food.scene_tags == ["聚餐"]

    with SessionLocal() as verify_db:
        final_food = verify_db.get(Food, food_id)
        assert final_food is not None
        assert final_food.favorite is True
        assert final_food.scene_tags == ["聚餐"]
        assert final_food.type == FoodType.SELF_MADE.value


def test_concurrent_recipe_tag_updates_do_not_leave_replaced_tag_on_food(
    mysql_recipe_sync_context: dict[str, Any],
) -> None:
    from app.api.recipes import _load_recipe

    SessionLocal = mysql_recipe_sync_context["SessionLocal"]
    family_id = mysql_recipe_sync_context["family_id"]
    user_id = mysql_recipe_sync_context["user_id"]

    with SessionLocal() as db:
        recipe = Recipe(
            id="recipe-concurrent-tags",
            family_id=family_id,
            title="宫保鸡丁",
            servings=2,
            prep_minutes=20,
            difficulty=Difficulty.MEDIUM,
            tips="",
            scene_tags=["工作日晚餐"],
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(recipe)
        db.flush()
        food, _ = ensure_food_for_recipe(
            db,
            family_id=family_id,
            user_id=user_id,
            recipe=recipe,
            sync_media=False,
        )
        db.commit()
        food_id = food.id

    a_locked = threading.Event()
    b_snapshot_ready = threading.Event()
    errors: list[BaseException] = []

    def _worker_a() -> None:
        try:
            with SessionLocal() as db_a:
                recipe_a = _load_recipe(db_a, family_id=family_id, recipe_id="recipe-concurrent-tags", for_update=True)
                a_locked.set()
                assert b_snapshot_ready.wait(timeout=15.0)
                prev_tags = list(recipe_a.scene_tags or [])
                recipe_a.scene_tags = ["周末"]
                ensure_food_for_recipe(
                    db_a,
                    family_id=family_id,
                    user_id=user_id,
                    recipe=recipe_a,
                    sync_media=False,
                    previous_recipe_scene_tags=prev_tags,
                )
                db_a.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def _worker_b() -> None:
        try:
            with SessionLocal() as db_b:
                # Open a REPEATABLE READ snapshot seeing the original ["工作日晚餐"]
                # before worker A commits ["周末"].
                snapshot_tags = db_b.scalar(
                    select(Recipe.scene_tags).where(Recipe.family_id == family_id, Recipe.id == "recipe-concurrent-tags")
                )
                assert snapshot_tags == ["工作日晚餐"]
                assert a_locked.wait(timeout=15.0)
                b_snapshot_ready.set()
                # Locking read with populate_existing=True must observe A's committed ["周末"].
                recipe_b = _load_recipe(db_b, family_id=family_id, recipe_id="recipe-concurrent-tags", for_update=True)
                prev_tags = list(recipe_b.scene_tags or [])
                assert prev_tags == ["周末"]
                recipe_b.scene_tags = ["带饭"]
                ensure_food_for_recipe(
                    db_b,
                    family_id=family_id,
                    user_id=user_id,
                    recipe=recipe_b,
                    sync_media=False,
                    previous_recipe_scene_tags=prev_tags,
                )
                db_b.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t_a = threading.Thread(target=_worker_a, daemon=True)
    t_b = threading.Thread(target=_worker_b, daemon=True)
    t_a.start()
    t_b.start()
    t_a.join(timeout=25.0)
    t_b.join(timeout=25.0)
    assert not t_a.is_alive() and not t_b.is_alive()
    if errors:
        raise errors[0]

    with SessionLocal() as verify_db:
        final_recipe = verify_db.get(Recipe, "recipe-concurrent-tags")
        final_food = verify_db.get(Food, food_id)
        assert final_recipe is not None and final_food is not None
        assert final_recipe.scene_tags == ["带饭"]
        assert final_food.scene_tags == ["带饭"]


def test_mysql_concurrent_different_recipe_updates_avoid_child_gap_lock_deadlock(
    mysql_recipe_sync_context: dict[str, Any],
) -> None:
    """Two concurrent update_recipe calls on different recipes must not deadlock on recipe_id gap locks."""
    from app.models.domain import Ingredient
    from app.schemas.recipes import RecipeIngredientIn, RecipeStepIn, UpdateRecipeRequest
    from app.services.recipe_writes import update_recipe

    SessionLocal = mysql_recipe_sync_context["SessionLocal"]
    family_id = mysql_recipe_sync_context["family_id"]
    user_id = mysql_recipe_sync_context["user_id"]
    recipe_ids = ["recipe-gap-a", "recipe-gap-b"]
    with SessionLocal() as db:
        ing = Ingredient(
            id="ing-gap-shared",
            family_id=family_id,
            name="鸡蛋",
            category="蛋奶",
            default_unit="个",
            default_storage="冷藏",
            created_by=user_id,
            updated_by=user_id,
        )
        db.add(ing)
        for idx, recipe_id in enumerate(recipe_ids):
            recipe = Recipe(
                id=recipe_id,
                family_id=family_id,
                title=f"并发菜谱 {idx}",
                servings=2,
                prep_minutes=15,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                created_by=user_id,
                updated_by=user_id,
            )
            db.add(recipe)
            db.flush()
            ensure_food_for_recipe(
                db,
                family_id=family_id,
                user_id=user_id,
                recipe=recipe,
                sync_media=False,
            )
        db.commit()

    delete_barrier = threading.Barrier(2, timeout=20.0)
    from app.services import recipe_writes as recipe_writes_mod

    real_delete_by_pk = recipe_writes_mod._delete_recipe_children_by_pk

    def _synced_delete_by_pk(db, model, *, recipe_id):
        real_delete_by_pk(db, model, recipe_id=recipe_id)
        if model.__name__ == "RecipeStep":
            delete_barrier.wait(timeout=20.0)

    def _edit_worker(recipe_id: str, suffix: str) -> int:
        with SessionLocal() as db:
            result = update_recipe(
                db,
                family_id=family_id,
                user_id=user_id,
                recipe_id=recipe_id,
                payload=UpdateRecipeRequest(
                    title=f"更新后 {suffix}",
                    servings=2,
                    prep_minutes=20,
                    difficulty=Difficulty.EASY,
                    tips="",
                    scene_tags=[],
                    ingredient_items=[
                        RecipeIngredientIn(
                            ingredient_id="ing-gap-shared",
                            ingredient_name="鸡蛋",
                            quantity=2,
                            unit="个",
                            note="",
                        )
                    ],
                    steps=[
                        RecipeStepIn(title="准备", text=f"切配 {suffix}"),
                        RecipeStepIn(title="下锅", text=f"翻炒 {suffix}"),
                    ],
                    media_ids=[],
                    expected_row_version=1,
                ),
            )
            db.commit()
            return len(result.recipe.steps)

    from unittest.mock import patch

    with patch.object(recipe_writes_mod, "_delete_recipe_children_by_pk", side_effect=_synced_delete_by_pk):
        results = _run_barriered(
            [
                lambda: _edit_worker("recipe-gap-a", "A"),
                lambda: _edit_worker("recipe-gap-b", "B"),
            ]
        )
    assert results == [2, 2]


def test_mysql_concurrent_empty_media_recipe_image_binds_avoid_gap_lock_deadlock(
    mysql_recipe_sync_context: dict[str, Any],
) -> None:
    """Two concurrent AI image binds on different recipes with no media must not deadlock (MySQL 1213)."""
    from app.ai.images.jobs import _bind_generated_asset_to_target
    from app.core.enums import MediaSource
    from app.models.domain import AIImageGenerationJob, MediaAsset

    SessionLocal = mysql_recipe_sync_context["SessionLocal"]
    family_id = mysql_recipe_sync_context["family_id"]
    user_id = mysql_recipe_sync_context["user_id"]
    job_ids: list[str] = []
    with SessionLocal() as db:
        for suffix in ("a", "b"):
            recipe = Recipe(
                id=f"recipe-empty-media-{suffix}",
                family_id=family_id,
                title=f"无图菜谱 {suffix}",
                servings=2,
                prep_minutes=15,
                difficulty=Difficulty.EASY,
                tips="",
                scene_tags=[],
                created_by=user_id,
                updated_by=user_id,
            )
            db.add(recipe)
            db.flush()
            ensure_food_for_recipe(
                db,
                family_id=family_id,
                user_id=user_id,
                recipe=recipe,
                sync_media=False,
            )
            asset = MediaAsset(
                id=f"photo-empty-media-{suffix}",
                family_id=family_id,
                name=f"gen-{suffix}.svg",
                url=f"/media/gen-{suffix}.svg",
                file_path=f"{family_id}/gen-{suffix}.svg",
                source=MediaSource.AI,
                alt=f"gen-{suffix}",
                entity_type=None,
                entity_id=None,
                created_by=user_id,
            )
            job = AIImageGenerationJob(
                id=f"job-empty-media-{suffix}",
                family_id=family_id,
                user_id=user_id,
                status="succeeded",
                bind_status="pending",
                target_entity_type="recipe",
                target_entity_id=recipe.id,
                generated_media_id=asset.id,
                request_payload={"mode": "text", "entity_type": "recipe"},
            )
            db.add_all([asset, job])
            job_ids.append(job.id)
        db.commit()

    from app.ai.images import jobs as image_jobs_mod
    from unittest.mock import patch

    list_barrier = threading.Barrier(2, timeout=20.0)
    real_list_assets = image_jobs_mod._list_target_assets

    def _synced_list_assets(db, *, family_id, entity_type, entity_id, for_update=False):
        result = real_list_assets(
            db,
            family_id=family_id,
            entity_type=entity_type,
            entity_id=entity_id,
            for_update=for_update,
        )
        if for_update and entity_type == "recipe":
            list_barrier.wait(timeout=20.0)
        return result

    def _bind_worker(job_id: str) -> str:
        with SessionLocal() as db:
            job = db.scalar(
                select(AIImageGenerationJob)
                .where(AIImageGenerationJob.family_id == family_id, AIImageGenerationJob.id == job_id)
                .with_for_update()
            )
            assert job is not None
            status = _bind_generated_asset_to_target(db, job, bump_parent=True)
            db.commit()
            return status

    with patch.object(image_jobs_mod, "_list_target_assets", side_effect=_synced_list_assets):
        statuses = _run_barriered(
            [
                lambda: _bind_worker(job_ids[0]),
                lambda: _bind_worker(job_ids[1]),
            ]
        )
    assert statuses == ["bound", "bound"]


def test_mysql_repeatable_read_snapshot_recipe_save_keeps_newly_bound_image_job_bound(
    mysql_recipe_sync_context: dict[str, Any],
) -> None:
    """An already-open REPEATABLE READ snapshot saving a recipe must not flip a newly bound image job to skipped."""
    from app.ai.images.jobs import _bind_generated_asset_to_target
    from app.core.enums import MediaSource
    from app.models.domain import AIImageGenerationJob, Ingredient, MediaAsset
    from app.schemas.recipes import RecipeIngredientIn, UpdateRecipeRequest
    from app.services.recipe_writes import update_recipe

    SessionLocal = mysql_recipe_sync_context["SessionLocal"]
    family_id = mysql_recipe_sync_context["family_id"]
    user_id = mysql_recipe_sync_context["user_id"]
    with SessionLocal() as db:
        ing = Ingredient(
            id="ing-rr-bound",
            family_id=family_id,
            name="鲈鱼",
            category="海鲜",
            default_unit="条",
            default_storage="冷藏",
            created_by=user_id,
            updated_by=user_id,
        )
        recipe = Recipe(
            id="recipe-rr-bound",
            family_id=family_id,
            title="清蒸鱼",
            servings=2,
            prep_minutes=15,
            difficulty=Difficulty.EASY,
            tips="",
            scene_tags=[],
            created_by=user_id,
            updated_by=user_id,
        )
        db.add_all([ing, recipe])
        db.flush()
        ensure_food_for_recipe(db, family_id=family_id, user_id=user_id, recipe=recipe, sync_media=False)
        job = AIImageGenerationJob(
            id="job-rr-bound",
            family_id=family_id,
            user_id=user_id,
            status="running",
            bind_status="pending",
            target_entity_type="recipe",
            target_entity_id=recipe.id,
            generated_media_id=None,
            request_payload={"mode": "text", "entity_type": "recipe"},
        )
        db.add(job)
        db.commit()

    with SessionLocal() as save_db:
        # Open a REPEATABLE READ snapshot BEFORE the background worker inserts and binds the image.
        _ = save_db.scalar(select(Recipe.id).where(Recipe.family_id == family_id, Recipe.id == "recipe-rr-bound"))

        # Background worker inserts generated MediaAsset and binds it in another committed transaction.
        with SessionLocal() as worker_db:
            worker_job = worker_db.scalar(
                select(AIImageGenerationJob)
                .where(AIImageGenerationJob.family_id == family_id, AIImageGenerationJob.id == "job-rr-bound")
                .with_for_update()
            )
            assert worker_job is not None
            asset = MediaAsset(
                id="photo-rr-bound",
                family_id=family_id,
                name="rr.svg",
                url="/media/rr.svg",
                file_path=f"{family_id}/rr.svg",
                source=MediaSource.AI,
                alt="rr",
                entity_type=None,
                entity_id=None,
                created_by=user_id,
            )
            worker_db.add(asset)
            worker_db.flush()
            worker_job.status = "succeeded"
            worker_job.generated_media_id = asset.id
            bind_status = _bind_generated_asset_to_target(worker_db, worker_job, bump_parent=True)
            worker_db.commit()
            assert bind_status == "bound"

        # Save flow continues inside the older REPEATABLE READ snapshot.
        update_recipe(
            save_db,
            family_id=family_id,
            user_id=user_id,
            recipe_id="recipe-rr-bound",
            payload=UpdateRecipeRequest(
                title="清蒸鲈鱼",
                servings=2,
                prep_minutes=15,
                difficulty=Difficulty.EASY,
                tips="蒸 8 分钟",
                scene_tags=[],
                ingredient_items=[
                    RecipeIngredientIn(
                        ingredient_id="ing-rr-bound",
                        ingredient_name="鲈鱼",
                        quantity=1,
                        unit="条",
                        note="",
                    )
                ],
                steps=[],
                media_ids=[],
                pending_image_job_id="job-rr-bound",
                expected_row_version=2,
            ),
        )
        save_db.commit()

    with SessionLocal() as verify_db:
        final_job = verify_db.get(AIImageGenerationJob, "job-rr-bound")
        final_asset = verify_db.get(MediaAsset, "photo-rr-bound")
        assert final_job is not None and final_asset is not None
        assert final_job.bind_status == "bound"
        assert final_asset.entity_type == "recipe"
        assert final_asset.entity_id == "recipe-rr-bound"


def test_mysql_repeatable_read_no_change_recheck_sees_concurrent_cook_log_rating_restore(
    mysql_recipe_sync_context: dict[str, Any],
) -> None:
    """Under MySQL REPEATABLE READ, MealRatingPolicy recheck under lock must see a concurrently restored RecipeCookLog.rating."""
    from datetime import date
    from decimal import Decimal
    from types import SimpleNamespace

    from app.core.enums import MealType
    from app.models.domain import MealLog, MealLogFood, RecipeCookLog
    from app.services.ai_auto_execution.policies.meal_rating import MealRatingPolicy
    from app.services.ai_auto_execution.policy_types import (
        AutoExecutionPolicyContext,
        IntentEvidenceValidation,
    )

    SessionLocal = mysql_recipe_sync_context["SessionLocal"]
    family_id = mysql_recipe_sync_context["family_id"]
    user_id = mysql_recipe_sync_context["user_id"]

    with SessionLocal() as db:
        recipe = Recipe(
            id="recipe-rr-cook-no-change",
            family_id=family_id,
            title="红烧肉",
            servings=2,
            prep_minutes=45,
            difficulty=Difficulty.MEDIUM,
            tips="",
            scene_tags=[],
            created_by=user_id,
            updated_by=user_id,
        )
        food = Food(
            id="food-rr-cook-no-change",
            family_id=family_id,
            name="红烧肉",
            type=FoodType.SELF_MADE,
            category="家常菜",
            recipe_id=recipe.id,
            created_by=user_id,
            updated_by=user_id,
        )
        meal_log = MealLog(
            id="meal-rr-cook-no-change",
            family_id=family_id,
            date=date(2026, 12, 1),
            meal_type=MealType.DINNER,
            participant_user_ids=[user_id],
            notes="",
            mood="",
            created_by=user_id,
            updated_by=user_id,
        )
        entry = MealLogFood(
            id="entry-rr-cook-no-change",
            meal_log_id=meal_log.id,
            food_id=food.id,
            servings=Decimal("1"),
            note="",
            rating=None,
        )
        cook_log = RecipeCookLog(
            id="cook-rr-cook-no-change",
            family_id=family_id,
            recipe_id=recipe.id,
            meal_log_id=meal_log.id,
            cook_date=date(2026, 12, 1),
            meal_type=MealType.DINNER,
            servings=Decimal("2"),
            result_note="",
            adjustments="",
            rating=None,
            created_by=user_id,
            updated_by=user_id,
        )
        db.add_all([recipe, food, meal_log, entry, cook_log])
        db.commit()

    draft_payload = {
        "draftType": "meal_log",
        "schemaVersion": "meal_log_operation.v1",
        "action": "rate_food",
        "targetId": "meal-rr-cook-no-change",
        "expectedRowVersion": 1,
        "before": {"foodEntryRatings": [{"id": "entry-rr-cook-no-change", "rating": None}]},
        "payload": {"foodEntryRatings": [{"id": "entry-rr-cook-no-change", "rating": None}]},
    }
    evidence = IntentEvidenceValidation(
        clarity="explicit",
        normalized_evidence={},
        verified_fields=frozenset(
            {
                "action",
                "targetId",
                "payload.foodEntryRatings[0].id",
                "payload.foodEntryRatings[0].rating",
            }
        ),
        verified_values={
            "action": "meal_log.rate_food",
            "targetId": "meal-rr-cook-no-change",
            "payload.foodEntryRatings[0].id": "entry-rr-cook-no-change",
            "payload.foodEntryRatings[0].rating": None,
        },
        reason_codes=(),
    )

    policy = MealRatingPolicy()
    with SessionLocal() as db:
        ctx = AutoExecutionPolicyContext(
            db=db,
            family_id=family_id,
            actor_user_id=user_id,
            draft_type="meal_log",
            payload=draft_payload,
            evidence=evidence,
            authorization=SimpleNamespace(enabled=True),
            auto_execution_attempted=False,
            has_continuation=False,
            registered_revert_adapters=frozenset({"meal_log.rating.v1"}),
        )
        # Initial evaluation opens a REPEATABLE READ Read View seeing cook_log.rating == None.
        first_eval = policy.evaluate(ctx)
        assert first_eval.allowed and first_eval.all_targets_satisfied

        # Another transaction concurrently restores RecipeCookLog.rating = 5 and commits.
        with SessionLocal() as other_db:
            other_cook = other_db.get(RecipeCookLog, "cook-rr-cook-no-change")
            assert other_cook is not None
            other_cook.rating = 5
            other_db.commit()

        # Under-lock recheck inside the older Read View MUST observe rating=5 (not no_change).
        assert policy.lock_no_change_targets(ctx) is True
        second_eval = policy.evaluate(ctx)
        assert second_eval.allowed
        assert second_eval.all_targets_satisfied is False
        db.rollback()

    # Reverse direction: Session A opens a REPEATABLE READ snapshot seeing rating=5,
    # Session B clears RecipeCookLog.rating = None and commits, and Session A must
    # observe the cleared committed state (no_change) rather than unioning stale snapshot.
    with SessionLocal() as db:
        ctx = AutoExecutionPolicyContext(
            db=db,
            family_id=family_id,
            actor_user_id=user_id,
            draft_type="meal_log",
            payload=draft_payload,
            evidence=evidence,
            authorization=SimpleNamespace(enabled=True),
            auto_execution_attempted=False,
            has_continuation=False,
            registered_revert_adapters=frozenset({"meal_log.rating.v1"}),
        )
        initial_rated_eval = policy.evaluate(ctx)
        assert initial_rated_eval.allowed
        assert initial_rated_eval.all_targets_satisfied is False

        with SessionLocal() as other_db:
            other_cook = other_db.get(RecipeCookLog, "cook-rr-cook-no-change")
            assert other_cook is not None
            other_cook.rating = None
            other_db.commit()

        after_clear_eval = policy.evaluate(ctx)
        assert after_clear_eval.allowed
        assert after_clear_eval.all_targets_satisfied is True
        assert policy.lock_no_change_targets(ctx) is True
        locked_after_clear = policy.evaluate(ctx)
        assert locked_after_clear.allowed
        assert locked_after_clear.all_targets_satisfied is True
        db.rollback()


def test_mysql_simple_meal_revert_adapter_replays_concurrently_reverted_operation(
    mysql_recipe_sync_context: dict[str, Any],
) -> None:
    """Under MySQL REPEATABLE READ, SimpleMealRevertAdapter must refresh FOR UPDATE and replay."""
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.models.domain import MealLogRecordOperation
    from app.services.ai_operations.meal_logs import execute_meal_log_draft_receipt
    from app.services.ai_operations.registry_types import DraftExecuteContext
    from app.services.ai_revert.adapters.simple_meal import SimpleMealRevertAdapter
    from app.services.ai_revert.types import AIRevertContext
    from app.services.meal_log_record_history import revert_record_operation

    SessionLocal = mysql_recipe_sync_context["SessionLocal"]
    family_id = mysql_recipe_sync_context["family_id"]
    user_id = mysql_recipe_sync_context["user_id"]
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    with SessionLocal() as db:
        recipe = Recipe(
            id="recipe-rr-simple-revert",
            family_id=family_id,
            title="红烧排骨",
            servings=2,
            prep_minutes=30,
            difficulty=Difficulty.MEDIUM,
            tips="",
            scene_tags=[],
            created_by=user_id,
            updated_by=user_id,
        )
        food = Food(
            id="food-rr-simple-revert",
            family_id=family_id,
            name="红烧排骨",
            type=FoodType.SELF_MADE,
            category="家常菜",
            recipe_id=recipe.id,
            created_by=user_id,
            updated_by=user_id,
        )
        db.add_all([recipe, food])
        db.commit()

        receipt = execute_meal_log_draft_receipt(
            DraftExecuteContext(
                db=db,
                draft_type="meal_log",
                family_id=family_id,
                user_id=user_id,
                payload={
                    "draftType": "meal_log",
                    "schemaVersion": "meal_log_operation.v1",
                    "action": "create",
                    "payload": {
                        "date": "2026-12-01",
                        "mealType": "dinner",
                        "participantUserIds": [user_id],
                        "foods": [
                            {
                                "foodId": food.id,
                                "name": food.name,
                                "foodType": FoodType.SELF_MADE.value,
                                "servings": 1,
                                "note": "",
                                "rating": 5.0,
                                "deductStock": False,
                            }
                        ],
                        "notes": "",
                        "mood": "",
                        "mediaIds": [],
                        "planItemId": None,
                        "expectedPlanItemRowVersion": None,
                    },
                },
                operation_idempotency_key="mysql-rr-simple-revert-replay",
                committed_at=now,
                revertible_until=now + timedelta(hours=1),
            )
        )
        db.commit()

    assert receipt.revert_context is not None
    record_op_id = receipt.revert_context["meal_log_record_operation_id"]

    with SessionLocal() as db:
        # Open a REPEATABLE READ snapshot and pre-cache status=APPLIED in identity map.
        cached = db.get(MealLogRecordOperation, record_op_id)
        assert cached is not None

        with SessionLocal() as other_db:
            revert_record_operation(
                other_db,
                family_id=family_id,
                actor_user_id=user_id,
                user_role=UserRole.OWNER,
                operation_id=record_op_id,
                now=now,
                require_pristine_target=True,
            )
            other_db.commit()

        result = SimpleMealRevertAdapter().revert(
            AIRevertContext(
                db=db,
                operation=SimpleNamespace(
                    revert_context_json=receipt.revert_context,
                    business_entity_ids=list(receipt.entity_ids),
                ),
                family_id=family_id,
                actor_user_id=user_id,
                actor_role=UserRole.OWNER,
                now=now,
            )
        )
        db.commit()
        assert result.result_json.get("replayed") is True
        assert result.cache_scopes == ("recipe", "meal_log", "ai_conversation")
