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
